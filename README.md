# Linux Studio

**Linux Studio** is a modern **GTK4 + Libadwaita** system utility and CLI for Ubuntu that brings together driver backup/restore, Windows Device Manager-style missing driver detection, kernel backup/restore/pinning, system configuration snapshots, systemd service management, disk cleanup, and kernel/journal diagnostics in one Debian-packaged app.

---

## Features

### 1. Dashboard & Hardware Overview
- Displays OS release, running kernel, architecture, CPU model/cores, memory usage, root disk usage, and uptime.
- Lists PCI (`lspci`) and USB (`lsusb`) hardware devices.
- One-click **Quick Backup Actions** for Drivers, Running Kernel, and System Config.

### 2. Driver Studio & Device Manager
- **Missing & Unbound Driver Detection**: Scans PCI (`lspci -nnk`) and USB (`/sys/bus/usb/devices`) hardware to flag devices with `Missing Driver` or `Module Available (Unloaded)` (with one-click `modprobe` loading), plus `ubuntu-drivers devices` recommendations with one-click package installation.
- **Driver Backup**: Creates a compressed `.tar.gz` archive containing `manifest.json`, `/etc/modprobe.d/`, `/etc/modules-load.d/`, `/etc/udev/rules.d/`, `/etc/X11/`, out-of-tree modules (`/lib/modules/<kver>/updates|extra|dkms`), DKMS trees (`/var/lib/dkms`, `/usr/src/*`), and optionally `.deb` driver packages.
- **Driver Restore**: Automatically creates a pre-restore safety backup, extracts allowlisted paths with path-traversal protection, and runs `depmod -a`, `dkms autoinstall`, and `update-initramfs -u`.

### 3. Kernel Studio
- Lists all installed kernels with `RUNNING` and `PINNED` badges, `/boot` image/initrd status, and module size.
- **Backup & Restore Kernel**: Archives `/boot/vmlinuz-*`, `initrd.img-*`, `config-*`, `System.map-*`, `/lib/modules/<ver>`, and GRUB configs, and restores with `depmod`, `update-initramfs`, and `update-grub`.
- **Pin / Unpin & Safe Removal**: Uses `apt-mark hold`/`unhold` to protect a known-good kernel, and safely purges unused kernels (blocking removal of the currently running kernel).
- **GRUB Settings**: Inspects `/etc/default/grub`.

### 4. System Studio
- **System Configuration Snapshots**: Backs up and restores `/etc/fstab`, `/etc/hosts`, `/etc/hostname`, `/etc/default/grub`, `/etc/netplan/`, `/etc/apt/sources.list*`, plus `dpkg --get-selections` and `apt-mark showmanual`.
- **Disk & Package Maintenance**: Shows APT cache size, systemd journal usage, and autoremovable package count, with one-click cleanup.
- **Systemd Services**: Inspect and restart systemd service units.

### 5. Diagnostics & Logs
- Live viewer for kernel ring buffer (`dmesg`) warnings/errors and current-boot `journalctl` errors.

---

## Installation (Debian Package)

Download `linux-studio_1.0.0_all.deb` from Releases (or build it from source) and install:

```bash
sudo apt install ./linux-studio_1.0.0_all.deb
```

Once installed:
- Launch **Linux Studio** from the Ubuntu application menu (or run `linux-studio`).
- **Ubuntu App Center**: Includes AppStream MetaInfo (`org.linuxstudio.App.metainfo.xml`) and `postrm` scripts so it can be uninstalled cleanly from **Ubuntu App Center → Manage**.

---

## CLI Usage

```bash
linux-studio info               # System, kernel & hardware summary
linux-studio detect-drivers     # Device Manager-style missing/available driver scan
linux-studio list-drivers       # Loaded kernel modules & driver packages
linux-studio list-kernels       # Installed kernels (running / pinned)
linux-studio list-backups       # All driver, kernel, and sysconfig backups
linux-studio backup-drivers     # Create a driver backup archive
linux-studio backup-kernel      # Create a kernel backup archive
linux-studio inspect-backup <archive.tar.gz>
```

Privileged restore operations in the GUI elevate automatically via **PolicyKit (`pkexec`)** using `linux-studio-helper`.

---

## Building the `.deb` from Source

```bash
./build_deb.sh
```

This packages `linux_studio/`, the desktop entry, SVG icon, PolicyKit policy, and AppStream MetaInfo into `linux-studio_1.0.0_all.deb`.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
