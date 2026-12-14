"""CLI entry point and privileged helper for Linux Studio."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .drivers import (
    backup_drivers,
    detect_hardware_driver_status,
    get_recommended_drivers,
    inspect_driver_backup,
    install_driver_package,
    list_driver_packages,
    list_loaded_modules,
    load_kernel_module,
    restore_drivers,
)
from .kernels import backup_kernel, hold_kernel, inspect_kernel_backup, list_installed_kernels, remove_kernel, restore_kernel
from .privilege import is_root
from .sysinfo import get_system_overview
from .system_tools import (
    backup_system_config,
    control_service,
    list_all_backups,
    restore_system_config,
    run_cleanup,
)


def _run_helper(argv: list[str]) -> int:
    """Privileged backend helper invoked via pkexec or directly as root."""
    parser = argparse.ArgumentParser(prog="linux-studio-helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bd = sub.add_parser("backup-drivers")
    p_bd.add_argument("--dest", type=Path, default=None)
    p_bd.add_argument("--include-debs", action="store_true")
    p_bd.add_argument("--include-all-firmware", action="store_true")

    p_rd = sub.add_parser("restore-drivers")
    p_rd.add_argument("archive", type=Path)
    p_rd.add_argument("--no-configs", action="store_true")
    p_rd.add_argument("--no-modules", action="store_true")
    p_rd.add_argument("--reinstall-debs", action="store_true")

    p_bk = sub.add_parser("backup-kernel")
    p_bk.add_argument("--version", default=None)
    p_bk.add_argument("--dest", type=Path, default=None)

    p_rk = sub.add_parser("restore-kernel")
    p_rk.add_argument("archive", type=Path)
    p_rk.add_argument("--restore-grub", action="store_true")

    p_hk = sub.add_parser("hold-kernel")
    p_hk.add_argument("version")
    p_hk.add_argument("--unhold", action="store_true")

    p_rmk = sub.add_parser("remove-kernel")
    p_rmk.add_argument("version")

    p_bs = sub.add_parser("backup-sysconfig")
    p_bs.add_argument("--dest", type=Path, default=None)

    p_rs = sub.add_parser("restore-sysconfig")
    p_rs.add_argument("archive", type=Path)

    p_svc = sub.add_parser("service-control")
    p_svc.add_argument("unit")
    p_svc.add_argument("action", choices=["start", "stop", "restart", "enable", "disable"])

    p_cl = sub.add_parser("cleanup")
    p_cl.add_argument("--clean-apt", action="store_true")
    p_cl.add_argument("--autoremove", action="store_true")
    p_cl.add_argument("--vacuum-journal", action="store_true")

    p_lm = sub.add_parser("load-module")
    p_lm.add_argument("module")

    p_id = sub.add_parser("install-driver")
    p_id.add_argument("package")

    args = parser.parse_args(argv)

    if args.cmd == "backup-drivers":
        path = backup_drivers(
            dest_dir=args.dest,
            include_debs=args.include_debs,
            include_all_firmware=args.include_all_firmware,
            progress_cb=print,
        )
        print(f"ARCHIVE:{path}")
        return 0

    if args.cmd == "restore-drivers":
        ok, msg = restore_drivers(
            args.archive,
            restore_configs=not args.no_configs,
            restore_modules=not args.no_modules,
            reinstall_debs=args.reinstall_debs,
            progress_cb=print,
        )
        print(msg)
        return 0 if ok else 1

    if args.cmd == "backup-kernel":
        path = backup_kernel(version=args.version, dest_dir=args.dest, progress_cb=print)
        print(f"ARCHIVE:{path}")
        return 0

    if args.cmd == "restore-kernel":
        ok, msg = restore_kernel(args.archive, restore_grub_cfg=args.restore_grub, progress_cb=print)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "hold-kernel":
        ok, msg = hold_kernel(args.version, hold=not args.unhold)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "remove-kernel":
        ok, msg = remove_kernel(args.version)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "backup-sysconfig":
        path = backup_system_config(dest_dir=args.dest)
        print(f"ARCHIVE:{path}")
        return 0

    if args.cmd == "restore-sysconfig":
        ok, msg = restore_system_config(args.archive)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "service-control":
        ok, msg = control_service(args.unit, args.action)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "cleanup":
        ok, msg = run_cleanup(
            clean_apt=args.clean_apt,
            autoremove=args.autoremove,
            vacuum_journal=args.vacuum_journal,
        )
        print(msg)
        return 0 if ok else 1

    if args.cmd == "load-module":
        ok, msg = load_kernel_module(args.module)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "install-driver":
        ok, msg = install_driver_package(args.package)
        print(msg)
        return 0 if ok else 1

    return 1


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)

    # Support running as linux-studio-helper or --helper
    if Path(sys.argv[0]).name == "linux-studio-helper":
        return _run_helper(args_list)
    if args_list and args_list[0] == "--helper":
        return _run_helper(args_list[1:])

    # If no CLI subcommand is passed, launch GUI
    if not args_list:
        from .ui import launch_gui
        return launch_gui()

    parser = argparse.ArgumentParser(
        prog="linux-studio",
        description="Linux Studio — Ubuntu Driver, Kernel & System Utility",
    )
    parser.add_argument("--version", action="version", version=f"Linux Studio {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("gui", help="Launch the Linux Studio graphical interface")
    sub.add_parser("info", help="Show system, kernel, and hardware summary")
    sub.add_parser("detect-drivers", help="Device Manager-style scan for missing or available drivers")
    sub.add_parser("list-drivers", help="List loaded kernel modules and driver packages")
    sub.add_parser("list-kernels", help="List installed kernels")
    sub.add_parser("list-backups", help="List all driver, kernel, and system backups")

    p_bd = sub.add_parser("backup-drivers", help="Create a driver backup archive")
    p_bd.add_argument("--dest", type=Path, default=None)
    p_bd.add_argument("--include-debs", action="store_true")
    p_bd.add_argument("--include-all-firmware", action="store_true")

    p_rd = sub.add_parser("restore-drivers", help="Restore drivers from a backup archive (requires root)")
    p_rd.add_argument("archive", type=Path)
    p_rd.add_argument("--reinstall-debs", action="store_true")

    p_bk = sub.add_parser("backup-kernel", help="Create a kernel backup archive")
    p_bk.add_argument("--kernel-version", default=None)
    p_bk.add_argument("--dest", type=Path, default=None)

    p_rk = sub.add_parser("restore-kernel", help="Restore a kernel from a backup archive (requires root)")
    p_rk.add_argument("archive", type=Path)
    p_rk.add_argument("--restore-grub", action="store_true")

    p_insp = sub.add_parser("inspect-backup", help="Inspect manifest.json inside a backup archive")
    p_insp.add_argument("archive", type=Path)

    parsed = parser.parse_args(args_list)

    if parsed.cmd in (None, "gui"):
        from .ui import launch_gui
        return launch_gui()

    if parsed.cmd == "info":
        ov = get_system_overview()
        print(f"Hostname:     {ov.hostname}")
        print(f"OS:           {ov.os_name}")
        print(f"Kernel:       {ov.kernel_release} ({ov.architecture})")
        print(f"CPU:          {ov.cpu_model} ({ov.cpu_cores} cores)")
        print(f"Memory:       {ov.mem_used_gb} / {ov.mem_total_gb} GB")
        print(f"Disk (/):     {ov.disk_used_gb} / {ov.disk_total_gb} GB")
        print(f"Uptime:       {ov.uptime}")
        return 0

    if parsed.cmd == "detect-drivers":
        devs = detect_hardware_driver_status()
        for d in devs:
            drv = d.driver_in_use or (f"available: {', '.join(d.available_modules)}" if d.available_modules else "none")
            print(f"[{d.status:27s}] {d.bus} {d.slot} | {d.device_class}: {d.name} ({d.vendor_device_id}) -> {drv}")
        recs = get_recommended_drivers()
        if recs:
            print("\nUbuntu Recommended/Available Drivers:")
            for r in recs:
                st = "INSTALLED" if r.installed else ("RECOMMENDED" if r.recommended else "available")
                print(f"  {r.package_name:36s} [{st}] for {r.device_name}")
        return 0

    if parsed.cmd == "list-drivers":
        mods = list_loaded_modules(enrich_modinfo=True)
        pkgs = list_driver_packages()
        print(f"Loaded kernel modules ({len(mods)}):")
        for m in mods[:30]:
            tag = "in-tree" if m.intree else "OUT-OF-TREE"
            print(f"  {m.name:28s} [{tag}] {m.description}")
        if len(mods) > 30:
            print(f"  ... and {len(mods) - 30} more")
        print(f"\nInstalled driver/firmware packages ({len(pkgs)}):")
        for p in pkgs:
            print(f"  {p.name:36s} {p.version}")
        return 0

    if parsed.cmd == "list-kernels":
        for k in list_installed_kernels():
            flags = []
            if k.is_running:
                flags.append("RUNNING")
            if k.is_held:
                flags.append("HELD")
            flag_str = f" [{', '.join(flags)}]" if flags else ""
            print(f"  {k.version:30s} {k.modules_size_mb:6.1f} MB{flag_str}")
        return 0

    if parsed.cmd == "list-backups":
        backups = list_all_backups()
        if not backups:
            print("No backups found.")
            return 0
        for b in backups:
            print(f"  [{b.kind:9s}] {b.modified}  {b.size_mb:6.2f} MB  {b.path}")
        return 0

    if parsed.cmd == "backup-drivers":
        path = backup_drivers(
            dest_dir=parsed.dest,
            include_debs=parsed.include_debs,
            include_all_firmware=parsed.include_all_firmware,
            progress_cb=print,
        )
        print(f"Saved: {path}")
        return 0

    if parsed.cmd == "restore-drivers":
        if not is_root():
            print("Error: restore-drivers must be run as root (e.g. sudo linux-studio restore-drivers ...)", file=sys.stderr)
            return 1
        ok, msg = restore_drivers(parsed.archive, reinstall_debs=parsed.reinstall_debs, progress_cb=print)
        print(msg)
        return 0 if ok else 1

    if parsed.cmd == "backup-kernel":
        path = backup_kernel(version=parsed.kernel_version, dest_dir=parsed.dest, progress_cb=print)
        print(f"Saved: {path}")
        return 0

    if parsed.cmd == "restore-kernel":
        if not is_root():
            print("Error: restore-kernel must be run as root (e.g. sudo linux-studio restore-kernel ...)", file=sys.stderr)
            return 1
        ok, msg = restore_kernel(parsed.archive, restore_grub_cfg=parsed.restore_grub, progress_cb=print)
        print(msg)
        return 0 if ok else 1

    if parsed.cmd == "inspect-backup":
        try:
            data = inspect_driver_backup(parsed.archive)
        except Exception:
            data = inspect_kernel_backup(parsed.archive)
        print(json.dumps(data, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
