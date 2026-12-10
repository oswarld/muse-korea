"""Regression tests for scheduled keepalive, without contacting crontab."""
import os
import shlex
import subprocess
import sys

import pytest

from muse_korea import cli, cron


def cron_words():
    schedule = cron.line(20)
    return shlex.split(schedule.split(" ", 5)[5], comments=True)


def test_cron_keepalive_uses_configured_home_and_quotes_paths(tmp_path, monkeypatch):
    root = tmp_path / "config with spaces"
    executable = tmp_path / "tool with spaces" / "muse-kr"
    monkeypatch.setenv("MUSE_KR_HOME", str(root))
    monkeypatch.setattr(cron.shutil, "which", lambda _: str(executable))

    assert cron_words() == [
        f"MUSE_KR_HOME={root}", str(executable), "keepalive",
        ">>", str(root / "keepalive.log"), "2>&1",
    ]


def test_cron_python_fallback_quotes_interpreter_path(tmp_path, monkeypatch):
    root = tmp_path / "config"
    interpreter = tmp_path / "Python with spaces" / "python"
    monkeypatch.setenv("MUSE_KR_HOME", str(root))
    monkeypatch.setattr(cron.shutil, "which", lambda _: None)
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert cron_words() == [
        f"MUSE_KR_HOME={root}", str(interpreter), "-m", "muse_korea", "keepalive",
        ">>", str(root / "keepalive.log"), "2>&1",
    ]


def test_generated_job_runs_with_clean_environment_and_redirects_output(tmp_path, monkeypatch):
    root = tmp_path / "config with spaces and 'quotes'"
    executable = tmp_path / "dummy muse-kr"
    executable.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n%s\\n' \"$MUSE_KR_HOME\" \"$1\"\n"
        "printf 'dummy stderr\\n' >&2\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    # An interactive shell may use a relative config directory. A scheduler
    # may start elsewhere and inherit neither this environment nor its cwd.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUSE_KR_HOME", root.name)
    monkeypatch.setattr(cron.shutil, "which", lambda _: executable.name)
    command = cron.line(20).split(" ", 5)[5]

    result = subprocess.run(
        ["/bin/sh", "-c", command], cwd="/", env={"PATH": os.defpath},
        check=True, capture_output=True, text=True,
    )
    assert result.stdout == result.stderr == ""
    assert (root / "keepalive.log").read_text(encoding="utf-8").splitlines() == [
        str(root), "keepalive", "dummy stderr",
    ]


@pytest.mark.parametrize("fragment", ["%", "\n", "\r", "\u2028"])
@pytest.mark.parametrize("location", ["config", "binary", "python"])
def test_install_rejects_paths_cron_cannot_parse(tmp_path, monkeypatch, capsys, fragment, location):
    special = f"before{fragment}after"
    root = tmp_path / (special if location == "config" else "config")
    path = tmp_path / (special if location != "config" else "muse-kr")
    monkeypatch.setenv("MUSE_KR_HOME", str(root))
    monkeypatch.setattr(cron.shutil, "which", lambda _: None if location == "python" else str(path))
    if location == "python":
        monkeypatch.setattr(sys, "executable", str(path))
    written = []
    monkeypatch.setattr(cron, "apply", written.append)

    assert cli.main(["keepalive", "--install"]) == 1
    assert written == []
    assert "%" in capsys.readouterr().err
