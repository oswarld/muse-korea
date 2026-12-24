"""전용 프로필의 Chrome을 백그라운드로 띄워 두고 CDP로 붙는다.

브라우저를 계속 켜 두기 때문에 세션 쿠키가 유지되고, 다른 도구도 같은 포트로 붙을 수 있다.
MUSE_KR_CDP_URL 을 주면 새로 띄우지 않고 이미 실행 중인 브라우저(예: VM의 브라우저)에 붙는다.
지문 위조·탐지 우회는 하지 않는다. 일반 Chrome을 그대로 쓴다.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from . import browser_user
from .browser_user import BrowserError
from .core import diagnostic_log, home, read_json, write_json

LOOPBACK = "127.0.0.1"
DEFAULT_PORT = 9344
PORT_ATTEMPTS = 3
MAC = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
]
LINUX = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "brave-browser"]
WINDOWS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def info_path() -> Path:
    return home() / "browser.json"


def external_endpoint() -> str:
    return os.environ.get("MUSE_KR_CDP_URL", "").strip()


def find_browser() -> str | None:
    """시스템 Chrome 계열을 먼저 찾고, 없으면 Playwright가 내려받은 Chromium을 쓴다."""
    forced = os.environ.get("MUSE_KR_BROWSER")
    if forced:
        return forced if os.path.exists(forced) else shutil.which(forced)
    if sys.platform == "darwin":
        found = next((p for p in MAC if os.path.exists(p)), None)
    elif sys.platform.startswith("win"):
        found = next((p for p in WINDOWS if os.path.exists(p)), None)
    else:
        found = next((shutil.which(n) for n in LINUX if shutil.which(n)), None)
    return found or bundled_chromium()


def bundled_chromium() -> str | None:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            path = pw.chromium.executable_path
        return path if path and os.path.exists(path) else None
    except Exception:
        return None


# VM에는 HTTP_PROXY 가 걸려 있는 일이 많다. 내 컴퓨터의 디버깅 포트까지 프록시로 보내면 연결이 안 된다.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def bypass_proxy_for_local() -> None:
    """Playwright 드라이버와 브라우저도 127.0.0.1 은 프록시를 거치지 않게 한다."""
    for key in ("NO_PROXY", "no_proxy"):
        hosts = [h.strip() for h in os.environ.get(key, "").split(",") if h.strip()]
        os.environ[key] = ",".join(hosts + [h for h in ("127.0.0.1", "localhost") if h not in hosts])


def instance_id(endpoint: str) -> str:
    """브라우저가 켜질 때마다 새로 생기는 식별자. 브라우저가 다시 켜졌는지 알아보는 데 쓴다."""
    if endpoint.startswith(("ws://", "wss://")):
        return endpoint.rstrip("/").rsplit("/", 1)[-1]
    try:
        with _DIRECT.open(endpoint.rstrip("/") + "/json/version", timeout=3) as resp:
            url = json.loads(resp.read().decode("utf-8")).get("webSocketDebuggerUrl", "")
        return url.rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        return ""


def _local_instance(port: int) -> str | None:
    """리스너가 없으면 None, 응답이 올바르지 않으면 빈 문자열. 리디렉션은 따라가지 않는다."""
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=1.5)
    try:
        try:
            conn.connect()
        except OSError:
            return None
        conn.request("GET", "/json/version")
        with conn.getresponse() as response:
            if response.status != 200:
                return ""
            data = json.loads(response.read(65536))
        url = data.get("webSocketDebuggerUrl") if isinstance(data, dict) else None
        prefix = f"ws://{LOOPBACK}:{port}/devtools/browser/"
        if isinstance(url, str) and url.startswith(prefix):
            instance = url[len(prefix):]
            if re.fullmatch(r"[a-zA-Z0-9_-]+", instance):
                return instance
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return ""


def _launch_output(log, offset) -> str:
    # 자식과 공유하는 파일 위치를 옮기지 않고 새 프로세스의 출력만 읽는다.
    if hasattr(os, "pread"):
        data = os.pread(log.fileno(), 1024 * 1024, offset)
    else:
        log.seek(offset)
        data = log.read(1024 * 1024)
    return data.decode("utf-8", "replace")


def _wait_for_browser(proc, log, port: int, offset: int) -> str | None:
    deadline = time.monotonic() + 30
    while True:
        instance = _local_instance(port)
        if instance is not None:
            # HTTP 200이나 다른 Chromium의 응답만으로는 이번에 띄운 프로세스임을 알 수 없다.
            if not instance or proc.poll() is not None:
                return ""
            expected = f"DevTools listening on ws://{LOOPBACK}:{port}/devtools/browser/{instance}"
            if expected not in _launch_output(log, offset).splitlines():
                time.sleep(0.25)  # 소켓을 연 직후의 출력 지연을 허용한다.
                if expected not in _launch_output(log, offset).splitlines():
                    return ""
            return instance if proc.poll() is None else ""
        if proc.poll() is not None:
            return None
        if time.monotonic() >= deadline:
            return ""
        time.sleep(0.25)


def _discard(proc) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


SANDBOX_MARKS = ("No usable sandbox", "Failed to move to new namespace",
                 "The SUID sandbox helper binary was found, but is not configured correctly")
NOISE = ("dbus/", "crashpad", "cpufreq", "DevTools listening", "gpu/", "angle", "vaapi", "fontconfig")


def sandbox_failed(log: str) -> bool:
    return any(mark in log for mark in SANDBOX_MARKS)


def explain(log: str) -> str:
    """브라우저 로그에서 꺼진 이유를 한 줄로 고른다."""
    lib = re.search(r"error while loading shared libraries: (\S+?):", log)
    if lib:
        return f"필요한 라이브러리가 없습니다 ({lib.group(1)}). `python -m playwright install-deps chromium` 을 실행하세요."
    if sandbox_failed(log):
        return "이 환경에서는 Chromium 샌드박스를 쓸 수 없습니다 (권한이 제한된 컨테이너)."
    if re.search(r"Missing X server|Unable to open X display|cannot open display", log, re.I):
        return "화면(DISPLAY)에 연결하지 못했습니다. `apt-get install -y xvfb` 후 다시 시도하세요."
    if re.search(r"SingletonLock|profile appears to be in use|Failed to create .*(profile|user data)", log, re.I):
        return "프로필 폴더를 쓸 수 없습니다 (다른 브라우저가 쓰는 중이거나 쓰기 권한 없음)."
    lines = [ln.strip() for ln in log.splitlines() if ln.strip() and not any(n in ln for n in NOISE)]
    return lines[-1][:240] if lines else "브라우저가 아무 것도 남기지 않고 종료됐습니다."


def _free_port(preferred: int) -> int:
    # 포트 0을 지정하면 운영체제가 현재 비어 있는 임시 포트를 선택한다.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((LOOPBACK, preferred))
            return sock.getsockname()[1]
    except OSError as exc:
        raise BrowserError(f"로컬 디버깅 포트({preferred})를 사용할 수 없습니다. {exc}") from exc


def _local_info() -> dict:
    path = info_path()
    info = read_json(path, {})
    if not info:
        return {}
    port = info.get("port") if isinstance(info, dict) else None
    if (type(port) is not int or not 1 <= port <= 65535
            or info.get("endpoint") != f"http://{LOOPBACK}:{port}"):
        raise BrowserError("browser.json의 로컬 디버깅 주소를 확인하세요.")
    if path.is_symlink():
        raise BrowserError("browser.json에 심볼릭 링크를 사용할 수 없습니다.")
    if path.stat().st_mode & 0o077:
        path.chmod(0o600)
    return info


def _has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _start_xvfb(env: dict, identity: dict) -> int | None:
    """화면이 없는 리눅스(VM)에서 가상 화면을 띄운다. 헤드리스 브라우저는 네이버·쿠팡이 막는다."""
    if not shutil.which("Xvfb"):
        return None
    for number in range(99, 110):
        if os.path.exists(f"/tmp/.X11-unix/X{number}"):
            continue
        proc = subprocess.Popen(
            ["Xvfb", f":{number}", "-screen", "0", "1280x900x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env, **identity,
        )
        time.sleep(0.6)
        if proc.poll() is None:
            env["DISPLAY"] = f":{number}"
            return proc.pid
    return None


def launch_args(binary: str, profile: Path, port: int, headless: bool, sandbox: bool = True) -> list[str]:
    args = [
        binary,
        f"--user-data-dir={profile}",
        f"--remote-debugging-address={LOOPBACK}",
        f"--remote-debugging-port={port}",
        "--no-first-run",
        "--no-default-browser-check",
        "--lang=ko-KR",
        "--accept-lang=ko-KR,ko,en-US,en",  # 영어로 맞춰진 VM에서도 한국어 화면을 받는다
        "--window-size=1280,900",
        "--disable-session-crashed-bubble",
        "--hide-crash-restore-bubble",
    ]
    if sys.platform == "darwin":
        args.append("--use-mock-keychain")  # 키체인 허용 창이 뜨지 않게 한다
    elif sys.platform.startswith("linux"):
        args.append("--password-store=basic")  # 키링이 없는 VM에서도 쿠키를 저장한다
        if not sandbox:
            args.append("--no-sandbox")
    if headless:
        args.append("--headless=new")
    args.append("about:blank")
    return args


def _reuse_info(info: dict) -> dict:
    if info.get("sandbox") is False:
        # 다른 작업의 탭과 세션이 열려 있을 수 있어 자동으로 종료하지 않는다.
        return {**info, "warning": (
            "경고! 실행 중인 Chromium의 샌드박스가 꺼져 있습니다 (--no-sandbox). "
            "작업을 마친 뒤 `muse-kr browser stop`으로 종료하고 다시 시작하세요.")}
    return info


def _warn(message: str, emit) -> None:
    print(message, file=sys.stderr, flush=True)
    if emit:
        emit("info", message=message)


def start(headless: bool | None = None, *, emit=None) -> dict:
    """브라우저가 없으면 띄우고, 접속 정보를 돌려준다."""
    bypass_proxy_for_local()
    if external_endpoint():
        return {"endpoint": external_endpoint(), "external": True, "started": False}
    info = _local_info()
    current = _local_instance(info["port"]) if info else None
    if current is not None:
        if not current or info.get("instance") != current:
            raise BrowserError("저장된 CDP 주소에서 브라우저를 확인할 수 없습니다. "
                               "작업을 마친 뒤 `muse-kr browser stop`을 실행하고 다시 시작하세요.")
        info = _reuse_info(info)
        if info.get("warning"):
            _warn(info["warning"], emit)
        return {**info, "started": False}

    try:
        preferred = int(os.environ.get("MUSE_KR_PORT") or DEFAULT_PORT)
        if not 0 <= preferred <= 65535:
            raise ValueError
    except ValueError as exc:
        raise BrowserError("MUSE_KR_PORT에는 0~65535 사이의 정수를 지정하세요.") from exc

    binary = find_browser()
    if not binary:
        raise BrowserError("Chrome/Chromium을 찾지 못했습니다. `muse-kr setup` 을 먼저 실행하세요.")
    if headless is None:
        headless = os.environ.get("MUSE_KR_HEADLESS") == "1"
    env = dict(os.environ)
    if sys.platform.startswith("linux"):
        # 리눅스 Chrome은 --lang 보다 환경변수를 따른다. VM은 대개 영어라 사이트가 영어 화면을 주고,
        # 그러면 "QR코드 로그인" 같은 한글 버튼을 찾지 못한다.
        env["LANGUAGE"] = "ko_KR:ko:en_US:en"
    binary, profile, identity = browser_user.prepare(binary, env)
    xvfb_pid = None
    warning = ""
    if sys.platform.startswith("linux") and not headless and not _has_display():
        xvfb_pid = _start_xvfb(env, identity)
        if xvfb_pid is None:
            headless = True
            warning = "화면(DISPLAY)도 Xvfb도 없어 헤드리스로 실행합니다. 네이버·쿠팡은 헤드리스를 차단합니다. `apt-get install -y xvfb` 후 `muse-kr browser stop` 하고 다시 시도하세요."

    # Linux root로 그대로 실행하는 Chromium은 샌드박스를 지원하지 않는다.
    root = sys.platform.startswith("linux") and not identity and os.geteuid() == 0
    sandbox = not root and os.environ.get("MUSE_KR_NO_SANDBOX") != "1"
    next_port = preferred
    tried_ports = set()
    try:
        for attempt in range(1, PORT_ATTEMPTS + 1):
            if preferred and next_port == 0:
                tried_ports.add(preferred)
                _warn(f"지정한 포트({preferred})에서 CDP를 시작하지 못해 다른 로컬 포트로 재시도합니다.", emit)
                preferred = 0
            requested, next_port = next_port, 0
            try:
                port = _free_port(requested)
                if port in tried_ports:
                    raise BrowserError(f"이미 시도한 디버깅 포트({port})가 다시 선택됐습니다.")
            except BrowserError:
                if attempt == PORT_ATTEMPTS:
                    raise
                continue
            tried_ports.add(port)
            with diagnostic_log("browser.log", fallback=lambda: tempfile.TemporaryFile(dir=home())) as log:
                offset = log.seek(0, os.SEEK_END)
                proc = subprocess.Popen(
                    launch_args(binary, profile, port, headless, sandbox),
                    stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env, start_new_session=True, **identity,
                )
                try:
                    instance = _wait_for_browser(proc, log, port, offset)
                    if instance:
                        break
                    output = _launch_output(log, offset)
                except BaseException:
                    _discard(proc)
                    raise
            if instance is not None:
                _discard(proc)
                if attempt == PORT_ATTEMPTS:
                    raise BrowserError(f"디버깅 포트({port})에서 실행한 브라우저의 CDP 식별자를 확인할 수 없습니다.")
                continue
            # 충돌한 리스너와 자식이 모두 사라진 경우도 새 포트에서 재시도한다.
            sandbox_error = sandbox_failed(output)
            can_fallback = sandbox and sys.platform.startswith("linux") and os.environ.get("MUSE_KR_NO_SANDBOX") != "0"
            if attempt == PORT_ATTEMPTS or (sandbox_error and not can_fallback):
                raise BrowserError(f"브라우저가 바로 종료됐습니다. {explain(output)}")
            if sandbox_error:
                # 샌드박스 문제만 해결해 다시 띄울 때는 같은 포트를 먼저 시도한다.
                next_port = port
                tried_ports.remove(port)
                sandbox = False
                warning = (warning + " " if warning else "") + (
                    "경고! Chromium 샌드박스 실행 실패로 보호 기능 없이 `--no-sandbox`로 다시 시도합니다. "
                    "재시도를 막으려면 MUSE_KR_NO_SANDBOX=0 으로 설정하세요.")
                _warn(warning, emit)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _kill(xvfb_pid)
        raise BrowserError(f"브라우저를 실행하지 못했습니다. 실행 파일과 권한을 확인하세요. {exc}") from exc
    except BaseException:
        _kill(xvfb_pid)
        raise
    info = {
        "endpoint": f"http://{LOOPBACK}:{port}", "port": port, "instance": instance,
        "pid": proc.pid, "xvfb_pid": xvfb_pid,
        "binary": binary, "headless": bool(headless), "sandbox": sandbox, "profile": str(profile),
    }
    try:
        write_json(info_path(), info)
    except OSError as exc:
        _kill(proc.pid, xvfb_pid)
        raise BrowserError("browser.json에 접속 정보를 저장할 수 없어 브라우저를 종료했습니다.") from exc
    if sandbox and warning and emit:
        emit("info", message=warning)
    return {**info, "started": True, "warning": warning}


def _kill(*pids) -> bool:
    killed = False
    for pid in pids:
        if not pid:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed = True
        except (OSError, ProcessLookupError):
            pass
    return killed


def check() -> tuple[str | None, str]:
    """실제로 띄워 본다. (실패 이유 또는 None, 알릴 말) 을 돌려준다. 원래 꺼져 있었으면 다시 끈다."""
    if external_endpoint():
        try:
            with _DIRECT.open(external_endpoint().rstrip("/") + "/json/version", timeout=3):
                return None, ""
        except Exception as exc:
            return f"MUSE_KR_CDP_URL 에 연결하지 못했습니다: {str(exc)[:160]}", ""
    try:
        info = start()
    except BrowserError as exc:
        return str(exc), ""
    if info.get("started"):
        stop()
    return None, info.get("warning", "")


def driver_error() -> str | None:
    """Playwright 드라이버(node)가 도는지 본다. 리눅스 arm64 에서는 libatomic1 이 없으면 실행되지 않는다."""
    try:
        from playwright.sync_api import sync_playwright

        sync_playwright().start().stop()
        return None
    except Exception as exc:
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200]
        try:  # 드라이버가 죽은 진짜 이유는 node 의 오류 출력에 있다
            from playwright._impl._driver import compute_driver_executable

            node = str(compute_driver_executable()[0])
            done = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10)
            if done.returncode != 0 and done.stderr.strip():
                reason = done.stderr.strip().splitlines()[-1][:240]
        except Exception:
            pass
        return reason


def stop() -> bool:
    """우리가 띄운 브라우저만 끈다. 외부 브라우저(MUSE_KR_CDP_URL)는 건드리지 않는다."""
    info = _local_info()
    stopped = _kill(info.get("pid"), info.get("xvfb_pid"))
    try:
        info_path().unlink()
    except OSError:
        pass
    return stopped


def status() -> dict:
    if external_endpoint():
        return {"external": True, "endpoint": external_endpoint()}
    info = _local_info()
    running = bool(info.get("instance") and _local_instance(info["port"]) == info["instance"])
    if not running:
        return {**info, "running": False}
    return {**_reuse_info(info), "running": True}


def ensure_tab(endpoint: str) -> None:
    """탭이 하나도 없으면(macOS에서 창을 모두 닫은 경우) CDP 연결이 실패하므로 빈 탭을 연다."""
    base = endpoint.rstrip("/")
    try:
        with _DIRECT.open(f"{base}/json/list", timeout=3) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        if any(t.get("type") == "page" for t in targets):
            return
        request = urllib.request.Request(f"{base}/json/new?about:blank", method="PUT")
        _DIRECT.open(request, timeout=3).close()
        time.sleep(0.3)
    except Exception:
        pass  # 연결 단계에서 구체적인 오류를 낸다


@contextmanager
def session(headless: bool | None = None, *, emit=None):
    """(context, 시작 정보) 를 넘긴다. 끝나도 브라우저는 계속 켜 둔다."""
    from playwright.sync_api import sync_playwright

    info = start(headless, emit=emit)
    ensure_tab(info["endpoint"])
    if info.get("external"):
        info = {**info, "instance": instance_id(info["endpoint"])}
        target = info["endpoint"]
    else:
        # Playwright가 /json/version에서 다른 주소를 다시 선택하지 않도록 검증한 URL로 붙는다.
        target = f"ws://{LOOPBACK}:{info['port']}/devtools/browser/{info['instance']}"
    pw = sync_playwright().start()
    try:
        try:
            browser = pw.chromium.connect_over_cdp(target)
        except Exception as exc:
            reason = str(exc).splitlines()[0][:200]
            raise BrowserError(f"브라우저에 연결하지 못했습니다 ({info['endpoint']}): {reason}") from exc
        if not browser.contexts:
            raise BrowserError("브라우저에 기본 컨텍스트가 없습니다.")
        yield browser.contexts[0], info
    finally:
        pw.stop()  # 연결만 끊는다


def keep_one_tab(context, closing) -> None:
    """리눅스 Chrome은 마지막 창이 닫히면 종료되므로 탭 하나는 남긴다."""
    others = [p for p in context.pages if p is not closing and not p.is_closed()]
    if not others:
        context.new_page().goto("about:blank")


def dump_info() -> str:
    return json.dumps(status(), ensure_ascii=False)
