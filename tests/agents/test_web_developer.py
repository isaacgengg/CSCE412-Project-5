import pytest

from agents.web_developer import Workspace


def test_workspace_edits_stay_inside_site(tmp_path):
    (tmp_path / "index.html").write_text("<p>hello</p><p>hello</p><h1>Title</h1>")
    ws = Workspace(tmp_path)
    assert "error" in ws.edit("index.html", "hello", "bye")           # ambiguous match refused
    assert ws.edit("index.html", "Title", "New")["status"] == "edited"
    assert "New" in ws.read("index.html")["content"]
    assert ws.create("new.html", "<p>x</p>")["status"] == "created"
    for bad in ("../orchestrator.py", "../x.html", "index.py"):
        with pytest.raises(ValueError):
            ws.create(bad, "x")
    with pytest.raises(ValueError):
        ws.create("index.html", "overwrite")                          # create never overwrites
