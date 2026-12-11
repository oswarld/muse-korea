"""에이전트 스킬(SKILL.md와 recipes 폴더)을 ~/.agents/skills/muse-korea 에 설치한다."""
from __future__ import annotations

import os
from pathlib import Path

from . import recipes

HERE = Path(__file__).resolve().parent


def bundled() -> Path | None:
    for path in (HERE / "SKILL.md", HERE.parents[1] / "skills" / "muse-korea" / "SKILL.md"):
        if path.is_file():
            return path
    return None


def target() -> Path:
    root = Path(os.environ.get("MUSE_KR_SKILLS") or Path.home() / ".agents" / "skills")
    return root / "muse-korea" / "SKILL.md"


def _copy(source: Path, dest: Path) -> bool:
    """내용이 다를 때만 쓴다. 썼으면 True."""
    data = source.read_bytes()
    if dest.exists() and dest.read_bytes() == data:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True


def install() -> tuple[str, Path]:
    source, dest = bundled(), target()
    if source is None:
        return "no-source", dest
    existed = dest.exists()
    changed = _copy(source, dest)
    folder = recipes.bundled_dir()
    for path in sorted(folder.glob("*.md")) if folder else []:
        changed = _copy(path, dest.parent / "recipes" / path.name) or changed
    if not changed:
        return "current", dest
    return ("updated" if existed else "installed"), dest
