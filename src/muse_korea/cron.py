"""세션 유지를 crontab에 등록·해제한다."""
from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .core import home

TAG = "# muse-korea-keepalive"


class UnsupportedCronCommand(ValueError):
    """A job cannot be represented safely as a single crontab command."""


def binary() -> str:
    path = shutil.which("muse-kr")
    executable = str(Path(path or sys.executable).absolute())
    return shlex.join([executable] if path else [executable, "-m", "muse_korea"])


def line(minutes: int, command: str | None = None) -> str:
    minutes = max(5, min(59, int(minutes)))
    root = home().absolute()
    job = f"MUSE_KR_HOME={shlex.quote(str(root))} {command or binary()} keepalive"
    job += f" >> {shlex.quote(str(root / 'keepalive.log'))} 2>&1 {TAG}"
    # Cron treats % specially before the shell sees it. Keep the job to one
    # line here and when merge() later splits the crontab into lines.
    if "%" in job or job.splitlines() != [job]:
        raise UnsupportedCronCommand("예약 실행 경로에는 % 또는 줄바꿈을 사용할 수 없습니다.")
    return f"*/{minutes} * * * * {job}"


def merge(existing: str, entry: str | None) -> str:
    """기존 crontab에서 우리 줄만 바꾼다. 다른 줄은 그대로 둔다."""
    kept = [ln for ln in existing.splitlines() if TAG not in ln]
    if entry:
        kept.append(entry)
    return "\n".join(kept).strip("\n") + "\n" if kept else ""


def _read() -> str:
    result = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else ""


def apply(entry: str | None) -> None:
    if not shutil.which("crontab"):
        raise RuntimeError("crontab이 없습니다. 대신 `nohup muse-kr keepalive --loop &` 를 쓰세요.")
    subprocess.run(["crontab", "-"], input=merge(_read(), entry), text=True, check=True)


def installed() -> str:
    if not shutil.which("crontab"):
        return ""
    return next((ln for ln in _read().splitlines() if TAG in ln), "")
