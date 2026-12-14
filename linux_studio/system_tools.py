"""System configuration snapshots, systemd service management, and maintenance tools."""

from __future__ import annotations

import json
import os
import platform
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .privilege import SYSTEM_BACKUP_DIR, USER_BACKUP_DIR, get_default_backup_root, is_root, run_cmd

CONFIG_SNAPSHOT_PATHS = (
    "/etc/fstab",
    "/etc/hosts",
    "/etc/hostname",
    "/etc/default/grub",
    "/etc/netplan",
    "/etc/apt/sources.list",
    "/etc/apt/sources.list.d",
)

ALLOWED_CONFIG_PREFIXES = (
    "etc/fstab",
    "etc/hosts",
    "etc/hostname",
    "etc/default/grub",
    "etc/netplan/",
    "etc/apt/sources.list",
    "etc/apt/sources.list.d/",
)


@dataclass
class SystemService:
    unit: str
    load: str
    active: str
    sub: str
    description: str


@dataclass
class BackupEntry:
    path: Path
    kind: str  # "drivers", "kernel", "sysconfig"
    name: str
    size_mb: float
    modified: str


def list_systemd_services(limit: int = 150) -> list[SystemService]:
    """List systemd service units."""
    res = run_cmd(
        ["systemctl", "list-units", "--type=service", "--all", "--no-pager", "--no-legend", "--plain"],
        timeout=20,
    )
    if not res.ok:
        return []
    services: list[SystemService] = []
    for line in res.stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        unit, load, active, sub = parts[0], parts[1], parts[2], parts[3]
        desc = parts[4] if len(parts) > 4 else ""
        services.append(SystemService(unit=unit, load=load, active=active, sub=sub, description=desc))
        if len(services) >= limit:
            break
    return services


def control_service(unit: str, action: str) -> tuple[bool, str]:
    """Run start/stop/restart/enable/disable on a systemd service."""
    if action not in ("start", "stop", "restart", "enable", "disable"):
        return False, f"Unsupported service action: {action}"
    if not is_root():
        return False, "Root privileges are required to control system services."
    res = run_cmd(["systemctl", action, unit], timeout=30)
    if not res.ok:
        return False, res.stderr.strip() or f"systemctl {action} {unit} failed."
    return True, f"Service {unit}: {action} succeeded."


def get_maintenance_stats() -> dict[str, str]:
    """Return APT cache size, journal disk usage, and autoremovable package count."""
    apt_cache = Path("/var/cache/apt/archives")
    cache_bytes = 0
    if apt_cache.exists():
        for f in apt_cache.glob("*.deb"):
            try:
                cache_bytes += f.stat().st_size
            except OSError:
                pass
    cache_mb = round(cache_bytes / (1024 * 1024), 1)

    j_res = run_cmd(["journalctl", "--disk-usage"], timeout=10)
    journal_str = j_res.stdout.strip() if j_res.ok else "Unavailable"

    auto_res = run_cmd(["apt-get", "-s", "autoremove"], timeout=20)
    rem_count = 0
    if auto_res.ok:
        rem_count = sum(1 for line in auto_res.stdout.splitlines() if line.startswith("Remv "))

    return {
        "apt_cache_mb": f"{cache_mb} MB",
        "journal_usage": journal_str,
        "autoremovable_packages": str(rem_count),
    }


def run_cleanup(clean_apt: bool = True, autoremove: bool = False, vacuum_journal: bool = True) -> tuple[bool, str]:
    """Perform safe system disk cleanup."""
    if not is_root():
        return False, "Root privileges are required for system cleanup."
    msgs: list[str] = []
    if clean_apt:
        r = run_cmd(["apt-get", "clean"], timeout=60)
        msgs.append("APT cache cleaned." if r.ok else f"apt-get clean failed: {r.stderr.strip()}")
    if autoremove:
        r = run_cmd(["apt-get", "autoremove", "-y"], timeout=300)
        msgs.append("Unused packages removed." if r.ok else f"autoremove failed: {r.stderr.strip()}")
    if vacuum_journal:
        r = run_cmd(["journalctl", "--vacuum-time=7d"], timeout=60)
        msgs.append("Journal logs vacuumed (>7d)." if r.ok else f"journalctl vacuum failed: {r.stderr.strip()}")
    return True, " ".join(msgs)


def backup_system_config(dest_dir: Path | None = None) -> Path:
    """Create a snapshot of critical system configs and installed package selections."""
    backup_root = (dest_dir or get_default_backup_root()) / "sysconfig"
    backup_root.mkdir(parents=True, exist_ok=True)

    hostname = platform.node() or "ubuntu"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    archive_path = backup_root / f"sysconfig-{hostname}-{stamp}.tar.gz"

    existing = [Path(p) for p in CONFIG_SNAPSHOT_PATHS if Path(p).exists()]
    dpkg_sel = run_cmd(["dpkg", "--get-selections"], timeout=20).stdout
    apt_manual = run_cmd(["apt-mark", "showmanual"], timeout=20).stdout

    manifest = {
        "type": "sysconfig",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hostname": hostname,
        "kernel_release": platform.release(),
        "included_paths": [str(p) for p in existing],
    }

    with tempfile.TemporaryDirectory(prefix="linux-studio-cfg-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "manifest.json").write_text(json.dumps(manifest, indent=2))
        (tmp_path / "dpkg-selections.txt").write_text(dpkg_sel)
        (tmp_path / "apt-manual.txt").write_text(apt_manual)

        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(tmp_path / "manifest.json", arcname="manifest.json")
            tar.add(tmp_path / "dpkg-selections.txt", arcname="dpkg-selections.txt")
            tar.add(tmp_path / "apt-manual.txt", arcname="apt-manual.txt")
            for p in existing:
                try:
                    tar.add(p, arcname=str(p).lstrip("/"))
                except PermissionError:
                    pass

    return archive_path


def restore_system_config(archive_path: Path) -> tuple[bool, str]:
    """Restore system configuration files from a sysconfig snapshot."""
    if not is_root():
        return False, "Root privileges are required to restore system configuration."
    with tarfile.open(archive_path, "r:gz") as tar:
        members = []
        for m in tar.getmembers():
            name = m.name.lstrip("./")
            if name.startswith("/") or ".." in Path(name).parts:
                continue
            if any(name == p or name.startswith(p) for p in ALLOWED_CONFIG_PREFIXES):
                members.append(m)
        tar.extractall(path="/", members=members)
    return True, f"Restored {len(members)} system configuration items from {archive_path.name}."


def list_all_backups(extra_roots: list[Path] | None = None) -> list[BackupEntry]:
    """List all Linux Studio backup archives across system, user, and custom backup directories."""
    roots = [Path(SYSTEM_BACKUP_DIR), Path(USER_BACKUP_DIR).expanduser()]
    if extra_roots:
        for er in extra_roots:
            if er not in roots:
                roots.append(er)
    seen: set[Path] = set()
    entries: list[BackupEntry] = []

    for root in roots:
        if not root.exists():
            continue
        for kind_dir, kind_label in (("drivers", "drivers"), ("kernels", "kernel"), ("sysconfig", "sysconfig")):
            sub = root / kind_dir
            if not sub.exists():
                continue
            for f in sub.glob("*.tar.gz"):
                resolved = f.resolve()
                if resolved in seen:
                    continue
                seen.add(resolved)
                st = f.stat()
                entries.append(
                    BackupEntry(
                        path=f,
                        kind=kind_label,
                        name=f.name,
                        size_mb=round(st.st_size / (1024 * 1024), 2),
                        modified=datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    )
                )
    return sorted(entries, key=lambda e: e.modified, reverse=True)
