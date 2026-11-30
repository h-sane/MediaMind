import json

from mediamind import cli


def test_app_commands_become_requests(monkeypatch, tmp_path, capsys):
    sent = []
    monkeypatch.setattr(cli, "app_request", lambda request, app=None: sent.append((request, app)) or {"ok": True})
    folder = tmp_path / "Holiday"
    assert cli.main(["app", "open", str(folder), "--page", "duplicates"]) == 0
    assert cli.main(["app", "set", "BorderSlider", "3", "--app", "FilesDev"]) == 0
    assert cli.main(["app", "shot", str(tmp_path / "s.png")]) == 0
    assert sent[0] == ({"command": "open", "path": f"duplicates:::{folder.resolve()}"}, None)
    assert sent[1] == ({"command": "set", "target": "BorderSlider", "value": "3"}, "FilesDev")
    assert sent[2][0] == {"command": "shot", "out": str((tmp_path / "s.png").resolve())}
    capsys.readouterr()
    assert cli.main(["app", "tabs", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}


def test_no_running_app_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(cli.os, "listdir", lambda _: ["other_pipe"])
    assert cli.main(["app", "tabs"]) == 2
