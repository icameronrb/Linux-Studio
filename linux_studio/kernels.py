"""Kernel management, backup, restore, and GRUB inspection for Ubuntu."""

from __future__ import annotations

import json
import platform
import shutil
import tarfile
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .privilege import get_default_backup_root, is_root, run_cmd

ALLOWED_KERNEL_PREFIXES = (
    "boot/",
    "lib/modules/",
    "usr/lib/modules/",
)

ALLOWED_GRUB_PREFIXES = (
    "etc/default/grub",
    "etc/grub.d/",
)


@dataclass
class InstalledKernel:
    version: str
    is_running: bool
    is_held: bool
    has_vmlinuz: bool
    has_initrd: bool
    packages: list[str] = field(default_factory=list)
    modules_size_mb: float = 0.0


def _get_held_packages() -> set[str]:
    res = run_cmd(["apt-mark", "showhold"], timeout=15)
    if not res.ok:
        return set()
    return {line.strip() for line in res.stdout.splitlines() if line.strip()}


def _get_kernel_packages_map() -> dict[str, list[str]]:
    """Map kernel version strings to installed linux-image/modules/headers packages."""
    res = run_cmd(
        ["dpkg-query", "-W", "-f=${Package}\t${db:Status-Abbrev}\n", "linux-image-*", "linux-modules-*", "linux-headers-*"],
        timeout=20,
    )
    mapping: dict[str, list[str]] = {}
    if not res.stdout:
        return mapping
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].strip().startswith("ii"):
            continue
        pkg = parts[0].strip()
        for prefix in ("linux-image-unsigned-", "linux-image-", "linux-modules-extra-", "linux-modules-", "linux-headers-"):
            if pkg.startswith(prefix):
                ver = pkg[len(prefix) :]
                # Skip meta-packages like linux-image-generic
                if any(ch.isdigit() for ch in ver):
                    mapping.setdefault(ver, []).append(pkg)
                break
    return mapping


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0
    try:
        for root, _, files in os.walk(path):
            for f in files:
                fp = Path(root) / f
                if not fp.is_symlink():
                    try:
                        total += fp.stat().st_size
                    except OSError:
                        pass
    except OSError:
        pass
    return round(total / (1024 * 1024), 1)


import os


def list_installed_kernels() -> list[InstalledKernel]:
    """Discover all installed kernels on the system."""
    running = platform.release()
    held_pkgs = _get_held_packages()
    pkg_map = _get_kernel_packages_map()

    versions: set[str] = set(pkg_map.keys())
    boot_dir = Path("/boot")
    if boot_dir.exists():
        for f in boot_dir.glob("vmlinuz-*"):
            versions.add(f.name[len("vmlinuz-") :])

    kernels: list[InstalledKernel] = []
    for ver in sorted(versions, reverse=True):
        pkgs = sorted(pkg_map.get(ver, []))
        is_held = any(p in held_pkgs for p in pkgs)
        has_vmlinuz = (boot_dir / f"vmlinuz-{ver}").exists()
        has_initrd = (boot_dir / f"initrd.img-{ver}").exists()
        mod_path = Path(f"/lib/modules/{ver}")
        if not mod_path.exists():
            mod_path = Path(f"/usr/lib/modules/{ver}")
        size_mb = _dir_size_mb(mod_path)
        kernels.append(
            InstalledKernel(
                version=ver,
                is_running=(ver == running),
                is_held=is_held,
                has_vmlinuz=has_vmlinuz,
                has_initrd=has_initrd,
                packages=pkgs,
                modules_size_mb=size_mb,
            )
        )
    return kernels


def hold_kernel(version: str, hold: bool = True) -> tuple[bool, str]:
    """Pin (hold) or unpin a kernel's packages via apt-mark."""
    if not is_root():
        return False, "Root privileges are required to hold/unhold kernel packages."
    pkg_map = _get_kernel_packages_map()
    pkgs = pkg_map.get(version, [])
    if not pkgs:
        return False, f"No installed dpkg packages found for kernel {version}."
    action = "hold" if hold else "unhold"
    res = run_cmd(["apt-mark", action, *pkgs], timeout=30)
    if not res.ok:
        return False, res.stderr.strip() or f"apt-mark {action} failed."
    verb = "Pinned (held)" if hold else "Unpinned"
    return True, f"{verb} kernel {version} ({', '.join(pkgs)})."


def remove_kernel(version: str) -> tuple[bool, str]:
    """Safely remove an unused kernel (refuses to remove the running kernel)."""
    if not is_root():
        return False, "Root privileges are required to remove a kernel."
    if version == platform.release():
        return False, f"Refusing to remove currently running kernel {version}."
    pkg_map = _get_kernel_packages_map()
    pkgs = pkg_map.get(version, [])
    if not pkgs:
        return False, f"No installed dpkg packages found for kernel {version}."
    res = run_cmd(["apt-get", "purge", "-y", *pkgs], timeout=300)
    if not res.ok:
        return False, res.stderr.strip() or f"Failed to remove kernel {version}."
    if shutil.which("update-grub"):
        run_cmd(["update-grub"], timeout=60)
    return True, f"Removed kernel {version} and updated GRUB."


