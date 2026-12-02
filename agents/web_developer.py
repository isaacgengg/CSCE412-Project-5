"""Web Developer: implements a requested website change and publishes it through the CI/CD pipeline.

It edits only files under site/, runs the same pre-deploy gate CodeBuild runs, and publishes
(branch -> commit -> push -> PR -> squash merge to main) only after human approval. Merging to
main triggers CodePipeline; the orchestrator then waits for the release and verifies it live.
"""
from __future__ import annotations
import subprocess
import sys
import time

from core.agent import Agent, Context, Tool, no_params, with_rationale
from core.config import ROOT
from tools.registry import site_tools_for

NAME = "web_developer"
EXTS = (".html", ".css", ".js")

SYSTEM = """You are the Web Developer agent. You implement one requested change to a static
website (HTML/CSS/JS under site/) and publish it through the CI/CD pipeline.

Workflow:
1. inventory_site, then read_site_file for every file you will change.
2. Make the smallest change that fully satisfies the request with edit_site_file (exact text
   replacement) or create_site_file (new files only). Match the existing markup, classes and style.
   A new page must use the same header/nav/footer as the others and be linked from the nav.
3. site_diff to review your change, then run_predeploy_gate. If the gate fails, fix and rerun.
4. publish once the gate passes. A human approves it. If publish is denied or returns an
   error you cannot fix, do not call it again: submit_report with published=false.
5. submit_report. In live_checks list, per changed page, short literal snippets of the NEW
   source text (as it appears in the HTML file) that must be on the live site once deployed.
Never touch anything outside site/. Never invent results; report what the tools returned."""

REPORT = {"type": "object", "properties": {
    "summary": {"type": "string"},
    "files_changed": {"type": "array", "items": {"type": "string"}},
    "published": {"type": "boolean"},
    "pr_url": {"type": "string"},
    "merge_commit": {"type": "string"},
    "live_checks": {"type": "array", "items": {"type": "object", "properties": {
        "page": {"type": "string", "description": "site-relative path, e.g. index.html"},
        "must_contain": {"type": "string"}}, "required": ["page", "must_contain"]}},
}, "required": ["summary", "files_changed", "published", "live_checks"]}


def sh(*cmd: str, check: bool = True) -> str:
    r = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)} failed: {(r.stderr or r.stdout).strip()[-800:]}")
    return r.stdout.strip()


class Workspace:
    def __init__(self, site_dir):
        self.site = site_dir.resolve()

    def _path(self, path: str, must_exist: bool = True):
        f = (self.site / path).resolve()
        if self.site not in f.parents or f.suffix not in EXTS:
            raise ValueError("only .html/.css/.js files inside site/")
        if must_exist != f.is_file():
            raise ValueError(f"{path} {'does not exist' if must_exist else 'already exists'}")
        return f

    def read(self, path: str) -> dict:
        return {"path": path, "content": self._path(path).read_text()}

    def edit(self, path: str, old_text: str, new_text: str) -> dict:
        f = self._path(path)
        text = f.read_text()
        n = text.count(old_text)
        if n != 1:
            return {"error": f"old_text must occur exactly once in {path}; found {n}. Read the file again."}
        f.write_text(text.replace(old_text, new_text))
        return {"path": path, "status": "edited"}

    def create(self, path: str, content: str) -> dict:
        f = self._path(path, must_exist=False)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content)
        return {"path": path, "status": "created"}

    @staticmethod
    def diff() -> str:
        sh("git", "add", "-N", "site/")           # include new files in the diff
        return sh("git", "diff", "--", "site/") or "(no changes)"

    @staticmethod
    def gate() -> dict:
        """Same commands as CodeBuild's Test stage."""
        out = []
        for cmd in (["-m", "cicd.release", "build"], ["-m", "cicd.release", "test", "predeploy"]):
            r = subprocess.run([sys.executable, *cmd], cwd=ROOT, text=True, capture_output=True)
            out.append((r.stdout + r.stderr).strip()[-1500:])
            if r.returncode:
                return {"passed": False, "step": " ".join(cmd), "output": out[-1]}
        return {"passed": True, "output": out[-1][-600:]}

    def publish(self, title: str, commit_message: str) -> dict:
        if sh("git", "status", "--porcelain", "--", "site/") == "":
            return {"error": "no changes under site/ to publish"}
        gate = self.gate()
        if not gate["passed"]:
            return {"error": "pre-deploy gate failed; not publishing", "gate": gate}
        branch = f"agent/{time.strftime('%Y%m%d-%H%M%S')}"
        sh("git", "checkout", "-q", "-b", branch)
        try:
            sh("git", "add", "--", "site/")      # ponytail: only site/ is ever staged
            sh("git", "commit", "-q", "-m", commit_message)
            sh("git", "push", "-q", "-u", "origin", branch)
            pr = sh("gh", "pr", "create", "--base", "main", "--head", branch, "--title", title,
                    "--body", f"Implemented and published by the {NAME} agent.\n\n{commit_message}")
            sh("gh", "pr", "merge", pr, "--squash", "--delete-branch")
            sha = sh("gh", "pr", "view", pr, "--json", "mergeCommit", "-q", ".mergeCommit.oid")
        finally:
            sh("git", "checkout", "-q", "main", check=False)
        sh("git", "pull", "-q", "--ff-only", "origin", "main")
        return {"status": "merged", "pr_url": pr, "merge_commit": sha, "branch": branch,
                "note": "merge to main triggered CodePipeline"}


def build(ctx: Context) -> Agent:
    ws = Workspace(ctx.cfg.site_dir)
    path = {"path": {"type": "string", "description": "site-relative, e.g. index.html or css/style.css"}}
    tools = [t for t in site_tools_for(ctx.cfg) if t.name in ("inventory_site", "check_links")] + [
        Tool("read_site_file", "Read a full site source file (.html/.css/.js).",
             {"type": "object", "properties": path, "required": ["path"]}, ws.read),
        Tool("edit_site_file", "Replace old_text (must occur exactly once, copied exactly from the file) "
             "with new_text.",
             {"type": "object", "properties": {**path, "old_text": {"type": "string"},
                                               "new_text": {"type": "string"}},
              "required": ["path", "old_text", "new_text"]}, ws.edit),
        Tool("create_site_file", "Create a NEW .html/.css/.js file under site/.",
             {"type": "object", "properties": {**path, "content": {"type": "string"}},
              "required": ["path", "content"]}, ws.create),
        Tool("site_diff", "Show the git diff of every change under site/.", no_params(), ws.diff),
        Tool("run_predeploy_gate", "Build the release and run the pre-deploy test suite (what CodeBuild's "
             "Test stage runs). Returns passed and the output tail.", no_params(), ws.gate),
        Tool("publish", "Commit site/ changes on a new branch, push, open a PR and squash-merge it to main, "
             "which triggers CodePipeline. Reruns the gate first and refuses if it fails.",
             with_rationale({"type": "object", "properties": {
                 "title": {"type": "string", "description": "PR title"},
                 "commit_message": {"type": "string"}}, "required": ["title", "commit_message"]}),
             ws.publish, consequential=True, preview=ws.diff),
    ]
    return Agent(NAME, SYSTEM, tools, REPORT, ctx, max_steps=25)
