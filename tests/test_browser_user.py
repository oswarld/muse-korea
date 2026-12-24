import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from muse_korea import browser, browser_user, core

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX account switching")
USER = SimpleNamespace(pw_uid=1234, pw_gid=1235)


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("MUSE_KR_CDP_URL", raising=False)
    monkeypatch.delenv("MUSE_KR_NO_SANDBOX", raising=False)
    monkeypatch.setenv("MUSE_KR_DROP_PRIVILEGE", "1")
    monkeypatch.setattr(browser.sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(browser_user, "_account", lambda: USER)
    base = tmp_path / "base"
    base.mkdir()
    # 일반 사용자로 테스트할 때도 복사본의 초기 소유권은 root:root로 가정한다.
    path_stat = Path.stat

    def root_stat(path, **kwargs):
        info = path_stat(path, **kwargs)
        if not path.is_relative_to(base):
            return info
        fields = list(info)
        fields[stat.ST_UID] = fields[stat.ST_GID] = 0
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", root_stat)
    monkeypatch.setattr(Path, "lstat", lambda path: root_stat(path, follow_symlinks=False))
    monkeypatch.setattr(browser_user, "BASE", base)
    monkeypatch.setattr(browser_user, "_prepare_base", lambda: None)
    monkeypatch.setattr(os, "chown", Mock())
    monkeypatch.setattr(browser, "find_browser", lambda: "/usr/bin/chromium")
    monkeypatch.setattr(browser, "_kill", Mock())
    return base


def test_create_system_account(monkeypatch):
    import pwd

    monkeypatch.setattr(pwd, "getpwnam", Mock(side_effect=[KeyError, USER]))
    run = Mock()
    monkeypatch.setattr(browser_user.subprocess, "run", run)
    assert browser_user._account() == USER
    command = run.call_args.args[0]
    assert command[0] == "useradd" and "--system" in command and command[-1] == "muse-kr"


@pytest.mark.parametrize("existing", [False, True], ids=["fresh", "root-only"])
def test_shared_chromium_permissions(root, tmp_path, monkeypatch, existing):
    monkeypatch.setenv("HOME", str(tmp_path))
    owners = {}

    def record_owner(path, uid, gid, *, follow_symlinks=True):
        owners[path.stat(follow_symlinks=follow_symlinks).st_ino] = (uid, gid)

    os.chown.side_effect = record_owner
    source = tmp_path / ".cache/ms-playwright/chromium-1259/chrome-linux64"
    source.mkdir(parents=True)
    target = root / "chromium-1259"
    tree = target if existing else source
    (tree / "locales").mkdir(parents=True)
    tree.chmod(0o2770)
    (tree / "locales").chmod(0o700)
    for name, mode in [("chrome", 0o600), ("chrome_crashpad_handler", 0o700), ("locales/ko.pak", 0o600)]:
        (tree / name).write_bytes(b"test")
        (tree / name).chmod(mode)
    outside = tmp_path / "private"
    outside.touch(mode=0o600)
    (tree / "link").symlink_to(outside)
    if existing:
        (source / "chrome").write_bytes(b"new")

    binary, _, identity = browser_user.prepare(str(source / "chrome"), {})

    assert Path(binary) == target / "chrome"
    assert Path(binary).read_bytes() == b"test"
    for name in [".", "locales", "chrome", "chrome_crashpad_handler", "locales/ko.pak"]:
        info = (target / name).stat()
        assert stat.S_IMODE(info.st_mode) == (0o640 if name.endswith(".pak") else 0o750)
        assert owners[info.st_ino] == (-1, identity["group"])
    assert stat.S_IMODE(outside.stat().st_mode) == 0o600
    assert outside.stat().st_ino not in owners
    if not existing:
        assert stat.S_IMODE((source / "chrome").stat().st_mode) == 0o600


def test_shared_chromium_rejects_linked_tree(root, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    source = tmp_path / ".cache/ms-playwright/chromium-1259/chrome-linux64/chrome"
    outside = tmp_path / "private"
    outside.mkdir(mode=0o700)
    outside.chmod(0o700)
    (root / "chromium-1259").symlink_to(outside)
    with pytest.raises(browser_user.BrowserError):
        browser_user.prepare(str(source), {})
    assert stat.S_IMODE(outside.stat().st_mode) == 0o700


@pytest.mark.parametrize("platform,enabled", [("linux", False), ("darwin", True)])
def test_keep_original_profile(root, monkeypatch, platform, enabled):
    monkeypatch.setattr(browser.sys, "platform", platform)
    if not enabled:
        monkeypatch.delenv("MUSE_KR_DROP_PRIVILEGE")
    monkeypatch.setattr(browser_user, "_account", Mock(side_effect=AssertionError))
    assert browser_user.prepare("chrome", {}) == ("chrome", core.home() / "profile", {})
    assert not list(root.iterdir())


def test_default_root_launch(root, monkeypatch):
    monkeypatch.setenv("MUSE_KR_DIAGNOSTICS", "1")
    monkeypatch.delenv("MUSE_KR_DROP_PRIVILEGE")
    monkeypatch.setattr(browser, "_wait_for_browser", lambda *_: "our-browser")
    launch = Mock(return_value=SimpleNamespace(pid=42))
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    assert browser.start(headless=True)["sandbox"] is False
    assert "--no-sandbox" in launch.call_args.args[0]
    assert "user" not in launch.call_args.kwargs
    assert (core.home() / "browser.log").is_file()


@pytest.mark.parametrize("disable", [True, False])
def test_root_launch_migrates_profile_and_drops_privileges(root, monkeypatch, disable):
    old = core.subdir("profile")
    (old / "Default").mkdir()
    (old / "Default" / "data").write_bytes(b"test")
    if disable:
        monkeypatch.setenv("MUSE_KR_NO_SANDBOX", "1")
    monkeypatch.setattr(browser, "_wait_for_browser", lambda *_: "our-browser")
    launch = Mock(return_value=SimpleNamespace(pid=42))
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    info = browser.start(headless=True)
    assert info["sandbox"] is not disable
    assert ("--no-sandbox" in launch.call_args.args[0]) == disable
    options = launch.call_args.kwargs
    assert options["user"] == USER.pw_uid and options["group"] == USER.pw_gid
    assert options["extra_groups"] == [] and "MUSE_KR_HOME" not in options["env"]
    profile = Path(info["profile"])
    assert profile.parent == root and not old.exists()
    assert (profile / "Default" / "data").read_bytes() == b"test"
    for path in [profile, Path(options["env"]["HOME"])]:
        assert path.stat().st_mode & 0o777 == 0o700
        os.chown.assert_any_call(path, USER.pw_uid, USER.pw_gid)
    assert all(call.args[0].is_relative_to(root) for call in os.chown.call_args_list)


@pytest.mark.parametrize("reason,strict,fallback,expected_attempts", [
    ("No usable sandbox!", False, True, 2),
    ("No usable sandbox!", True, False, 1),
    ("zygote_host_impl_linux.cc: unrelated error", False, False, 3),
])
def test_disable_sandbox_only_on_sandbox_failure(root, monkeypatch, reason, strict, fallback, expected_attempts, capsys):
    attempts = []

    def launch(args, **options):
        attempts.append(args)
        assert options["user"] == USER.pw_uid
        options["stderr"].write(reason.encode())
        options["stderr"].flush()
        return SimpleNamespace(pid=42, poll=lambda: 1)

    if strict:
        monkeypatch.setenv("MUSE_KR_NO_SANDBOX", "0")
    ports = iter([41002, 41003])
    choose = Mock(side_effect=lambda preferred: preferred or next(ports))
    monkeypatch.setattr(browser, "_free_port", choose)
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    monkeypatch.setattr(browser, "_wait_for_browser", lambda *_: "our-browser" if fallback and len(attempts) == 2 else None)
    if fallback:
        # 샌드박스 실패는 포트 충돌이 아니다.
        info = browser.start(headless=True)
        assert not info["sandbox"] and "--no-sandbox" in info["warning"]
        assert [call.args[0] for call in choose.call_args_list] == [9344, 9344]
        assert "--no-sandbox" in attempts[1] and "--no-sandbox" in capsys.readouterr().err
    else:
        with pytest.raises(browser.BrowserError):
            browser.start(headless=True)
        assert all("--no-sandbox" not in args for args in attempts)
    assert len(attempts) == expected_attempts
    assert "--no-sandbox" not in attempts[0]


def test_account_failure_never_launches_as_root(root, monkeypatch):
    monkeypatch.setattr(browser_user, "_account", Mock(side_effect=browser.BrowserError("account")))
    launch = Mock()
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    with pytest.raises(browser.BrowserError, match="account"):
        browser.start(headless=True)
    launch.assert_not_called()


def test_warn_on_every_unsandboxed_reuse(root, monkeypatch, capsys):
    core.write_json(browser.info_path(), {
        "port": 8123, "endpoint": "http://127.0.0.1:8123", "sandbox": False, "instance": "our-browser",
    })
    monkeypatch.setattr(browser, "_local_instance", lambda port: "our-browser")
    for _ in range(2):
        info = browser.start()
        assert not info["started"]
        assert "--no-sandbox" in info["warning"]
        assert info["warning"] in capsys.readouterr().err
        assert browser.status()["warning"] == info["warning"]
    browser._kill.assert_not_called()


@pytest.mark.skipif(not browser.sys.platform.startswith("linux"), reason="Linux worker fixture")
def test_worker_warns_before_cdp_connection_failure(root, monkeypatch):
    from muse_korea import cli

    core.write_json(browser.info_path(), {
        "port": 8123, "endpoint": "http://127.0.0.1:8123", "sandbox": False, "instance": "our-browser",
    })
    monkeypatch.setattr(browser, "_local_instance", lambda port: "our-browser")
    monkeypatch.setattr(browser, "ensure_tab", Mock(side_effect=browser.BrowserError("unavailable")))
    assert cli.main(["login", "naver", "--worker"]) == 1
    warning, error = cli._read_events("naver")
    assert warning["event"] == "info" and "--no-sandbox" in warning["message"]
    assert error["event"] == "error"
