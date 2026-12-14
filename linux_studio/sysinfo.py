"""System information, hardware discovery, and kernel/journal diagnostics."""

from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .privilege import run_cmd


@dataclass
class SystemOverview:
    hostname: str
    os_name: str
    kernel_release: str
    architecture: str
    cpu_model: str
    cpu_cores: int
    mem_total_gb: float
    mem_used_gb: float
    disk_total_gb: float
    disk_used_gb: float
    uptime: str
    pci_devices: list[str] = field(default_factory=list)
    usb_devices: list[str] = field(default_factory=list)


def _read_os_pretty_name() -> str:
    os_release = Path("/etc/os-release")
    if os_release.exists():
        for line in os_release.read_text(errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def _read_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(errors="replace").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "Unknown CPU"


def _read_memory_gb() -> tuple[float, float]:
    meminfo = Path("/proc/meminfo")
    total_kb = 0
    avail_kb = 0
    if meminfo.exists():
        for line in meminfo.read_text(errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
    total_gb = total_kb / (1024 * 1024)
    used_gb = max(0, total_kb - avail_kb) / (1024 * 1024)
    return round(total_gb, 2), round(used_gb, 2)


def _read_uptime() -> str:
    uptime_path = Path("/proc/uptime")
    if not uptime_path.exists():
        return "Unknown"
    seconds = int(float(uptime_path.read_text().split()[0]))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    return " ".join(parts)


def get_system_overview() -> SystemOverview:
    """Collect a snapshot of the local Ubuntu system and hardware."""
    mem_total, mem_used = _read_memory_gb()
    usage = shutil.disk_usage("/")
    disk_total = round(usage.total / (1024**3), 1)
    disk_used = round(usage.used / (1024**3), 1)

    pci_res = run_cmd(["lspci"], timeout=10)
    pci_lines = [line.strip() for line in pci_res.stdout.splitlines() if line.strip()] if pci_res.ok else []

    usb_res = run_cmd(["lsusb"], timeout=10)
    usb_lines = [line.strip() for line in usb_res.stdout.splitlines() if line.strip()] if usb_res.ok else []

    return SystemOverview(
        hostname=platform.node(),
        os_name=_read_os_pretty_name(),
        kernel_release=platform.release(),
        architecture=platform.machine(),
        cpu_model=_read_cpu_model(),
        cpu_cores=os.cpu_count() or 1,
        mem_total_gb=mem_total,
        mem_used_gb=mem_used,
        disk_total_gb=disk_total,
        disk_used_gb=disk_used,
        uptime=_read_uptime(),
        pci_devices=pci_lines,
        usb_devices=usb_lines,
    )


def get_dmesg_logs(level: str = "err,warn", lines: int = 200) -> str:
    """Return recent kernel ring buffer messages."""
    res = run_cmd(["dmesg", "--color=never", "-T", f"--level={level}"], timeout=15)
    if not res.ok:
        # Fallback if unprivileged dmesg is restricted by kernel.dmesg_restrict
        j_res = run_cmd(["journalctl", "-k", "-b", "-n", str(lines), "--no-pager"], timeout=15)
        if j_res.ok and j_res.stdout.strip():
            return j_res.stdout
        return res.stderr.strip() or "Unable to read kernel logs (may require root privileges)."
    out_lines = res.stdout.splitlines()
    return "\n".join(out_lines[-lines:]) if out_lines else "No matching kernel messages."


def get_journal_errors(lines: int = 200) -> str:
    """Return recent system journal errors for the current boot."""
    res = run_cmd(["journalctl", "-b", "-p", "err", "-n", str(lines), "--no-pager"], timeout=15)
    if not res.ok:
        return res.stderr.strip() or "Unable to read system journal."
    return res.stdout.strip() or "No errors logged in current boot."
