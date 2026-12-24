import io
import json
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import qrcode
from PIL import Image

from muse_korea import cli, core, flow, qr, services

LINK = "https://example.invalid/qr/test-marker"


@pytest.fixture
def image():
    buf = io.BytesIO()
    qrcode.make(LINK).save(buf, format="PNG")
    return buf.getvalue()


def test_link_only_in_immediate_output(tmp_path):
    log = tmp_path / "events.jsonl"
    for as_json in (True, False):
        sink = io.StringIO()
        emit = core.Emitter(as_json, sink=sink, log=log)
        emit("qr", qr_link=LINK, ascii="ascii-marker")
        emit("screen", text=f"QR {LINK}")
        emit("error", message=f"page {LINK}")
        assert sink.getvalue().count(LINK) == 3
        assert LINK not in str(emit.events)
    saved = log.read_text()
    assert saved.count("[주소 생략]") == 4
    assert LINK not in saved and "qr_link" not in saved and "ascii-marker" not in saved


@pytest.mark.parametrize("as_json", [True, False])
def test_detached_reconstructs_live_link_only(tmp_path, monkeypatch, capsys, image, as_json):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    args = ["wait", "custom"] + (["--json"] if as_json else [])
    log = cli._events_file("custom")
    path = tmp_path / "custom-qr.png"
    core.write_private(path, image)
    emit = core.Emitter(True, sink=io.StringIO(), log=log)
    emit("qr", qr_png=str(path), qr_link=LINK)
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    if as_json:
        assert json.loads(output)["qr_link"] == LINK
    else:
        assert LINK in output and str(path) in output
    assert all(LINK.encode() not in p.read_bytes() for p in log.parent.iterdir() if p.is_file())
    emit("qr", qr_png=str(path), qr_link=LINK)
    emit("timeout")
    assert cli.main(args) == 2
    assert LINK not in capsys.readouterr().out


def blocked_login(png, status, out=None):
    service = services.adhoc("https://example.invalid/login")
    page = Mock()
    page.goto.return_value.status = status
    page.screenshot.return_value = png
    ctx = SimpleNamespace(pages=[], new_page=lambda: page)
    emit = core.Emitter(True, sink=io.StringIO(), log=cli._events_file("custom"))
    assert flow.login(ctx, service, emit, out=out) == 1
    error, = emit.events
    assert error["event"] == "error" and error["reason"] == "blocked" and error["http_status"] == status
    return error


@pytest.mark.parametrize("status", [403, 429])
def test_blocked_capture_survives_exit_and_wait_until_status(tmp_path, monkeypatch, capsys, status):
    config = tmp_path / "config"
    monkeypatch.setenv("MUSE_KR_HOME", str(config))
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    out = tmp_path / "out"
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buf, format="PNG")
    error = blocked_login(buf.getvalue(), status, out)
    screen = Path(error["screen_png"])
    assert screen.is_relative_to(config)
    assert stat.S_IMODE(screen.stat().st_mode) == 0o600
    assert stat.S_IMODE(screen.parent.stat().st_mode) == 0o700
    assert not list(out.iterdir())
    assert cli.main(["wait", "custom"]) == 1
    output = capsys.readouterr().out
    assert str(screen) in output and "다음" in output and "login" in output and "status" in output
    assert screen.read_bytes() == buf.getvalue()
    assert cli.main(["status", "--offline"]) == 0
    assert not screen.exists()
    assert not (core.subdir("run") / "custom.images.json").exists()


def test_blocked_capture_masks_qr_and_is_swept_before_next_login(tmp_path, monkeypatch, image):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    error = blocked_login(image, 403)
    screen = Path(error["screen_png"])
    assert qr.find_qr(screen.read_bytes()) is None
    assert list(tmp_path.rglob("*.png")) == [screen]
    assert all(LINK.encode() not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())

    def stop_before_browser(*args):
        assert not screen.exists()
        raise cli.browser.BrowserError("offline")

    session = Mock(side_effect=stop_before_browser)
    monkeypatch.setattr(cli, "_session", session)
    assert cli.main(["login", "naver"]) == 1
    session.assert_called_once()


def test_blocked_error_survives_screenshot_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    service = services.adhoc("https://example.invalid/login")
    page = Mock()
    page.goto.return_value.status = 403
    page.screenshot.side_effect = RuntimeError("screenshot failed")
    ctx = SimpleNamespace(pages=[], new_page=lambda: page)
    emit = core.Emitter(True, sink=io.StringIO())
    assert flow.login(ctx, service, emit) == 1
    page.screenshot.assert_called_once()
    error, = emit.events
    assert error["reason"] == "blocked" and "screen_png" not in error
    assert error["message"] == flow.HINTS["blocked"]
    assert not list(core.subdir("qr").iterdir())


def test_interrupt_keeps_only_blocked_capture(tmp_path, monkeypatch, image):
    from muse_korea import artifacts

    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    blocked = artifacts.blocked_path("custom")
    with pytest.raises(KeyboardInterrupt):
        with artifacts.login_images("custom") as capture:
            capture(tmp_path / "custom-qr.png", image)
            capture(tmp_path / "custom-screen.png", image)
            capture(blocked, qr.mask_qr_codes(image), blocked=True)
            raise KeyboardInterrupt
    assert list(tmp_path.rglob("*.png")) == [blocked]
    artifacts.sweep()
    assert not blocked.exists()


