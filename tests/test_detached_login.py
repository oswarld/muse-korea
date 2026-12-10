"""Regression tests for detached login without launching a browser."""
import json
from types import SimpleNamespace

from muse_korea import cli


def test_detached_login_waits_past_startup_info_for_first_qr(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    log = tmp_path / "run" / "naver.jsonl"

    def append(event):
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")

    def start_worker(*args, **kwargs):
        append({"event": "info", "message": "Browser startup warning"})
        return SimpleNamespace(pid=12345)

    def sleep(seconds):
        if seconds == 0.5:
            append({"event": "qr", "qr_png": str(tmp_path / "fake-qr.png")})

    monkeypatch.setattr(cli.subprocess, "Popen", start_worker)
    monkeypatch.setattr(cli, "_worker_alive", lambda _: True)
    monkeypatch.setattr(cli.time, "sleep", sleep)

    assert cli.main(["login", "naver", "--detach", "--json"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["event"] for event in events] == ["info", "qr"]
