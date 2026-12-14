"""GTK4 + Libadwaita graphical user interface for Linux Studio."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, SYSTEM_BACKUP_DIR, __version__
from .drivers import (
    detect_hardware_driver_status,
    get_recommended_drivers,
    inspect_driver_backup,
    list_dkms_status,
    list_driver_packages,
    list_loaded_modules,
)
from .kernels import get_grub_settings, inspect_kernel_backup, list_installed_kernels
from .privilege import run_privileged
from .sysinfo import get_dmesg_logs, get_journal_errors, get_system_overview
from .system_tools import get_maintenance_stats, list_all_backups, list_systemd_services


class LinuxStudioWindow(Adw.ApplicationWindow):
    """Main Linux Studio window with NavigationSplitView."""

    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1080, 720)
        self.custom_backup_dir: Path | None = None

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.split_view = Adw.NavigationSplitView()
        self.toast_overlay.set_child(self.split_view)

        # Sidebar
        self.sidebar_list = Gtk.ListBox()
        self.sidebar_list.add_css_class("navigation-sidebar")
        self.sidebar_list.connect("row-selected", self._on_nav_selected)

        nav_items = [
            ("dashboard", "Dashboard", "computer-symbolic"),
            ("drivers", "Driver Studio", "applications-engineering-symbolic"),
            ("kernels", "Kernel Studio", "system-run-symbolic"),
            ("system", "System Studio", "preferences-system-symbolic"),
            ("logs", "Diagnostics & Logs", "utilities-terminal-symbolic"),
        ]
        for key, label, icon_name in nav_items:
            row = Gtk.ListBoxRow()
            row.nav_key = key  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(10)
            box.set_margin_bottom(10)
            box.set_margin_start(8)
            box.set_margin_end(8)
            box.append(Gtk.Image.new_from_icon_name(icon_name))
            lbl = Gtk.Label(label=label, xalign=0)
            box.append(lbl)
            row.set_child(box)
            self.sidebar_list.append(row)

        sidebar_toolbar = Adw.ToolbarView()
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle=f"v{__version__}"))
        sidebar_toolbar.add_top_bar(sidebar_header)
        sidebar_toolbar.set_content(self.sidebar_list)

        sidebar_page = Adw.NavigationPage.new(sidebar_toolbar, APP_NAME)
        self.split_view.set_sidebar(sidebar_page)

        # Content stack
        self.content_stack = Gtk.Stack()
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        content_toolbar = Adw.ToolbarView()
        self.content_header = Adw.HeaderBar()
        self.content_title = Adw.WindowTitle(title="Dashboard", subtitle="System Overview")
        self.content_header.set_title_widget(self.content_title)

        refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Refresh current view")
        refresh_btn.connect("clicked", lambda *_: self._refresh_current_page())
        self.content_header.pack_end(refresh_btn)

        self.spinner = Gtk.Spinner()
        self.content_header.pack_end(self.spinner)

        content_toolbar.add_top_bar(self.content_header)
        content_toolbar.set_content(self.content_stack)

        content_page = Adw.NavigationPage.new(content_toolbar, "Content")
        self.split_view.set_content(content_page)

        # Build pages
        self.pages: dict[str, tuple[str, str, Gtk.Widget]] = {
            "dashboard": ("Dashboard", "System & Hardware Overview", self._build_dashboard_page()),
            "drivers": ("Driver Studio", "Backup, Restore & Inspect Drivers", self._build_drivers_page()),
            "kernels": ("Kernel Studio", "Backup, Restore & Manage Kernels", self._build_kernels_page()),
            "system": ("System Studio", "Snapshots, Services & Cleanup", self._build_system_page()),
            "logs": ("Diagnostics & Logs", "Kernel dmesg & Journal Errors", self._build_logs_page()),
        }
        for key, (_, _, widget) in self.pages.items():
            self.content_stack.add_named(widget, key)

        # Select Dashboard initially
        first_row = self.sidebar_list.get_row_at_index(0)
        if first_row:
            self.sidebar_list.select_row(first_row)

    def show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        self.toast_overlay.add_toast(toast)

    def _run_async(self, work: Callable[[], object], on_done: Callable[[object], None]) -> None:
        self.spinner.start()

        def worker() -> None:
            try:
                result = work()
                GLib.idle_add(self._finish_async, result, on_done)
            except Exception as exc:
                GLib.idle_add(self._finish_async_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_async(self, result: object, on_done: Callable[[object], None]) -> bool:
        self.spinner.stop()
        on_done(result)
        return False

    def _finish_async_error(self, err: str) -> bool:
        self.spinner.stop()
        self.show_toast(f"Error: {err}")
        return False

    def _on_nav_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        key = getattr(row, "nav_key", "dashboard")
        title, subtitle, _ = self.pages[key]
        self.content_title.set_title(title)
        self.content_title.set_subtitle(subtitle)
        self.content_stack.set_visible_child_name(key)
        self._refresh_current_page()

    def _refresh_current_page(self) -> None:
        name = self.content_stack.get_visible_child_name()
        if name == "dashboard":
            self._load_dashboard()
        elif name == "drivers":
            self._load_drivers()
        elif name == "kernels":
            self._load_kernels()
        elif name == "system":
            self._load_system()
        elif name == "logs":
            self._load_logs()

    def _clear_group(self, group: Adw.PreferencesGroup, rows: list[Gtk.Widget]) -> None:
        for r in rows:
            group.remove(r)
        rows.clear()

    def _confirm_dialog(self, heading: str, body: str, confirm_label: str, destructive: bool, on_confirm: Callable[[], None]) -> None:
        dialog = Adw.AlertDialog.new(heading, body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("confirm", confirm_label)
        if destructive:
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
        else:
            dialog.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")

        def on_resp(_dlg: Adw.AlertDialog, resp: str) -> None:
            if resp == "confirm":
                on_confirm()

        dialog.connect("response", on_resp)
        dialog.present(self)

    # ------------------------------------------------------------------
    # 1. Dashboard Page
    # ------------------------------------------------------------------
    def _build_dashboard_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        self.dash_actions_group = Adw.PreferencesGroup(title="Quick Backup Actions", description="Create restore points before updates or driver changes")
        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        actions_box.set_margin_top(6)
        actions_box.set_margin_bottom(6)

        btn_drv = Gtk.Button(label="Backup Drivers")
        btn_drv.add_css_class("suggested-action")
        btn_drv.connect("clicked", lambda *_: self._trigger_driver_backup(include_debs=False))

        btn_kern = Gtk.Button(label="Backup Running Kernel")
        btn_kern.connect("clicked", lambda *_: self._trigger_kernel_backup(None))

        btn_cfg = Gtk.Button(label="Snapshot System Config")
        btn_cfg.connect("clicked", lambda *_: self._trigger_sysconfig_backup())

        actions_box.append(btn_drv)
        actions_box.append(btn_kern)
        actions_box.append(btn_cfg)
        self.dash_actions_group.add(actions_box)
        page.add(self.dash_actions_group)

        self.dash_sys_group = Adw.PreferencesGroup(title="System Summary")
        self.dash_sys_rows: list[Gtk.Widget] = []
        page.add(self.dash_sys_group)

        self.dash_hw_group = Adw.PreferencesGroup(title="Hardware (PCI & USB)")
        self.dash_hw_rows: list[Gtk.Widget] = []
        page.add(self.dash_hw_group)

        return page

    def _load_dashboard(self) -> None:
        def work() -> object:
            return get_system_overview()

        def done(ov: object) -> None:
            self._clear_group(self.dash_sys_group, self.dash_sys_rows)
            self._clear_group(self.dash_hw_group, self.dash_hw_rows)

            info_pairs = [
                ("Hostname", ov.hostname),
                ("Operating System", ov.os_name),
                ("Running Kernel", f"{ov.kernel_release} ({ov.architecture})"),
                ("Processor", f"{ov.cpu_model} ({ov.cpu_cores} cores)"),
                ("Memory Usage", f"{ov.mem_used_gb} / {ov.mem_total_gb} GB"),
                ("Root Disk (/)", f"{ov.disk_used_gb} / {ov.disk_total_gb} GB"),
                ("Uptime", ov.uptime),
            ]
            for title, val in info_pairs:
                row = Adw.ActionRow(title=title, subtitle=val)
                row.add_css_class("property")
                self.dash_sys_group.add(row)
                self.dash_sys_rows.append(row)

            pci_exp = Adw.ExpanderRow(title=f"PCI Devices ({len(ov.pci_devices)})", subtitle="GPUs, network cards, storage controllers")
            for dev in ov.pci_devices[:30]:
                pci_exp.add_row(Adw.ActionRow(title=dev))
            self.dash_hw_group.add(pci_exp)
            self.dash_hw_rows.append(pci_exp)

            usb_exp = Adw.ExpanderRow(title=f"USB Devices ({len(ov.usb_devices)})", subtitle="Connected USB peripherals")
            for dev in ov.usb_devices[:30]:
                usb_exp.add_row(Adw.ActionRow(title=dev))
            self.dash_hw_group.add(usb_exp)
            self.dash_hw_rows.append(usb_exp)

        self._run_async(work, done)

    # ------------------------------------------------------------------
    # 2. Driver Studio Page
    # ------------------------------------------------------------------
    def _build_drivers_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        ctrl_group = Adw.PreferencesGroup(title="Driver Backup & Restore")
        self.drv_dest_row = Adw.ActionRow(
            title="Backup Destination Folder",
            subtitle=f"{SYSTEM_BACKUP_DIR}/drivers (default)",
        )
        btn_choose_drv_dir = Gtk.Button(label="Choose Folder...", valign=Gtk.Align.CENTER)
        btn_choose_drv_dir.connect("clicked", lambda *_: self._pick_backup_folder())
        btn_reset_drv_dir = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        btn_reset_drv_dir.connect("clicked", lambda *_: self._reset_backup_folder())
        self.drv_dest_row.add_suffix(btn_choose_drv_dir)
        self.drv_dest_row.add_suffix(btn_reset_drv_dir)
        ctrl_group.add(self.drv_dest_row)

        self.drv_include_debs = Adw.SwitchRow(
            title="Include .deb Driver Packages",
            subtitle="Bundles cached or downloadable .deb files for offline reinstall",
        )
        ctrl_group.add(self.drv_include_debs)

        self.drv_include_all_fw = Adw.SwitchRow(
            title="Include Full /lib/firmware Tree",
            subtitle="Custom/non-dpkg firmware files are always included; enable to archive all distro firmware too",
        )
        ctrl_group.add(self.drv_include_all_fw)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        btn_row.set_margin_top(8)
        btn_row.set_margin_bottom(8)

        b_backup = Gtk.Button(label="Create Driver Backup")
        b_backup.add_css_class("suggested-action")
        b_backup.connect(
            "clicked",
            lambda *_: self._trigger_driver_backup(
                self.drv_include_debs.get_active(),
                self.drv_include_all_fw.get_active(),
            ),
        )

        b_restore_file = Gtk.Button(label="Restore from Archive...")
        b_restore_file.connect("clicked", lambda *_: self._pick_archive_and_restore("drivers"))

        btn_row.append(b_backup)
        btn_row.append(b_restore_file)
        ctrl_group.add(btn_row)
        page.add(ctrl_group)

        self.drv_backups_group = Adw.PreferencesGroup(title="Available Driver Backups")
        self.drv_backup_rows: list[Gtk.Widget] = []
        page.add(self.drv_backups_group)

        self.drv_devmgr_group = Adw.PreferencesGroup(
            title="Device Manager (Missing & Unbound Drivers)",
            description="Hardware devices missing a bound kernel driver or with available Ubuntu drivers",
        )
        self.drv_devmgr_rows: list[Gtk.Widget] = []
        page.add(self.drv_devmgr_group)

        self.drv_dkms_group = Adw.PreferencesGroup(title="DKMS Modules")
        self.drv_dkms_rows: list[Gtk.Widget] = []
        page.add(self.drv_dkms_group)

        self.drv_pkgs_group = Adw.PreferencesGroup(title="Installed Driver & Firmware Packages")
        self.drv_pkg_rows: list[Gtk.Widget] = []
        page.add(self.drv_pkgs_group)

        self.drv_mods_group = Adw.PreferencesGroup(title="Loaded Kernel Modules")
        self.drv_mod_rows: list[Gtk.Widget] = []
        page.add(self.drv_mods_group)

        return page

    def _load_drivers(self) -> None:
        extra = [self.custom_backup_dir] if self.custom_backup_dir else None

        def work() -> object:
            return (
                [b for b in list_all_backups(extra_roots=extra) if b.kind == "drivers"],
                detect_hardware_driver_status(),
                get_recommended_drivers(),
                list_dkms_status(),
                list_driver_packages(),
                list_loaded_modules(enrich_modinfo=True),
            )

        def done(res: object) -> None:
            backups, hw_devs, recs, dkms, pkgs, mods = res  # type: ignore[misc]
            self._clear_group(self.drv_backups_group, self.drv_backup_rows)
            self._clear_group(self.drv_devmgr_group, self.drv_devmgr_rows)
            self._clear_group(self.drv_dkms_group, self.drv_dkms_rows)
            self._clear_group(self.drv_pkgs_group, self.drv_pkg_rows)
            self._clear_group(self.drv_mods_group, self.drv_mod_rows)

            if not backups:
                r = Adw.ActionRow(title="No driver backups yet", subtitle="Click 'Create Driver Backup' above to create one.")
                self.drv_backups_group.add(r)
                self.drv_backup_rows.append(r)
            else:
                for b in backups:
                    r = Adw.ActionRow(title=b.name, subtitle=f"{b.modified} • {b.size_mb} MB")
                    btn_insp = Gtk.Button(label="Inspect", valign=Gtk.Align.CENTER)
                    btn_insp.connect("clicked", lambda _b, p=b.path: self._inspect_archive(p, "drivers"))
                    btn_rest = Gtk.Button(label="Restore", valign=Gtk.Align.CENTER)
                    btn_rest.add_css_class("destructive-action")
                    btn_rest.connect("clicked", lambda _b, p=b.path: self._confirm_restore_drivers(p))
                    r.add_suffix(btn_insp)
                    r.add_suffix(btn_rest)
                    self.drv_backups_group.add(r)
                    self.drv_backup_rows.append(r)

            missing = [d for d in hw_devs if d.status in ("Missing Driver", "Module Available (Unloaded)")]
            if not missing:
                ok_row = Adw.ActionRow(
                    title="All non-bridge hardware devices have active drivers",
                    subtitle=f"Scanned {len(hw_devs)} PCI & USB devices",
                )
                ok_row.add_prefix(Gtk.Image.new_from_icon_name("emblem-ok-symbolic"))
                self.drv_devmgr_group.add(ok_row)
                self.drv_devmgr_rows.append(ok_row)
            else:
                for d in missing:
                    sub = f"{d.bus} {d.slot} • {d.device_class} ({d.vendor_device_id}) • {d.status}"
                    if d.available_modules:
                        sub += f" • Available: {', '.join(d.available_modules)}"
                    r = Adw.ActionRow(title=d.name, subtitle=sub)
                    r.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
                    if d.available_modules:
                        mod_to_load = d.available_modules[0]
                        btn_load = Gtk.Button(label=f"Load {mod_to_load}", valign=Gtk.Align.CENTER)
                        btn_load.connect("clicked", lambda _b, m=mod_to_load: self._load_module(m))
                        r.add_suffix(btn_load)
                    self.drv_devmgr_group.add(r)
                    self.drv_devmgr_rows.append(r)

            for rec in recs:
                if not rec.installed:
                    tag = "Recommended" if rec.recommended else "Available"
                    r = Adw.ActionRow(title=f"{rec.package_name} ({tag})", subtitle=f"For: {rec.device_name}")
                    r.add_prefix(Gtk.Image.new_from_icon_name("software-update-available-symbolic"))
                    btn_inst = Gtk.Button(label="Install", valign=Gtk.Align.CENTER)
                    btn_inst.add_css_class("suggested-action")
                    btn_inst.connect("clicked", lambda _b, p=rec.package_name: self._install_driver_pkg(p))
                    r.add_suffix(btn_inst)
                    self.drv_devmgr_group.add(r)
                    self.drv_devmgr_rows.append(r)

            all_hw_exp = Adw.ExpanderRow(
                title=f"All Hardware Devices ({len(hw_devs)})",
                subtitle="Full Device Manager tree (PCI & USB)",
            )
            for d in hw_devs:
                drv_label = d.driver_in_use or d.status
                all_hw_exp.add_row(Adw.ActionRow(title=f"[{d.bus}] {d.name}", subtitle=f"{d.device_class} • Driver: {drv_label}"))
            self.drv_devmgr_group.add(all_hw_exp)
            self.drv_devmgr_rows.append(all_hw_exp)

            if not dkms:
                r = Adw.ActionRow(title="No DKMS modules registered")
                self.drv_dkms_group.add(r)
                self.drv_dkms_rows.append(r)
            else:
                for line in dkms:
                    r = Adw.ActionRow(title=line)
                    self.drv_dkms_group.add(r)
                    self.drv_dkms_rows.append(r)

            pkg_exp = Adw.ExpanderRow(title=f"Driver & Firmware Packages ({len(pkgs)})", subtitle="Expand to view installed packages")
            for p in pkgs[:80]:
                pkg_exp.add_row(Adw.ActionRow(title=f"{p.name} ({p.version})", subtitle=p.description))
            self.drv_pkgs_group.add(pkg_exp)
            self.drv_pkg_rows.append(pkg_exp)

            out_of_tree = [m for m in mods if not m.intree]
            mod_exp = Adw.ExpanderRow(
                title=f"Loaded Kernel Modules ({len(mods)} total, {len(out_of_tree)} out-of-tree)",
                subtitle="Expand to inspect loaded modules",
            )
            for m in sorted(mods, key=lambda x: (x.intree, x.name))[:100]:
                tag = "in-tree" if m.intree else "OUT-OF-TREE"
                mod_exp.add_row(Adw.ActionRow(title=f"{m.name} [{tag}]", subtitle=m.description or m.filename))
            self.drv_mods_group.add(mod_exp)
            self.drv_mod_rows.append(mod_exp)

        self._run_async(work, done)

    def _load_module(self, module_name: str) -> None:
        self.show_toast(f"Loading kernel module {module_name}...")

        def work() -> object:
            return run_privileged(["load-module", module_name], timeout=30)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _install_driver_pkg(self, pkg_name: str) -> None:
        self.show_toast(f"Installing driver package {pkg_name}...")

        def work() -> object:
            return run_privileged(["install-driver", pkg_name], timeout=600)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _trigger_driver_backup(self, include_debs: bool, include_all_fw: bool = False) -> None:
        self.show_toast("Starting driver backup...")
        args = ["backup-drivers"]
        if self.custom_backup_dir:
            args.extend(["--dest", str(self.custom_backup_dir)])
        if include_debs:
            args.append("--include-debs")
        if include_all_fw:
            args.append("--include-all-firmware")

        def work() -> object:
            return run_privileged(args, timeout=600)

        def done(res: object) -> None:
            if res.ok:
                self.show_toast("Driver backup completed successfully.")
                self._refresh_current_page()
            else:
                self.show_toast(f"Driver backup failed: {res.stderr.strip() or res.stdout.strip()}")

        self._run_async(work, done)

    def _confirm_restore_drivers(self, archive_path: Path) -> None:
        self._confirm_dialog(
            "Restore Drivers?",
            f"This will restore driver configs and out-of-tree modules from:\n{archive_path.name}\n\nA pre-restore safety backup will be created automatically.",
            "Restore Drivers",
            destructive=True,
            on_confirm=lambda: self._execute_restore_drivers(archive_path),
        )

    def _execute_restore_drivers(self, archive_path: Path) -> None:
        self.show_toast("Restoring drivers (this may take a minute)...")

        def work() -> object:
            return run_privileged(["restore-drivers", str(archive_path)], timeout=600)

        def done(res: object) -> None:
            if res.ok:
                self.show_toast("Drivers restored! A reboot is recommended.")
                self._refresh_current_page()
            else:
                self.show_toast(f"Restore failed: {res.stderr.strip() or res.stdout.strip()}")

        self._run_async(work, done)

    # ------------------------------------------------------------------
    # 3. Kernel Studio Page
    # ------------------------------------------------------------------
    def _build_kernels_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        ctrl_group = Adw.PreferencesGroup(title="Kernel Backup & Restore")
        self.kern_dest_row = Adw.ActionRow(
            title="Backup Destination Folder",
            subtitle=f"{SYSTEM_BACKUP_DIR}/kernels (default)",
        )
        btn_choose_kern_dir = Gtk.Button(label="Choose Folder...", valign=Gtk.Align.CENTER)
        btn_choose_kern_dir.connect("clicked", lambda *_: self._pick_backup_folder())
        btn_reset_kern_dir = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        btn_reset_kern_dir.connect("clicked", lambda *_: self._reset_backup_folder())
        self.kern_dest_row.add_suffix(btn_choose_kern_dir)
        self.kern_dest_row.add_suffix(btn_reset_kern_dir)
        ctrl_group.add(self.kern_dest_row)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        btn_row.set_margin_top(6)
        btn_row.set_margin_bottom(6)

        b_bk = Gtk.Button(label="Backup Running Kernel")
        b_bk.add_css_class("suggested-action")
        b_bk.connect("clicked", lambda *_: self._trigger_kernel_backup(None))

        b_rk = Gtk.Button(label="Restore Kernel from Archive...")
        b_rk.connect("clicked", lambda *_: self._pick_archive_and_restore("kernel"))

        btn_row.append(b_bk)
        btn_row.append(b_rk)
        ctrl_group.add(btn_row)
        page.add(ctrl_group)

        self.kern_list_group = Adw.PreferencesGroup(title="Installed Kernels")
        self.kern_list_rows: list[Gtk.Widget] = []
        page.add(self.kern_list_group)

        self.kern_backups_group = Adw.PreferencesGroup(title="Available Kernel Backups")
        self.kern_backup_rows: list[Gtk.Widget] = []
        page.add(self.kern_backups_group)

        self.kern_grub_group = Adw.PreferencesGroup(title="GRUB Bootloader Settings (/etc/default/grub)")
        self.kern_grub_rows: list[Gtk.Widget] = []
        page.add(self.kern_grub_group)

        return page

    def _load_kernels(self) -> None:
        extra = [self.custom_backup_dir] if self.custom_backup_dir else None

        def work() -> object:
            return (
                list_installed_kernels(),
                [b for b in list_all_backups(extra_roots=extra) if b.kind == "kernel"],
                get_grub_settings(),
            )

        def done(res: object) -> None:
            kernels, backups, grub = res  # type: ignore[misc]
            self._clear_group(self.kern_list_group, self.kern_list_rows)
            self._clear_group(self.kern_backups_group, self.kern_backup_rows)
            self._clear_group(self.kern_grub_group, self.kern_grub_rows)

            for k in kernels:
                badges = []
                if k.is_running:
                    badges.append("RUNNING")
                if k.is_held:
                    badges.append("PINNED")
                badge_str = f"  [{', '.join(badges)}]" if badges else ""
                sub = f"Modules: {k.modules_size_mb} MB • vmlinuz: {'Yes' if k.has_vmlinuz else 'No'} • initrd: {'Yes' if k.has_initrd else 'No'}"
                row = Adw.ActionRow(title=f"{k.version}{badge_str}", subtitle=sub)

                btn_bk = Gtk.Button(label="Backup", valign=Gtk.Align.CENTER)
                btn_bk.connect("clicked", lambda _b, v=k.version: self._trigger_kernel_backup(v))
                row.add_suffix(btn_bk)

                hold_lbl = "Unpin" if k.is_held else "Pin"
                btn_hold = Gtk.Button(label=hold_lbl, valign=Gtk.Align.CENTER)
                btn_hold.connect("clicked", lambda _b, v=k.version, h=k.is_held: self._toggle_hold_kernel(v, not h))
                row.add_suffix(btn_hold)

                if not k.is_running:
                    btn_rm = Gtk.Button(label="Remove", valign=Gtk.Align.CENTER)
                    btn_rm.add_css_class("destructive-action")
                    btn_rm.connect("clicked", lambda _b, v=k.version: self._confirm_remove_kernel(v))
                    row.add_suffix(btn_rm)

                self.kern_list_group.add(row)
                self.kern_list_rows.append(row)

            if not backups:
                r = Adw.ActionRow(title="No kernel backups yet", subtitle="Click 'Backup Running Kernel' above to create one.")
                self.kern_backups_group.add(r)
                self.kern_backup_rows.append(r)
            else:
                for b in backups:
                    r = Adw.ActionRow(title=b.name, subtitle=f"{b.modified} • {b.size_mb} MB")
                    btn_insp = Gtk.Button(label="Inspect", valign=Gtk.Align.CENTER)
                    btn_insp.connect("clicked", lambda _b, p=b.path: self._inspect_archive(p, "kernel"))
                    btn_rest = Gtk.Button(label="Restore", valign=Gtk.Align.CENTER)
                    btn_rest.add_css_class("destructive-action")
                    btn_rest.connect("clicked", lambda _b, p=b.path: self._confirm_restore_kernel(p))
                    r.add_suffix(btn_insp)
                    r.add_suffix(btn_rest)
                    self.kern_backups_group.add(r)
                    self.kern_backup_rows.append(r)

            for gk, gv in grub.items():
                r = Adw.ActionRow(title=gk, subtitle=gv)
                r.add_css_class("property")
                self.kern_grub_group.add(r)
                self.kern_grub_rows.append(r)

        self._run_async(work, done)

    def _trigger_kernel_backup(self, version: str | None) -> None:
        self.show_toast(f"Backing up kernel {version or 'running'}...")
        args = ["backup-kernel"]
        if self.custom_backup_dir:
            args.extend(["--dest", str(self.custom_backup_dir)])
        if version:
            args.extend(["--version", version])

        def work() -> object:
            return run_privileged(args, timeout=600)

        def done(res: object) -> None:
            if res.ok:
                self.show_toast("Kernel backup completed.")
                self._refresh_current_page()
            else:
                self.show_toast(f"Kernel backup failed: {res.stderr.strip() or res.stdout.strip()}")

        self._run_async(work, done)

    def _toggle_hold_kernel(self, version: str, hold: bool) -> None:
        args = ["hold-kernel", version]
        if not hold:
            args.append("--unhold")

        def work() -> object:
            return run_privileged(args, timeout=60)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _confirm_remove_kernel(self, version: str) -> None:
        self._confirm_dialog(
            f"Remove Kernel {version}?",
            f"This will purge the packages for kernel {version} and update GRUB.",
            "Remove Kernel",
            destructive=True,
            on_confirm=lambda: self._execute_remove_kernel(version),
        )

    def _execute_remove_kernel(self, version: str) -> None:
        self.show_toast(f"Removing kernel {version}...")

        def work() -> object:
            return run_privileged(["remove-kernel", version], timeout=300)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _confirm_restore_kernel(self, archive_path: Path) -> None:
        self._confirm_dialog(
            "Restore Kernel?",
            f"This will restore kernel image, modules, and initramfs from:\n{archive_path.name}\nand run update-grub.",
            "Restore Kernel",
            destructive=True,
            on_confirm=lambda: self._execute_restore_kernel(archive_path),
        )

    def _execute_restore_kernel(self, archive_path: Path) -> None:
        self.show_toast("Restoring kernel and updating GRUB...")

        def work() -> object:
            return run_privileged(["restore-kernel", str(archive_path)], timeout=600)

        def done(res: object) -> None:
            if res.ok:
                self.show_toast("Kernel restored and GRUB updated!")
                self._refresh_current_page()
            else:
                self.show_toast(f"Kernel restore failed: {res.stderr.strip() or res.stdout.strip()}")

        self._run_async(work, done)

    # ------------------------------------------------------------------
    # 4. System Studio Page
    # ------------------------------------------------------------------
    def _build_system_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()

        snap_group = Adw.PreferencesGroup(title="System Configuration Snapshots", description="Backs up /etc/fstab, GRUB, Netplan, APT sources, and package lists")
        btn_snap = Gtk.Button(label="Create System Config Snapshot", halign=Gtk.Align.START)
        btn_snap.add_css_class("suggested-action")
        btn_snap.connect("clicked", lambda *_: self._trigger_sysconfig_backup())
        snap_group.add(btn_snap)
        page.add(snap_group)

        self.sys_backups_group = Adw.PreferencesGroup(title="Available Config Snapshots")
        self.sys_backup_rows: list[Gtk.Widget] = []
        page.add(self.sys_backups_group)

        self.sys_maint_group = Adw.PreferencesGroup(title="Disk & Package Maintenance")
        self.sys_maint_rows: list[Gtk.Widget] = []
        page.add(self.sys_maint_group)

        self.sys_svc_group = Adw.PreferencesGroup(title="Systemd Services")
        self.sys_svc_rows: list[Gtk.Widget] = []
        page.add(self.sys_svc_group)

        return page

    def _load_system(self) -> None:
        extra = [self.custom_backup_dir] if self.custom_backup_dir else None

        def work() -> object:
            return (
                [b for b in list_all_backups(extra_roots=extra) if b.kind == "sysconfig"],
                get_maintenance_stats(),
                list_systemd_services(limit=80),
            )

        def done(res: object) -> None:
            backups, stats, services = res  # type: ignore[misc]
            self._clear_group(self.sys_backups_group, self.sys_backup_rows)
            self._clear_group(self.sys_maint_group, self.sys_maint_rows)
            self._clear_group(self.sys_svc_group, self.sys_svc_rows)

            if not backups:
                r = Adw.ActionRow(title="No system config snapshots yet")
                self.sys_backups_group.add(r)
                self.sys_backup_rows.append(r)
            else:
                for b in backups:
                    r = Adw.ActionRow(title=b.name, subtitle=f"{b.modified} • {b.size_mb} MB")
                    btn_rest = Gtk.Button(label="Restore", valign=Gtk.Align.CENTER)
                    btn_rest.add_css_class("destructive-action")
                    btn_rest.connect("clicked", lambda _b, p=b.path: self._confirm_restore_sysconfig(p))
                    r.add_suffix(btn_rest)
                    self.sys_backups_group.add(r)
                    self.sys_backup_rows.append(r)

            r_cache = Adw.ActionRow(title="APT Package Cache", subtitle=stats["apt_cache_mb"])
            r_jour = Adw.ActionRow(title="Systemd Journal Usage", subtitle=stats["journal_usage"])
            r_auto = Adw.ActionRow(title="Autoremovable Packages", subtitle=stats["autoremovable_packages"])
            btn_clean = Gtk.Button(label="Clean APT Cache & Old Logs", valign=Gtk.Align.CENTER)
            btn_clean.connect("clicked", lambda *_: self._run_cleanup())
            r_cache.add_suffix(btn_clean)

            for r in (r_cache, r_jour, r_auto):
                self.sys_maint_group.add(r)
                self.sys_maint_rows.append(r)

            svc_exp = Adw.ExpanderRow(title=f"Systemd Services ({len(services)})", subtitle="Expand to restart or inspect services")
            for s in services:
                sr = Adw.ActionRow(title=f"{s.unit} [{s.active}/{s.sub}]", subtitle=s.description)
                btn_rst = Gtk.Button(label="Restart", valign=Gtk.Align.CENTER)
                btn_rst.connect("clicked", lambda _b, u=s.unit: self._service_action(u, "restart"))
                sr.add_suffix(btn_rst)
                svc_exp.add_row(sr)
            self.sys_svc_group.add(svc_exp)
            self.sys_svc_rows.append(svc_exp)

        self._run_async(work, done)

    def _trigger_sysconfig_backup(self) -> None:
        self.show_toast("Creating system config snapshot...")
        args = ["backup-sysconfig"]
        if self.custom_backup_dir:
            args.extend(["--dest", str(self.custom_backup_dir)])

        def work() -> object:
            return run_privileged(args, timeout=120)

        def done(res: object) -> None:
            if res.ok:
                self.show_toast("System config snapshot created.")
                self._refresh_current_page()
            else:
                self.show_toast(f"Snapshot failed: {res.stderr.strip() or res.stdout.strip()}")

        self._run_async(work, done)

    def _confirm_restore_sysconfig(self, archive_path: Path) -> None:
        self._confirm_dialog(
            "Restore System Config?",
            f"This will overwrite /etc/fstab, GRUB, Netplan, and APT sources from:\n{archive_path.name}",
            "Restore Config",
            destructive=True,
            on_confirm=lambda: self._execute_restore_sysconfig(archive_path),
        )

    def _execute_restore_sysconfig(self, archive_path: Path) -> None:
        def work() -> object:
            return run_privileged(["restore-sysconfig", str(archive_path)], timeout=120)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _run_cleanup(self) -> None:
        self.show_toast("Cleaning APT cache and vacuuming journal...")

        def work() -> object:
            return run_privileged(["cleanup", "--clean-apt", "--vacuum-journal"], timeout=120)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    def _service_action(self, unit: str, action: str) -> None:
        def work() -> object:
            return run_privileged(["service-control", unit, action], timeout=30)

        def done(res: object) -> None:
            self.show_toast(res.stdout.strip() or res.stderr.strip())
            self._refresh_current_page()

        self._run_async(work, done)

    # ------------------------------------------------------------------
    # 5. Diagnostics & Logs Page
    # ------------------------------------------------------------------
    def _build_logs_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        lbl1 = Gtk.Label(label="Kernel Ring Buffer (dmesg warnings & errors)", xalign=0)
        lbl1.add_css_class("heading")
        box.append(lbl1)

        self.dmesg_view = Gtk.TextView(editable=False, monospace=True)
        sw1 = Gtk.ScrolledWindow(vexpand=True)
        sw1.set_child(self.dmesg_view)
        box.append(sw1)

        lbl2 = Gtk.Label(label="System Journal Errors (current boot)", xalign=0)
        lbl2.add_css_class("heading")
        box.append(lbl2)

        self.journal_view = Gtk.TextView(editable=False, monospace=True)
        sw2 = Gtk.ScrolledWindow(vexpand=True)
        sw2.set_child(self.journal_view)
        box.append(sw2)

        return box

    def _load_logs(self) -> None:
        def work() -> object:
            return get_dmesg_logs(), get_journal_errors()

        def done(res: object) -> None:
            dmesg_txt, journal_txt = res  # type: ignore[misc]
            self.dmesg_view.get_buffer().set_text(dmesg_txt)
            self.journal_view.get_buffer().set_text(journal_txt)

        self._run_async(work, done)

    # ------------------------------------------------------------------
    # Archive Inspection & File Picker Helpers
    # ------------------------------------------------------------------
    def _inspect_archive(self, archive_path: Path, kind: str) -> None:
        try:
            data = inspect_driver_backup(archive_path) if kind == "drivers" else inspect_kernel_backup(archive_path)
            summary = json.dumps(
                {k: v for k, v in data.items() if k not in ("loaded_modules", "driver_packages")},
                indent=2,
            )
            if "driver_packages" in data:
                summary += f"\n\nDriver packages backed up: {len(data['driver_packages'])}"
            if "loaded_modules" in data:
                summary += f"\nLoaded modules recorded: {len(data['loaded_modules'])}"
        except Exception as exc:
            summary = f"Failed to read manifest: {exc}"

        dlg = Adw.AlertDialog.new(archive_path.name, summary)
        dlg.add_response("close", "Close")
        dlg.present(self)

    def _pick_backup_folder(self) -> None:
        dialog = Gtk.FileDialog(title="Select Backup Destination Folder")

        def on_selected(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                folder = dlg.select_folder_finish(res)
                if folder and folder.get_path():
                    self.custom_backup_dir = Path(folder.get_path())
                    self.drv_dest_row.set_subtitle(f"{self.custom_backup_dir}/drivers")
                    self.kern_dest_row.set_subtitle(f"{self.custom_backup_dir}/kernels")
                    self.show_toast(f"Backup folder set to: {self.custom_backup_dir}")
                    self._refresh_current_page()
            except GLib.Error:
                pass

        dialog.select_folder(self, None, on_selected)

    def _reset_backup_folder(self) -> None:
        self.custom_backup_dir = None
        self.drv_dest_row.set_subtitle(f"{SYSTEM_BACKUP_DIR}/drivers (default)")
        self.kern_dest_row.set_subtitle(f"{SYSTEM_BACKUP_DIR}/kernels (default)")
        self.show_toast("Backup folder reset to default.")
        self._refresh_current_page()

    def _pick_archive_and_restore(self, kind: str) -> None:
        dialog = Gtk.FileDialog(title=f"Select {kind.title()} Backup Archive (.tar.gz)")
        flt = Gtk.FileFilter()
        flt.set_name("Linux Studio Backups (*.tar.gz)")
        flt.add_pattern("*.tar.gz")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)

        def on_selected(dlg: Gtk.FileDialog, res: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.open_finish(res)
                if gfile:
                    path = Path(gfile.get_path())
                    if kind == "drivers":
                        self._confirm_restore_drivers(path)
                    else:
                        self._confirm_restore_kernel(path)
            except GLib.Error:
                pass

        dialog.open(self, None, on_selected)


class LinuxStudioApp(Adw.Application):
    """Main Adwaita Application."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = LinuxStudioWindow(self)
        win.present()


def launch_gui() -> int:
    app = LinuxStudioApp()
    return app.run(None)
