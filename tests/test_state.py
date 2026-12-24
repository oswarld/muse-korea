import json
import stat
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

from muse_korea import cli, core, flow, services, state


@pytest.fixture(autouse=True)
def config(tmp_path, monkeypatch):
    root = tmp_path / "config"
    monkeypatch.setenv("MUSE_KR_HOME", str(root))
    return root


COOKIE = {"name": "sample", "value": "test-marker", "domain": ".naver.com", "path": "/"}


def test_private_encrypted_roundtrip(config):
    ctx = Mock()
    ctx.cookies.return_value = [COOKIE]
    flow.remember_browser("first")
    assert flow.save_state(ctx, services.load().values()) == 1
    flow.remember_browser("second")
    for directory in (config, core.subdir("run")):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    for path in (flow.state_path(), config / "state.key"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert COOKIE["value"] not in path.read_text()
    assert flow.seen_browser() == "second"
    ctx.cookies.return_value = []
    assert flow.restore_state(ctx) == 1
    ctx.add_cookies.assert_called_once_with([COOKIE])


@pytest.mark.parametrize("legacy", [{"browser": "old"}, {"browser": "old", "cookies": [COOKIE]}])
def test_migrate_once(legacy, config):
    path = flow.state_path()
    path.write_text(json.dumps(legacy))
    assert flow.seen_browser() == "old"
    encrypted = path.read_text()
    assert set(json.loads(encrypted)) == {"version", "token"}
    assert state.load_state() == legacy
    assert path.read_text() == encrypted
    path.write_text(json.dumps(legacy))
    with pytest.raises(state.StateError, match="state.json, state.key, state.key.pending"):
        state.load_state()


def test_private_dir_without_chmod(config, monkeypatch):
    monkeypatch.setattr(type(config), "chmod", Mock(side_effect=PermissionError))
    assert core.home().is_dir()


@pytest.mark.parametrize("fault", ["missing", "wrong", "malformed", "truncated", "tampered", "bad_cookie"])
def test_bad_state_preserved_and_keepalive_stops(config, fault, monkeypatch, capsys):
    path = flow.state_path()
    key = config / "state.key"
    if fault == "bad_cookie":
        path.write_text('{"cookies": [1]}')
    else:
        flow.remember_browser("first")
        if fault == "missing":
            key.unlink()
        elif fault == "wrong":
            key.write_bytes(Fernet.generate_key())
        elif fault == "malformed":
            key.write_bytes(b"broken")
        elif fault == "truncated":
            path.write_bytes(b"{")
        else:
            item = json.loads(path.read_text())
            item["token"] = "!" + item["token"][1:]
            path.write_text(json.dumps(item))
    before = path.read_bytes()
    monkeypatch.setattr(cli, "_keepalive_once", lambda args: flow.remember_browser("other"))
    monkeypatch.setattr(cli.time, "sleep", lambda _: pytest.fail("retried damaged state"))
    assert cli.main(["keepalive", "--loop"]) == 1
    assert "state.json" in capsys.readouterr().err
    assert path.read_bytes() == before
    if fault == "missing":
        assert not key.exists()


def test_atomic_write_failure_preserves_existing(config, monkeypatch):
    flow.remember_browser("first")
    monkeypatch.setattr(core.os, "replace", Mock(side_effect=OSError))
    with pytest.raises(state.StateError):
        flow.remember_browser("second")
    assert flow.seen_browser() == "first"
    assert not list(config.glob(".state.*"))


@pytest.mark.parametrize("failure", ["state.json", "state.key"])
def test_retry_interrupted_migration(config, monkeypatch, failure):
    path = flow.state_path()
    legacy = {"browser": "old", "cookies": [COOKIE]}
    original = json.dumps(legacy)
    path.write_text(original)
    replace = core.os.replace
    synced = []
    fsync = core.os.fsync

    def track_sync(fd):
        synced.append(core.os.fstat(fd).st_ino)
        fsync(fd)

    def interrupt(src, dst):
        if dst == config / failure:
            assert stat.S_IMODE(core.os.stat(src).st_mode) == 0o600
            assert core.os.stat(src).st_ino in synced
            raise OSError("interrupted migration")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(core.os, "fsync", track_sync)
        patch.setattr(type(path), "replace", Mock(side_effect=AssertionError))
        patch.setattr(core.os, "replace", interrupt)
        with pytest.raises(state.StateError):
            state.load_state()
    assert (config / "state.key.pending").exists()
    assert (path.read_text() == original) == (failure == "state.json")
    assert not list(config.glob(".state.json.*"))
    assert state.load_state() == state.load_state() == legacy
    assert COOKIE["value"] not in path.read_text()
    assert (config / "state.key").exists()
    assert not (config / "state.key.pending").exists()


def test_migration_retries_after_ciphertext_fsync_failure(config, monkeypatch):
    legacy = {"cookies": [COOKIE]}
    path = flow.state_path()
    path.write_text(json.dumps(legacy))
    fsync = core.os.fsync

    def fail_on_state(fd):
        if stat.S_ISREG(core.os.fstat(fd).st_mode) and (config / "state.key.pending").exists():
            raise OSError("fsync failed")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(core.os, "fsync", fail_on_state)
        with pytest.raises(state.StateError):
            state.load_state()
    assert json.loads(path.read_text()) == legacy
    assert not list(config.glob(".state.json.*"))
    assert state.load_state() == legacy
    assert COOKIE["value"] not in path.read_text()
