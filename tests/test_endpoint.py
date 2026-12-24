import errno
import json
import os
import socket
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock

import pytest

from muse_korea import browser, core


@pytest.fixture
def local_browser(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSE_KR_HOME", str(tmp_path))
    monkeypatch.delenv("MUSE_KR_PORT", raising=False)
    monkeypatch.delenv("MUSE_KR_CDP_URL", raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 1001, raising=False)
    monkeypatch.setattr(browser, "find_browser", lambda: "/usr/bin/chromium")


@pytest.fixture
def launch(local_browser, monkeypatch):
    monkeypatch.setattr(browser, "_local_instance", lambda port: "our-browser")
    monkeypatch.setattr(browser, "_wait_for_browser", lambda *_: "our-browser")
    popen = Mock(return_value=Mock(pid=1234))
    monkeypatch.setattr(browser.subprocess, "Popen", popen)
    return popen


@pytest.mark.parametrize("override", [False, True])
def test_endpoint_and_launch_flags(launch, monkeypatch, override):
    preferred = 41001 if override else 9344
    if override:
        monkeypatch.setenv("MUSE_KR_PORT", str(preferred))
    choose = Mock(return_value=preferred)
    monkeypatch.setattr(browser, "_free_port", choose)
    info = browser.start(headless=True)
    choose.assert_called_once_with(preferred)
    port = info["port"]
    assert preferred == port
    args = launch.call_args.args[0]
    assert "--remote-debugging-address=127.0.0.1" in args
    assert f"--remote-debugging-port={port}" in args
    path = browser.info_path()
    assert json.loads(path.read_text())["endpoint"] == info["endpoint"] == f"http://127.0.0.1:{port}"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.chmod(0o644)
    assert not browser.start()["started"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    launch.assert_called_once()


def test_default_port_conflict(launch, monkeypatch):
    choose = Mock(side_effect=[browser.BrowserError("busy"), 41002])
    monkeypatch.setattr(browser, "_free_port", choose)
    assert browser.start(headless=True)["port"] == 41002
    assert [call.args[0] for call in choose.call_args_list] == [9344, 0]


def test_legacy_browser_requires_restart(launch):
    info = {"port": 9344, "endpoint": "http://127.0.0.1:9344", "pid": 42}
    core.write_json(browser.info_path(), info)
    with pytest.raises(browser.BrowserError, match="muse-kr browser stop"):
        browser.start()
    assert browser.status() == {**info, "running": False}
    assert core.read_json(browser.info_path(), {}) == info
    launch.assert_not_called()


def test_stopped_browser_retains_info(launch, monkeypatch):
    browser.start(headless=True)
    saved = core.read_json(browser.info_path(), {})
    monkeypatch.setattr(browser, "_local_instance", lambda port: None)
    assert browser.status() == {**saved, "running": False}


def test_busy_explicit_port(launch, monkeypatch, capsys):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        busy = sock.getsockname()[1]
        monkeypatch.setenv("MUSE_KR_PORT", str(busy))
        info = browser.start(headless=True)
    assert info["port"] != busy
    assert str(busy) in capsys.readouterr().err
    launch.assert_called_once()


def test_port_selection_failures_are_bounded(launch, monkeypatch):
    choose = Mock(side_effect=browser.BrowserError("bind failed"))
    monkeypatch.setattr(browser, "_free_port", choose)
    with pytest.raises(browser.BrowserError, match="bind failed"):
        browser.start(headless=True)
    assert choose.call_count == 3
    launch.assert_not_called()
    assert not browser.info_path().exists()


def test_skip_previously_busy_port_if_selected_again(launch, monkeypatch):
    monkeypatch.setenv("MUSE_KR_PORT", "41001")
    choose = Mock(side_effect=[browser.BrowserError("busy"), 41001, 41002])
    monkeypatch.setattr(browser, "_free_port", choose)
    assert browser.start(headless=True)["port"] == 41002
    launch.assert_called_once()


@pytest.mark.parametrize("recover", [True, False])
def test_port_conflict_child_exits_before_identity_check(local_browser, monkeypatch, recover):
    monkeypatch.setenv("MUSE_KR_PORT", "41001")
    choose = Mock(side_effect=[41001, 41002, 41003])
    monkeypatch.setattr(browser, "_free_port", choose)
    ports = []

    def launch(args, **options):
        assert not browser.info_path().exists()
        port = int(next(arg.split("=")[1] for arg in args if arg.startswith("--remote-debugging-port=")))
        ports.append(port)
        proc = Mock(pid=1000 + len(ports))
        if recover and len(ports) == 2:
            line = f"DevTools listening on ws://127.0.0.1:{port}/devtools/browser/verified"
            proc.poll.return_value = None
        else:
            line = "bind() failed: Address already in use (98)"
            proc.poll.return_value = 1
        options["stderr"].write((line + "\n").encode())
        options["stderr"].flush()
        return proc

    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    # 충돌한 리스너도 검사 전에 사라져 종료된 자식만 남았다.
    monkeypatch.setattr(browser, "_local_instance", lambda port: "verified" if recover and port == 41002 else None)
    if recover:
        info = browser.start(headless=True)
        assert ports == [41001, 41002]
        assert info["port"] == 41002 and info["sandbox"]
        assert json.loads(browser.info_path().read_text())["instance"] == "verified"
    else:
        with pytest.raises(browser.BrowserError, match="Address already in use"):
            browser.start(headless=True)
        assert ports == [41001, 41002, 41003]
        assert not browser.info_path().exists()
    assert [call.args[0] for call in choose.call_args_list] == [41001] + [0] * (len(ports) - 1)


def test_external_override_not_persisted(launch, monkeypatch):
    endpoint = "http://127.0.0.1:8130"
    monkeypatch.setenv("MUSE_KR_CDP_URL", endpoint)
    assert browser.start()["endpoint"] == endpoint
    assert not browser.info_path().exists()
    launch.assert_not_called()


def test_reject_nonlocal_endpoint_file(launch):
    core.write_json(browser.info_path(), {"port": 1234, "endpoint": "http://example.invalid:1234"})
    with pytest.raises(browser.BrowserError, match="browser.json"):
        browser.start()
    launch.assert_not_called()


def test_shutdown_if_endpoint_write_fails(launch, monkeypatch):
    kill = Mock()
    monkeypatch.setattr(browser, "_kill", kill)
    monkeypatch.setattr(browser, "write_json", Mock(side_effect=OSError))
    with pytest.raises(browser.BrowserError, match="browser.json"):
        browser.start(headless=True)
    kill.assert_called_once_with(1234, None)


def test_racing_listener_is_rejected_before_publishing(local_browser, monkeypatch):
    servers = []
    processes = []

    # 오프라인 네임스페이스에서 루프백이 내려간 경우에도 HTTP 요청과 응답을 검증한다.
    def connect(connection):
        address = (connection.host, connection.port)
        assert address[0] == "127.0.0.1"
        server = next(s for s in servers if s.server_port == address[1])
        client, peer = socket.socketpair()
        client.settimeout(connection.timeout)
        threading.Thread(target=server.process_request, args=(peer, address), daemon=True).start()
        connection.sock = client

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", 0)) == errno.ENETUNREACH:
            monkeypatch.setattr(browser.http.client.HTTPConnection, "connect", connect)

    class Version(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/json/version"
            url = f"ws://127.0.0.1:{self.server.server_port}/devtools/browser/{self.server.instance}"
            body = json.dumps({"Browser": "Chrome/130", "webSocketDebuggerUrl": url}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def launch(args, **options):
        assert not browser.info_path().exists()
        port = int(next(arg.split("=")[1] for arg in args if arg.startswith("--remote-debugging-port=")))
        server = HTTPServer(("127.0.0.1", port), Version)
        server.instance = "other-browser" if not servers else "our-browser"
        servers.append(server)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        log = options["stderr"]
        log.write(f"DevTools listening on ws://127.0.0.1:{port}/devtools/browser/our-browser\n".encode())
        log.flush()
        proc = Mock(pid=1234 + len(servers))
        proc.poll.return_value = None
        processes.append(proc)
        return proc

    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    try:
        info = browser.start(headless=True)
        assert len(servers) == 2
        assert servers[0].server_port != info["port"] == servers[1].server_port
        processes[0].terminate.assert_called_once()
        processes[0].wait.assert_called_once()
        processes[1].terminate.assert_not_called()
        saved = json.loads(browser.info_path().read_text())
        assert saved["port"] == info["port"] and saved["instance"] == "our-browser"
        assert browser.start()["started"] is False
        servers[1].instance = "replaced"
        assert not browser.status()["running"]
        with pytest.raises(browser.BrowserError, match="CDP"):
            browser.start()
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


@pytest.mark.parametrize("fixed", [False, True])
def test_unverified_listener_never_published(local_browser, monkeypatch, fixed):
    if fixed:
        monkeypatch.setenv("MUSE_KR_PORT", "41001")
    monkeypatch.setattr(browser, "_free_port", Mock(side_effect=[41001, 41002, 41003]))
    proc = Mock(pid=1234)
    proc.poll.return_value = None
    launch = Mock(return_value=proc)
    monkeypatch.setattr(browser.subprocess, "Popen", launch)
    monkeypatch.setattr(browser, "_local_instance", lambda port: "")
    with pytest.raises(browser.BrowserError, match="CDP"):
        browser.start(headless=True)
    assert proc.terminate.call_count == launch.call_count == 3
    if fixed:
        assert f"--remote-debugging-port={os.environ['MUSE_KR_PORT']}" in launch.call_args_list[0].args[0]
    assert not browser.info_path().exists()


def test_matching_response_cannot_revive_exited_browser(local_browser, monkeypatch):
    def exited(args, **options):
        port = next(arg.split("=")[1] for arg in args if arg.startswith("--remote-debugging-port="))
        options["stderr"].write(f"DevTools listening on ws://127.0.0.1:{port}/devtools/browser/same-id\n".encode())
        options["stderr"].flush()
        proc = Mock()
        proc.poll.return_value = 1
        return proc

    monkeypatch.setattr(browser.subprocess, "Popen", exited)
    monkeypatch.setattr(browser, "_local_instance", lambda port: "same-id")
    with pytest.raises(browser.BrowserError, match="CDP"):
        browser.start(headless=True)
    assert not browser.info_path().exists()


def test_old_diagnostic_output_cannot_verify_new_launch(local_browser, monkeypatch):
    monkeypatch.setenv("MUSE_KR_DIAGNOSTICS", "1")
    log = core.home() / "browser.log"
    log.write_text("DevTools listening on ws://127.0.0.1:9344/devtools/browser/old\n")
    monkeypatch.setattr(browser, "_local_instance", lambda port: "old")
    monkeypatch.setattr(browser, "_free_port", Mock(side_effect=[9344, 41001, 41002]))
    proc = Mock()
    proc.poll.return_value = None
    monkeypatch.setattr(browser.subprocess, "Popen", Mock(return_value=proc))
    with pytest.raises(browser.BrowserError, match="CDP"):
        browser.start(headless=True)
    assert proc.terminate.call_count == 3
    assert not browser.info_path().exists()
