"""Command execution and PolicyKit privilege elevation helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import SYSTEM_BACKUP_DIR, USER_BACKUP_DIR


@dataclass
class CmdResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def is_root() -> bool:
    return os.geteuid() == 0


def get_default_backup_root() -> Path:
    """Return the preferred backup root directory."""
    sys_path = Path(SYSTEM_BACKUP_DIR)
    if is_root() or (sys_path.exists() and os.access(sys_path, os.W_OK)):
        sys_path.mkdir(parents=True, exist_ok=True)
        return sys_path
    user_path = Path(USER_BACKUP_DIR).expanduser()
    user_path.mkdir(parents=True, exist_ok=True)
    return user_path


def run_cmd(
    args: list[str],
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> CmdResult:
    """Run a command without a shell and capture output."""
    merged_env = os.environ.copy()
    merged_env.setdefault("LC_ALL", "C.UTF-8")
    if env:
        merged_env.update(env)
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=merged_env,
        )
        return CmdResult(proc.returncode, proc.stdout, proc.stderr)
    except FileNotFoundError:
        return CmdResult(127, "", f"Command not found: {args[0]}")
    except subprocess.TimeoutExpired:
        return CmdResult(124, "", f"Command timed out after {timeout}s: {' '.join(args)}")


def run_privileged(helper_args: list[str], timeout: int = 600) -> CmdResult:
    """Run a linux-studio-helper subcommand with root privileges via pkexec if needed."""
    helper_bin = shutil.which("linux-studio-helper")
    if helper_bin:
        base_cmd = [helper_bin, *helper_args]
    else:
        # Running from source checkout
        base_cmd = [sys.executable, "-m", "linux_studio.cli", "--helper", *helper_args]

    if is_root():
        return run_cmd(base_cmd, timeout=timeout)

    pkexec = shutil.which("pkexec")
    if not pkexec:
        return CmdResult(126, "", "pkexec is not available and current user is not root.")
    return run_cmd([pkexec, *base_cmd], timeout=timeout)