@pytest.mark.parametrize("result", [0, 1, 2])
@pytest.mark.parametrize("custom_out", [True, False])
def test_cleanup_after_login(tmp_path, monkeypatch, image, result, custom_out):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    service = services.adhoc("https://example.invalid/login")
    page = Mock(url=service.login_url)
    page.is_closed.return_value = False
    page.inner_text.return_value = "QR"
    page.screenshot.return_value = image
    ctx = SimpleNamespace(pages=[], new_page=lambda: page, cookies=lambda: [])
    monkeypatch.setattr(flow, "_open", lambda *args: (page, 200))
    folder = tmp_path / "out" if custom_out else core.subdir("qr")
    ticks = 0

    def advance(_):
        nonlocal ticks
        ticks += 1
        assert (folder / "custom-qr.png").is_file()
        assert (folder / "custom-screen.png").is_file()
        if result == 1:
            raise RuntimeError("test failure")
        if result == 0:
            page.url = "https://example.invalid/done"

    monkeypatch.setattr(flow, "time", SimpleNamespace(time=lambda: ticks, sleep=advance))
    emit = core.Emitter(True, sink=io.StringIO())
    assert flow.login(ctx, service, emit, timeout=4, out=folder if custom_out else None) == result
    assert ticks > 0 and not list(tmp_path.rglob("*.png"))
    assert emit.events[-1]["event"] == {0: "logged_in", 1: "error", 2: "timeout"}[result]


@pytest.mark.parametrize("kind", ["qr", "screen"])
def test_exception_immediately_after_publish(tmp_path, monkeypatch, image, kind):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    service = services.adhoc("https://example.invalid/login")
    page = Mock(url=service.login_url)
    page.is_closed.return_value = False
    page.inner_text.return_value = "QR"
    page.screenshot.return_value = image
    ctx = SimpleNamespace(pages=[], new_page=lambda: page)
    monkeypatch.setattr(flow, "_open", lambda *args: (page, 200))
    out = tmp_path / "out"
    replace = core.os.replace

    def fail_after_save(src, dst):
        replace(src, dst)
        if dst == out / f"custom-{kind}.png":
            raise OSError("after publish")

    monkeypatch.setattr(core.os, "replace", fail_after_save)
    emit = core.Emitter(True, sink=io.StringIO())
    assert flow.login(ctx, service, emit, out=out) == 1
    assert "after publish" in emit.events[-1]["message"]
    assert not list(out.iterdir())


def test_login_sweeps_before_already_logged_in(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    folder = core.subdir("qr")
    for kind in ("qr", "screen"):
        (folder / f"naver-{kind}.png").write_bytes(b"stale")
    monkeypatch.setattr(flow, "check", lambda *_: True)
    emit = core.Emitter(True, sink=io.StringIO())
    assert flow.login(None, services.load()["naver"], emit) == 0
    assert emit.events[-1]["event"] == "already_logged_in"
    assert not list(folder.iterdir())


def test_status_sweeps_killed_worker_but_preserves_active_images(tmp_path, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    out = tmp_path / "out"
    worker = """
import sys
from pathlib import Path
from muse_korea.artifacts import login_images
with login_images("custom") as capture:
    for kind in ("qr", "screen"):
        capture(Path(sys.argv[1]) / f"custom-{kind}.png", b"image")
    print("ready", flush=True)
    sys.stdin.read()
"""
    with subprocess.Popen([sys.executable, "-c", worker, str(out)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert proc.stdout.readline().strip() == "ready"
            assert cli.main(["status", "--offline"]) == 0
            assert len(list(out.glob("*.png"))) == 2
        finally:
            proc.kill()
            proc.wait(timeout=5)
    unrelated = out / "other-qr.png"
    unrelated.write_bytes(b"keep")
    stale = core.subdir("qr") / "naver-screen.png"
    stale.write_bytes(b"stale")
    assert cli.main(["status", "--offline"]) == 0
    assert list(out.iterdir()) == [unrelated]
    assert not stale.exists()


def test_replaced_output_is_not_removed(tmp_path, monkeypatch):
    from muse_korea.artifacts import login_images

    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    path = tmp_path / "custom-qr.png"
    with login_images("custom") as capture:
        capture(path, b"first")
        core.write_private(path, b"replacement")
    assert path.read_bytes() == b"replacement"


def test_cleanup_error_keeps_manifest_for_retry(tmp_path, monkeypatch):
    from muse_korea.artifacts import login_images, sweep

    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    path = tmp_path / "custom-qr.png"
    screen = tmp_path / "custom-screen.png"
    unlink = Path.unlink

    def deny_one(target, *args, **kwargs):
        if target == path:
            raise PermissionError("cannot delete")
        unlink(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_one)
        with pytest.raises(PermissionError, match="cannot delete"):
            with login_images("custom") as capture:
                capture(path, b"image")
                capture(screen, b"image")
    assert path.exists() and not screen.exists()
    sweep()
    assert not path.exists()


@pytest.mark.parametrize("enabled", [False, True])
def test_detached_diagnostics(tmp_path, monkeypatch, enabled):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    monkeypatch.setenv("MUSE_KR_DIAGNOSTICS", str(int(enabled)))

    def launch(command, **options):
        assert options["stdout"] == cli.subprocess.DEVNULL
        if enabled:
            options["stderr"].write(b"diagnostic")
        else:
            assert options["stderr"] == cli.subprocess.DEVNULL
        return SimpleNamespace(pid=42)

    monkeypatch.setattr(cli.subprocess, "Popen", launch)
    monkeypatch.setattr(cli, "_follow", Mock(return_value=0))
    assert cli.main(["login", "naver", "--detach"]) == 0
    log = tmp_path / "login.log"
    assert log.exists() == enabled
    if enabled:
        assert log.read_bytes() == b"diagnostic"
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