def backup_kernel(
    version: str | None = None,
    dest_dir: Path | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Create a compressed backup archive of a kernel, its modules, and GRUB config."""
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    ver = version or platform.release()
    backup_root = (dest_dir or get_default_backup_root()) / "kernels"
    backup_root.mkdir(parents=True, exist_ok=True)

    hostname = platform.node() or "ubuntu"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    archive_path = backup_root / f"kernel-{ver}-{hostname}-{stamp}.tar.gz"

    boot_files = [
        Path(f"/boot/vmlinuz-{ver}"),
        Path(f"/boot/initrd.img-{ver}"),
        Path(f"/boot/config-{ver}"),
        Path(f"/boot/System.map-{ver}"),
    ]
    paths = [p for p in boot_files if p.exists()]

    mod_dir = Path(f"/lib/modules/{ver}")
    if mod_dir.exists():
        paths.append(mod_dir)
    elif Path(f"/usr/lib/modules/{ver}").exists():
        paths.append(Path(f"/usr/lib/modules/{ver}"))

    for grub_p in (Path("/etc/default/grub"), Path("/etc/grub.d")):
        if grub_p.exists():
            paths.append(grub_p)

    pkg_map = _get_kernel_packages_map()
    manifest = {
        "type": "kernel",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hostname": hostname,
        "kernel_version": ver,
        "architecture": platform.machine(),
        "packages": pkg_map.get(ver, []),
        "included_paths": [str(p) for p in paths],
    }

    log(f"Backing up kernel {ver} ({len(paths)} paths)...")
    with tempfile.TemporaryDirectory(prefix="linux-studio-kern-") as tmp:
        manifest_file = Path(tmp) / "manifest.json"
        manifest_file.write_text(json.dumps(manifest, indent=2))

        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(manifest_file, arcname="manifest.json")
            for p in paths:
                arcname = str(p).lstrip("/")
                try:
                    tar.add(p, arcname=arcname)
                except PermissionError:
                    log(f"Skipped unreadable path: {p}")

    log(f"Kernel backup complete: {archive_path}")
    return archive_path


def inspect_kernel_backup(archive_path: Path) -> dict:
    """Read manifest.json from a kernel backup archive."""
    with tarfile.open(archive_path, "r:gz") as tar:
        member = tar.getmember("manifest.json")
        f = tar.extractfile(member)
        if f is None:
            raise ValueError("manifest.json missing in kernel archive.")
        return json.loads(f.read().decode("utf-8"))


def _is_safe_kernel_member(member: tarfile.TarInfo, include_grub: bool) -> bool:
    name = member.name.lstrip("./")
    if name.startswith("/") or ".." in Path(name).parts:
        return False
    if member.issym() or member.islnk():
        link = member.linkname
        if link.startswith("/") or ".." in Path(link).parts:
            return False
    allowed = ALLOWED_KERNEL_PREFIXES + (ALLOWED_GRUB_PREFIXES if include_grub else ())
    return any(name == prefix or name.startswith(prefix) for prefix in allowed)


def restore_kernel(
    archive_path: Path,
    restore_grub_cfg: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Restore a kernel image, modules, initramfs, and update GRUB."""
    if not is_root():
        return False, "Root privileges are required to restore a kernel."

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    try:
        manifest = inspect_kernel_backup(archive_path)
    except Exception as exc:
        return False, f"Invalid kernel backup archive: {exc}"

    if manifest.get("type") != "kernel":
        return False, "Selected archive is not a kernel backup."

    ver = manifest.get("kernel_version", "")
    if not ver:
        return False, "Kernel version missing from manifest."

    log(f"Extracting kernel {ver} files...")
    with tarfile.open(archive_path, "r:gz") as tar:
        members = [m for m in tar.getmembers() if _is_safe_kernel_member(m, restore_grub_cfg)]
        tar.extractall(path="/", members=members)

    log(f"Running depmod -a {ver}...")
    run_cmd(["depmod", "-a", ver], timeout=60)

    if shutil.which("update-initramfs"):
        initrd_flag = "-u" if Path(f"/boot/initrd.img-{ver}").exists() else "-c"
        log(f"Running update-initramfs {initrd_flag} -k {ver}...")
        run_cmd(["update-initramfs", initrd_flag, "-k", ver], timeout=180)

    if shutil.which("update-grub"):
        log("Updating GRUB bootloader configuration...")
        run_cmd(["update-grub"], timeout=60)

    return True, f"Restored kernel {ver} ({len(members)} items) and updated GRUB."


def get_grub_settings() -> dict[str, str]:
    """Read key-value settings from /etc/default/grub."""
    grub_file = Path("/etc/default/grub")
    settings: dict[str, str] = {}
    if not grub_file.exists():
        return settings
    for line in grub_file.read_text(errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        settings[k.strip()] = v.strip().strip('"').strip("'")
    return settings
