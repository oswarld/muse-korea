"""root의 키와 실행 기록은 공개하지 않고 Chrome 전용 디렉터리만 넘긴다."""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from itertools import chain
from pathlib import Path

from .core import home, subdir

ACCOUNT = "muse-kr"
BASE = Path("/var/lib/muse-kr")


class BrowserError(RuntimeError):
    pass


def _account():
    import pwd

    try:
        user = pwd.getpwnam(ACCOUNT)
    except KeyError:
        try:
            subprocess.run(
                ["useradd", "--system", "--user-group", "--no-create-home",
                 "--home-dir", "/nonexistent", "--shell", "/usr/sbin/nologin", ACCOUNT],
                check=True, capture_output=True, timeout=15,
            )
            user = pwd.getpwnam(ACCOUNT)
        except (KeyError, OSError, subprocess.SubprocessError) as exc:
            raise BrowserError("브라우저 전용 계정 muse-kr을 만들 수 없습니다. 일반 사용자로 실행하세요.") from exc
    if user.pw_uid == 0 or user.pw_gid == 0:
        raise BrowserError("muse-kr 계정에 root 권한이 있습니다. 실행을 중단합니다.")
    return user


def _prepare_base() -> None:
    BASE.mkdir(mode=0o711, exist_ok=True)
    if BASE.is_symlink() or BASE.stat().st_uid != 0 or BASE.stat().st_mode & 0o022:
        raise BrowserError(f"브라우저 상위 폴더 권한이 안전하지 않습니다. {BASE}")
    BASE.chmod(0o711)


def _browser_dir(path: Path, user, legacy: Path | None = None) -> Path:
    # 부모는 root만 쓸 수 있다. 전용 계정에 넘긴 트리를 root로 다시 순회하지 않는다.
    if path.is_symlink() or (legacy is not None and legacy.is_symlink()):
        raise BrowserError("브라우저 폴더에 심볼릭 링크를 사용할 수 없습니다.")
    if legacy is not None and legacy.exists():
        if path.exists():
            raise BrowserError(f"이전 프로필과 새 프로필이 모두 있습니다. {legacy} 및 {path}를 확인하세요.")
        legacy.chmod(0o700)
        shutil.move(legacy, path)
    path.mkdir(mode=0o700, exist_ok=True)
    owner = path.stat().st_uid
    if owner not in (0, user.pw_uid):
        raise BrowserError(f"브라우저 폴더 소유자가 다릅니다. {path}")
    path.chmod(0o700)
    if owner == 0:
        for child in path.rglob("*"):
            os.chown(child, user.pw_uid, user.pw_gid, follow_symlinks=False)
        os.chown(path, user.pw_uid, user.pw_gid)
    return path


def _prepare_binary_tree(tree: Path, executable: str, gid: int) -> None:
    # root 소유를 유지하고 전용 그룹에만 읽기와 필요한 실행 권한을 준다.
    binary = tree / executable
    for path in chain([tree], tree.rglob("*")):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) and path not in (tree, binary):
            continue
        if info.st_uid != 0:
            raise BrowserError(f"브라우저 파일 소유자가 다릅니다. {path}")
        if stat.S_ISDIR(info.st_mode):
            mode = 0o750
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            mode = 0o750 if path == binary or info.st_mode & 0o111 else 0o640
        else:
            raise BrowserError(f"브라우저 파일 형식이 안전하지 않습니다. {path}")
        if stat.S_IMODE(info.st_mode) != mode:
            path.chmod(mode)
        if info.st_gid != gid:
            os.chown(path, -1, gid, follow_symlinks=False)


def _shared_binary(binary: str, gid: int) -> str:
    # Playwright 기본 설치 위치인 /root/.cache 아래는 전용 계정이 통과할 수 없다.
    source = Path(binary).absolute()
    if not source.is_relative_to(Path.home() / ".cache/ms-playwright"):
        return str(source)
    if not source.parent.parent.name.startswith("chromium-"):
        return binary
    target = BASE / source.parent.parent.name
    if target.exists():
        _prepare_binary_tree(target, source.name, gid)
    else:
        with tempfile.TemporaryDirectory(dir=BASE) as tmp:
            staged = Path(tmp) / "chrome"
            shutil.copytree(source.parent, staged, symlinks=True)
            _prepare_binary_tree(staged, source.name, gid)
            staged.rename(target)
    return str(target / source.name)


def prepare(binary: str, env: dict) -> tuple[str, Path, dict]:
    if (os.environ.get("MUSE_KR_DROP_PRIVILEGE") != "1"
            or not sys.platform.startswith("linux") or os.geteuid() != 0):
        return binary, subdir("profile"), {}

    user = _account()
    try:
        _prepare_base()
        root = home().resolve()
        tag = hashlib.sha256(os.fsencode(root)).hexdigest()[:24]
        profile = _browser_dir(BASE / f"profile-{tag}", user, root / "profile")
        user_home = _browser_dir(BASE / f"home-{tag}", user)
        binary = _shared_binary(binary, user.pw_gid)
    except OSError as exc:
        raise BrowserError(f"브라우저 전용 폴더 준비 실패. {exc}") from exc

    # root의 설정 경로와 자격 증명을 자식 프로세스에 넘기지 않는다.
    for key in list(env):
        if key.lower() not in {"display", "wayland_display", "lang", "language", "lc_all", "tz",
                               "http_proxy", "https_proxy", "no_proxy", "all_proxy"}:
            del env[key]
    env.update(HOME=str(user_home), USER=ACCOUNT, LOGNAME=ACCOUNT, PATH=os.defpath,
               XDG_CONFIG_HOME=str(user_home / ".config"), XDG_CACHE_HOME=str(user_home / ".cache"),
               XDG_RUNTIME_DIR=str(user_home))
    identity = dict(user=user.pw_uid, group=user.pw_gid, extra_groups=[], cwd=user_home, umask=0o077)
    return binary, profile, identity
