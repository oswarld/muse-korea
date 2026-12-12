"""로그인 이미지 수명 관리. 강제 종료 뒤에도 다음 작업이 삭제할 수 있게 한다."""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

from .core import file_lock, subdir, write_json, write_private


def _lock(name: str):
    return file_lock(subdir("run") / f"{name}.images.lock", blocking=False)


def blocked_path(name: str) -> Path:
    return subdir("qr").absolute() / f"{name}-screen.png"


def _cleanup(name: str, *, keep: tuple[str, int, int] | None = None) -> None:
    manifest = subdir("run") / f"{name}.images.json"
    if manifest.exists():
        # --out에는 사용자 파일도 있으므로 게시한 파일과 같은 경우에만 삭제한다.
        entries = json.loads(manifest.read_text(encoding="utf-8"))
        error = None
        for filename, dev, ino in entries:
            if (filename, dev, ino) == keep:
                continue
            path = Path(filename)
            if not re.fullmatch(rf"(?:{re.escape(name)}-(?:qr|screen)\.png|"
                                rf"\.{re.escape(name)}-(?:qr|screen)\.png\.[a-z0-9_]+)", path.name):
                raise ValueError("로그인 이미지 경로를 확인하세요.")
            try:
                current = os.lstat(path)
                if (current.st_dev, current.st_ino) == (dev, ino):
                    path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                error = exc
        if error:
            raise error
        if keep is None:
            manifest.unlink()
        else:
            # 다음 login/status의 sweep이 같은 파일인지 확인한 뒤 삭제한다.
            write_json(manifest, [keep])
    else:
        # 이전 버전의 기록 없는 파일은 전용 폴더 안에서만 처리한다.
        for kind in ("qr", "screen"):
            (subdir("qr") / f"{name}-{kind}.png").unlink(missing_ok=True)


def sweep() -> None:
    names = {path.name.removesuffix(".images.json") for path in subdir("run").glob("*.images.json")}
    for path in subdir("qr").iterdir():
        match = re.fullmatch(r"(.+)-(?:qr|screen)\.png", path.name)
        if match and path.is_file():
            names.add(match[1])
    for name in names:
        try:
            with _lock(name):
                _cleanup(name)
        except BlockingIOError:
            continue  # 진행 중인 로그인 화면은 건드리지 않는다.


@contextmanager
def login_images(name: str):
    if Path(name).name != name:
        raise ValueError("잘못된 서비스 이름입니다.")
    manifest = subdir("run") / f"{name}.images.json"
    published = {}
    retained = None

    def capture(path: Path, png: bytes, *, blocked: bool = False) -> None:
        nonlocal retained
        if blocked and path != blocked_path(name):
            raise ValueError("차단 화면은 비공개 설정 폴더에만 보관할 수 있습니다.")

        def register(tmp: Path, saved: os.stat_result) -> None:
            # 쓰기 전 임시 파일과 교체 후의 경로를 모두 등록한다. rename은 inode를 유지한다.
            identity = saved.st_dev, saved.st_ino
            target = (str(path), *identity)
            write_json(manifest, [*published.values(), (str(tmp), *identity), target])
            published[path] = target

        write_private(path, png, on_create=register)
        if blocked:
            retained = published[path]

    with _lock(name):
        _cleanup(name)
        try:
            yield capture
        finally:
            if manifest.exists():
                _cleanup(name, keep=retained)
