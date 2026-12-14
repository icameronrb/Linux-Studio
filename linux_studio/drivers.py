"""Driver discovery, backup, and restore engine for Ubuntu."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import tarfile
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .privilege import get_default_backup_root, is_root, run_cmd

DRIVER_PKG_KEYWORDS = (
    "nvidia",
    "dkms",
    "firmware",
    "xserver-xorg-video",
    "xserver-xorg-input",
    "broadcom",
    "bcmwl",
    "r8168",
    "rtl8",
    "iwlwifi",
    "amdgpu",
    "mesa-vulkan",
    "libgl1-mesa",
    "intel-microcode",
    "amd64-microcode",
    "linux-modules-extra",
)

ALLOWED_RESTORE_PREFIXES = (
    "etc/modprobe.d/",
    "etc/modules-load.d/",
    "etc/modules",
    "etc/udev/rules.d/",
    "etc/udev/hwdb.d/",
    "etc/X11/",
    "etc/default/grub",
    "lib/modules/",
    "usr/lib/modules/",
    "lib/firmware/",
    "usr/lib/firmware/",
    "usr/local/lib/firmware/",
    "var/lib/dkms/",
    "usr/src/",
)


@dataclass
class DriverModule:
    name: str
    size: int
    used_by: str
    filename: str = ""
    version: str = ""
    description: str = ""
    license: str = ""
    intree: bool = True


@dataclass
class DriverPackage:
    name: str
    version: str
    status: str
    description: str = ""


@dataclass
class HardwareDeviceStatus:
    bus: str  # "PCI" or "USB"
    slot: str
    device_class: str
    name: str
    vendor_device_id: str
    driver_in_use: str
    available_modules: list[str]
    status: str  # "OK", "Module Available (Unloaded)", "Missing Driver", "Bridge/System"


@dataclass
class RecommendedDriver:
    device_name: str
    package_name: str
    recommended: bool
    installed: bool


def list_loaded_modules(enrich_modinfo: bool = True) -> list[DriverModule]:
    """List currently loaded kernel modules via lsmod and optional modinfo."""
    res = run_cmd(["lsmod"], timeout=15)
    if not res.ok:
        return []

    modules: list[DriverModule] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 3:
            continue
        name = parts[0]
        size = int(parts[1]) if parts[1].isdigit() else 0
        used_by = parts[3] if len(parts) > 3 else ""
        modules.append(DriverModule(name=name, size=size, used_by=used_by))

    if enrich_modinfo and modules:
        # Batch modinfo call for speed
        names = [m.name for m in modules]
        mi_res = run_cmd(["modinfo", *names], timeout=20)
        if mi_res.stdout:
            info_map = _parse_batch_modinfo(mi_res.stdout)
            for mod in modules:
                info = info_map.get(mod.name)
                if info:
                    mod.filename = info.get("filename", "")
                    mod.version = info.get("version", "")
                    mod.description = info.get("description", "")
                    mod.license = info.get("license", "")
                    mod.intree = info.get("intree", "Y").upper() == "Y" and "/updates/" not in mod.filename and "/extra/" not in mod.filename
    return modules


def _parse_batch_modinfo(output: str) -> dict[str, dict[str, str]]:
    """Parse concatenated modinfo output keyed by module name."""
    result: dict[str, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key = key.strip()
        val = val.strip()
        if key == "filename" and current:
            mod_name = current.get("name", "")
            if mod_name:
                result[mod_name] = current
            current = {}
        current[key] = val
    if current and current.get("name"):
        result[current["name"]] = current
    return result


def list_driver_packages() -> list[DriverPackage]:
    """List installed Ubuntu driver, firmware, and DKMS packages."""
    res = run_cmd(
        ["dpkg-query", "-W", "-f=${Package}\t${Version}\t${db:Status-Abbrev}\t${binary:Summary}\n"],
        timeout=20,
    )
    if not res.ok:
        return []

    packages: list[DriverPackage] = []
    for line in res.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        pkg_name, version, status = parts[0], parts[1], parts[2].strip()
        summary = parts[3] if len(parts) > 3 else ""
        if not status.startswith("ii"):
            continue
        lower = pkg_name.lower()
        if any(kw in lower for kw in DRIVER_PKG_KEYWORDS):
            packages.append(DriverPackage(name=pkg_name, version=version, status=status, description=summary))
    return sorted(packages, key=lambda p: p.name)


def list_dkms_status() -> list[str]:
    """Return lines from `dkms status` if dkms is installed."""
    if not shutil.which("dkms"):
        return []
    res = run_cmd(["dkms", "status"], timeout=15)
    if not res.ok:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def list_ubuntu_drivers_devices() -> list[str]:
    """Return output lines from `ubuntu-drivers devices` if available."""
    if not shutil.which("ubuntu-drivers"):
        return []
    res = run_cmd(["ubuntu-drivers", "devices"], timeout=30)
    if not res.ok:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


_BRIDGE_CLASSES = (
    "host bridge",
    "pci bridge",
    "isa bridge",
    "ram memory",
    "system peripheral",
    "iommu",
    "pic",
    "dma controller",
    "timer",
    "rtc",
    "smbus",
)


def _parse_lspci_nnk(output: str) -> list[HardwareDeviceStatus]:
    """Parse `lspci -nnk` output into HardwareDeviceStatus entries."""
    devices: list[HardwareDeviceStatus] = []
    current: dict[str, object] | None = None

    def flush() -> None:
        if not current:
            return
        dev_class = str(current["device_class"])
        drv = str(current["driver_in_use"])
        avail = list(current["available_modules"])  # type: ignore[arg-type]
        is_bridge = any(b in dev_class.lower() for b in _BRIDGE_CLASSES)
        if drv:
            status = "OK"
        elif avail:
            status = "Module Available (Unloaded)"
        elif is_bridge:
            status = "Bridge/System"
        else:
            status = "Missing Driver"
        devices.append(
            HardwareDeviceStatus(
                bus="PCI",
                slot=str(current["slot"]),
                device_class=dev_class,
                name=str(current["name"]),
                vendor_device_id=str(current["vendor_device_id"]),
                driver_in_use=drv,
                available_modules=avail,
                status=status,
            )
        )

    header_re = re.compile(r"^([0-9a-fA-F]{2,4}:[0-9a-fA-F]{2}\.[0-9a-fA-F])\s+([^:]+):\s+(.*)$")
    id_re = re.compile(r"\[([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\]")

    for line in output.splitlines():
        if not line.strip():
            continue
        if not line.startswith(("\t", " ")):
            flush()
            m = header_re.match(line)
            if m:
                slot, dev_class, rest = m.group(1), m.group(2).strip(), m.group(3).strip()
                id_m = id_re.search(rest)
                vid = id_m.group(1) if id_m else ""
                # Strip trailing [xxxx:xxxx] (rev xx)
                clean_name = re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\].*$", "", rest).strip()
                current = {
                    "slot": slot,
                    "device_class": dev_class,
                    "name": clean_name or rest,
                    "vendor_device_id": vid,
                    "driver_in_use": "",
                    "available_modules": [],
                }
            else:
                current = None
        elif current is not None:
            stripped = line.strip()
            if stripped.startswith("Kernel driver in use:"):
                current["driver_in_use"] = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Kernel modules:"):
                mods = [x.strip() for x in stripped.split(":", 1)[1].split(",") if x.strip()]
                current["available_modules"] = mods

    flush()
    return devices


def detect_hardware_driver_status() -> list[HardwareDeviceStatus]:
    """Detect PCI and USB hardware devices and whether drivers are bound or missing."""
    devices: list[HardwareDeviceStatus] = []
    pci_res = run_cmd(["lspci", "-nnk"], timeout=15)
    if pci_res.ok and pci_res.stdout:
        devices.extend(_parse_lspci_nnk(pci_res.stdout))

    # Inspect USB devices via sysfs for unbound interfaces (excluding root hubs)
    usb_sys = Path("/sys/bus/usb/devices")
    if usb_sys.exists():
        for dev_dir in sorted(usb_sys.iterdir()):
            name = dev_dir.name
            if ":" in name or name.startswith("usb"):
                continue
            vid_file = dev_dir / "idVendor"
            pid_file = dev_dir / "idProduct"
            if not (vid_file.exists() and pid_file.exists()):
                continue
            vid = vid_file.read_text(errors="replace").strip()
            pid = pid_file.read_text(errors="replace").strip()
            prod_file = dev_dir / "product"
            mfg_file = dev_dir / "manufacturer"
            prod = prod_file.read_text(errors="replace").strip() if prod_file.exists() else ""
            mfg = mfg_file.read_text(errors="replace").strip() if mfg_file.exists() else ""
            label = f"{mfg} {prod}".strip() or f"USB Device {vid}:{pid}"

            # Check interface drivers under <dev_dir>/<name>:1.*
            bound_drivers: list[str] = []
            has_interfaces = False
            for intf in dev_dir.glob(f"{name}:*"):
                if intf.is_dir():
                    has_interfaces = True
                    drv_link = intf / "driver"
                    if drv_link.exists():
                        bound_drivers.append(drv_link.resolve().name)

            if not has_interfaces:
                continue
            drv_str = ", ".join(sorted(set(bound_drivers)))
            status = "OK" if bound_drivers else "Missing Driver"
            devices.append(
                HardwareDeviceStatus(
                    bus="USB",
                    slot=name,
                    device_class="USB Device",
                    name=label,
                    vendor_device_id=f"{vid}:{pid}",
                    driver_in_use=drv_str,
                    available_modules=[],
                    status=status,
                )
            )

    # Sort missing/unloaded first so problems stand out like Device Manager
    priority = {"Missing Driver": 0, "Module Available (Unloaded)": 1, "OK": 2, "Bridge/System": 3}
    return sorted(devices, key=lambda d: (priority.get(d.status, 9), d.bus, d.slot))


def get_recommended_drivers() -> list[RecommendedDriver]:
    """Parse `ubuntu-drivers devices` to find available/recommended proprietary drivers."""
    lines = list_ubuntu_drivers_devices()
    if not lines:
        return []

    installed_pkgs = {p.name for p in list_driver_packages()}
    recs: list[RecommendedDriver] = []
    current_dev = "Hardware Device"
    for line in lines:
        if line.startswith("model") and ":" in line:
            current_dev = line.split(":", 1)[1].strip()
        elif line.startswith("driver") and ":" in line:
            rest = line.split(":", 1)[1].strip()
            pkg = rest.split()[0]
            is_rec = "recommended" in rest.lower()
            is_inst = pkg in installed_pkgs
            recs.append(
                RecommendedDriver(
                    device_name=current_dev,
                    package_name=pkg,
                    recommended=is_rec,
                    installed=is_inst,
                )
            )
    return recs


def load_kernel_module(module_name: str) -> tuple[bool, str]:
    """Load an available kernel module via modprobe."""
    if not is_root():
        return False, "Root privileges are required to load a kernel module."
    res = run_cmd(["modprobe", module_name], timeout=30)
    if not res.ok:
        return False, res.stderr.strip() or f"modprobe {module_name} failed."
    return True, f"Loaded kernel module {module_name}."


def install_driver_package(package_name: str) -> tuple[bool, str]:
    """Install a driver package via apt-get."""
    if not is_root():
        return False, "Root privileges are required to install driver packages."
    run_cmd(["apt-get", "update"], timeout=120)
    res = run_cmd(["apt-get", "install", "-y", package_name], timeout=600)
    if not res.ok:
        return False, res.stderr.strip() or f"Failed to install {package_name}."
    return True, f"Installed driver package {package_name}."


def _get_dpkg_owned_firmware_paths() -> set[str]:
    """Read /var/lib/dpkg/info/*.list to identify distro-managed firmware files."""
    owned: set[str] = set()
    info_dir = Path("/var/lib/dpkg/info")
    if not info_dir.exists():
        return owned
    for list_file in info_dir.glob("*.list"):
        try:
            for line in list_file.read_text(errors="replace").splitlines():
                if line.startswith(("/lib/firmware/", "/usr/lib/firmware/")):
                    owned.add(line)
                    if line.startswith("/usr/lib/firmware/"):
                        owned.add("/lib/firmware/" + line[len("/usr/lib/firmware/"):])
                    elif line.startswith("/lib/firmware/"):
                        owned.add("/usr/lib/firmware/" + line[len("/lib/firmware/"):])
        except OSError:
            pass
    return owned


def _collect_custom_firmware_files() -> list[Path]:
    """Find manually installed / custom firmware files not owned by any dpkg package."""
    owned = _get_dpkg_owned_firmware_paths()
    custom: list[Path] = []
    fw_dir = Path("/lib/firmware")
    if fw_dir.exists():
        for root, _, files in os.walk(fw_dir):
            for fname in files:
                fpath = Path(root) / fname
                if str(fpath) not in owned:
                    custom.append(fpath)
    return custom


def _collect_driver_paths(kver: str, include_all_firmware: bool = False) -> list[Path]:
    """Collect driver config files, out-of-tree modules, DKMS trees, and custom firmware."""
    candidates = [
        Path("/etc/modprobe.d"),
        Path("/etc/modules-load.d"),
        Path("/etc/modules"),
        Path("/etc/udev/rules.d"),
        Path("/etc/udev/hwdb.d"),
        Path("/etc/X11/xorg.conf"),
        Path("/etc/X11/xorg.conf.d"),
        Path("/etc/default/grub"),
        Path(f"/lib/modules/{kver}/updates"),
        Path(f"/lib/modules/{kver}/extra"),
        Path(f"/lib/modules/{kver}/dkms"),
        Path("/var/lib/dkms"),
        Path("/usr/local/lib/firmware"),
    ]
    if include_all_firmware:
        candidates.append(Path("/lib/firmware"))

    existing = [p for p in candidates if p.exists()]

    if not include_all_firmware:
        existing.extend(_collect_custom_firmware_files())

    # Include DKMS source directories in /usr/src
    usr_src = Path("/usr/src")
    if usr_src.exists():
        for child in usr_src.iterdir():
            if child.is_dir() and (child / "dkms.conf").exists():
                existing.append(child)

    return existing


def backup_drivers(
    dest_dir: Path | None = None,
    include_debs: bool = False,
    include_all_firmware: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> Path:
    """Create a compressed driver backup archive with manifest.json."""
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    backup_root = (dest_dir or get_default_backup_root()) / "drivers"
    backup_root.mkdir(parents=True, exist_ok=True)

    kver = platform.release()
    hostname = platform.node() or "ubuntu"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    archive_path = backup_root / f"drivers-{hostname}-{kver}-{stamp}.tar.gz"

    log("Scanning loaded kernel modules, custom firmware, and driver packages...")
    modules = list_loaded_modules(enrich_modinfo=True)
    packages = list_driver_packages()
    dkms_lines = list_dkms_status()
    paths = _collect_driver_paths(kver, include_all_firmware=include_all_firmware)

    manifest = {
        "type": "drivers",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hostname": hostname,
        "kernel_release": kver,
        "architecture": platform.machine(),
        "dkms_status": dkms_lines,
        "driver_packages": [asdict(p) for p in packages],
        "loaded_modules": [asdict(m) for m in modules],
        "included_paths": [str(p) for p in paths],
        "includes_debs": include_debs,
    }

    with tempfile.TemporaryDirectory(prefix="linux-studio-drv-") as tmp:
        tmp_path = Path(tmp)
        manifest_file = tmp_path / "manifest.json"
        manifest_file.write_text(json.dumps(manifest, indent=2))

        deb_files: list[Path] = []
        if include_debs and packages:
            deb_dir = tmp_path / "debs"
            deb_dir.mkdir()
            log(f"Downloading {len(packages)} driver .deb packages (best-effort)...")
            pkg_names = [p.name for p in packages]
            # Download in batches; ignore failures for locally-built packages
            for i in range(0, len(pkg_names), 20):
                batch = pkg_names[i : i + 20]
                run_cmd(["apt-get", "download", *batch], timeout=120, env={"PWD": str(deb_dir)})
                # apt-get download writes to cwd; move any downloaded debs if cwd differed
            # Also check /var/cache/apt/archives for cached debs
            apt_cache = Path("/var/cache/apt/archives")
            if apt_cache.exists():
                for p in packages:
                    for cached in apt_cache.glob(f"{p.name}_*.deb"):
                        shutil.copy2(cached, deb_dir / cached.name)
            deb_files = list(deb_dir.glob("*.deb"))

        log(f"Writing archive {archive_path.name}...")
        with tarfile.open(archive_path, "w:gz") as tar:
            tar.add(manifest_file, arcname="manifest.json")
            for p in paths:
                arcname = str(p).lstrip("/")
                try:
                    tar.add(p, arcname=arcname)
                except PermissionError:
                    log(f"Skipped unreadable path: {p}")
            for deb in deb_files:
                tar.add(deb, arcname=f"debs/{deb.name}")

    log(f"Driver backup complete: {archive_path}")
    return archive_path


def inspect_driver_backup(archive_path: Path) -> dict:
    """Read manifest.json from a driver backup archive."""
    with tarfile.open(archive_path, "r:gz") as tar:
        member = tar.getmember("manifest.json")
        f = tar.extractfile(member)
        if f is None:
            raise ValueError("manifest.json missing or unreadable in archive.")
        return json.loads(f.read().decode("utf-8"))


def _is_safe_tar_member(member: tarfile.TarInfo) -> bool:
    """Prevent path traversal and restrict extraction to allowlisted driver paths."""
    name = member.name.lstrip("./")
    if name.startswith("/") or ".." in Path(name).parts:
        return False
    if member.issym() or member.islnk():
        link = member.linkname
        if link.startswith("/") or ".." in Path(link).parts:
            return False
    return any(name == prefix or name.startswith(prefix) for prefix in ALLOWED_RESTORE_PREFIXES)


def restore_drivers(
    archive_path: Path,
    restore_configs: bool = True,
    restore_modules: bool = True,
    reinstall_debs: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Restore driver configurations, out-of-tree modules, and optionally .deb packages."""
    if not is_root():
        return False, "Root privileges are required to restore system drivers."

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    try:
        manifest = inspect_driver_backup(archive_path)
    except Exception as exc:
        return False, f"Invalid driver backup archive: {exc}"

    if manifest.get("type") != "drivers":
        return False, "Selected archive is not a driver backup."

    log("Creating pre-restore safety backup...")
    try:
        backup_drivers(dest_dir=archive_path.parent.parent, include_debs=False)
    except Exception as exc:
        log(f"Warning: pre-restore safety backup failed: {exc}")

    log(f"Extracting driver files from {archive_path.name}...")
    extracted_count = 0
    with tarfile.open(archive_path, "r:gz") as tar:
        safe_members: list[tarfile.TarInfo] = []
        for member in tar.getmembers():
            if not _is_safe_tar_member(member):
                continue
            rel = member.name.lstrip("./")
            is_mod = rel.startswith(("lib/modules/", "usr/lib/modules/", "var/lib/dkms/", "usr/src/"))
            if is_mod and not restore_modules:
                continue
            if not is_mod and not restore_configs:
                continue
            safe_members.append(member)

        tar.extractall(path="/", members=safe_members)
        extracted_count = len(safe_members)

    log(f"Restored {extracted_count} files/directories.")

    if reinstall_debs:
        with tempfile.TemporaryDirectory(prefix="linux-studio-debs-") as tmp:
            with tarfile.open(archive_path, "r:gz") as tar:
                deb_members = [m for m in tar.getmembers() if m.name.startswith("debs/") and m.name.endswith(".deb")]
                if deb_members:
                    tar.extractall(path=tmp, members=deb_members)
                    deb_paths = [str(Path(tmp) / m.name) for m in deb_members]
                    log(f"Installing {len(deb_paths)} backed-up .deb packages...")
                    dpkg_res = run_cmd(["dpkg", "-i", *deb_paths], timeout=300)
                    if not dpkg_res.ok:
                        log("Resolving package dependencies via apt-get -f install...")
                        run_cmd(["apt-get", "-f", "install", "-y"], timeout=300)

    log("Rebuilding kernel module dependencies (depmod -a)...")
    run_cmd(["depmod", "-a"], timeout=60)

    if shutil.which("dkms"):
        log("Running dkms autoinstall...")
        run_cmd(["dkms", "autoinstall"], timeout=180)

    if shutil.which("update-initramfs"):
        log("Updating initramfs...")
        run_cmd(["update-initramfs", "-u"], timeout=180)

    return True, f"Successfully restored {extracted_count} driver items from {archive_path.name}."
