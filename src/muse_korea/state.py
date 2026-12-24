"""세션 저장본 암호화와 이전 형식 변환."""
from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .core import file_lock, home, sync_directory, write_json, write_private


_RESET = "\n백업 없이 새로 시작하려면 설정 폴더에서 state.json, state.key, state.key.pending 중 있는 파일을 삭제하세요."


class StateError(RuntimeError):
    """기존 저장본을 보존하고 작업을 중단해야 하는 오류."""


def state_path() -> Path:
    return home() / "state.json"


def _canonical(encoded: bytes) -> bytes:
    # Fernet의 기본 디코더는 일부 잘못된 문자를 무시한다.
    if base64.urlsafe_b64encode(base64.urlsafe_b64decode(encoded)) != encoded:
        raise ValueError
    return encoded


def _cipher(path: Path, *, create: bool) -> Fernet:
    if create and not path.exists():
        try:
            write_private(path, Fernet.generate_key(), exclusive=True)
        except FileExistsError:
            pass
    if path.is_symlink():
        raise ValueError
    path.chmod(0o600)
    return Fernet(_canonical(path.read_bytes()))


def _validate(data: dict) -> None:
    # remember_browser만 호출된 이전 저장본에는 browser만 있다.
    if not isinstance(data, dict) or not (set(data) & {"browser", "cookies"}):
        raise ValueError
    if set(data) - {"browser", "cookies", "saved_at"} or not isinstance(data.get("cookies", []), list):
        raise ValueError
    for key in ("browser", "saved_at"):
        if key in data and not isinstance(data[key], str):
            raise ValueError
    for cookie in data.get("cookies", []):
        if not isinstance(cookie, dict) or not all(isinstance(cookie.get(k), str)
                                                   for k in ("name", "value", "domain", "path")):
            raise ValueError
        expires = cookie.get("expires")
        if expires is not None and (type(expires) not in (float, int) or not math.isfinite(expires)):
            raise ValueError


def _save(data: dict, key: Path) -> None:
    cipher = _cipher(key, create=True)
    sync_directory(key.parent)  # 상태를 교체하기 전에 키의 디렉터리 항목도 저장한다.
    token = cipher.encrypt(json.dumps(data).encode()).decode("ascii")
    write_json(state_path(), {"version": 1, "token": token})
    sync_directory(key.parent)


def save_encrypted(data: dict) -> None:
    try:
        _validate(data)
        with file_lock(home() / "state.lock"):
            if (home() / "state.key.pending").exists():
                _load_locked()
            _save(data, home() / "state.key")
    except (InvalidToken, OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise StateError("세션 저장 실패. state.json과 state.key의 형식과 권한을 확인하세요." + _RESET) from exc


def load_state() -> dict:
    try:
        with file_lock(home() / "state.lock"):
            return _load_locked()
    except (InvalidToken, OSError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise StateError("세션을 읽거나 복호화할 수 없습니다. state.json과 state.key를 확인하세요. "
                         "이전 중인 state.key.pending 파일도 보존하세요." + _RESET) from exc


def _load_locked() -> dict:
    path = state_path()
    if path.is_symlink():
        raise ValueError
    try:
        path.chmod(0o600)
    except FileNotFoundError:
        return {}
    key = home() / "state.key"
    pending = home() / "state.key.pending"
    if key.is_symlink() or pending.is_symlink():
        raise ValueError
    data = json.loads(path.read_bytes())
    if isinstance(data, dict) and data.get("version") == 1 and set(data) == {"version", "token"}:
        if not isinstance(data["token"], str):
            raise ValueError
        cipher = _cipher(key if key.exists() else pending, create=False)
        plain = cipher.decrypt(_canonical(data["token"].encode("ascii")))
        data = json.loads(plain)
        _validate(data)
    else:
        _validate(data)
        if key.exists():  # 변환 후 평문으로 되돌린 파일은 거부한다.
            raise ValueError
        _save(data, pending)
    # 교체 전 중단되면 평문에서 재시도하고, 교체 후라면 위에서 임시 키로 인증한 뒤 마무리한다.
    if not key.exists():
        os.replace(pending, key)
        sync_directory(key.parent)
    return data
