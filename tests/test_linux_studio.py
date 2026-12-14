"""Unit and integration tests for Linux Studio."""

from __future__ import annotations

import tarfile
import tempfile
import unittest
from pathlib import Path

from linux_studio.drivers import (
    _is_safe_tar_member,
    _parse_lspci_nnk,
    backup_drivers,
    detect_hardware_driver_status,
    inspect_driver_backup,
    list_loaded_modules,
)
from linux_studio.kernels import _is_safe_kernel_member, get_grub_settings, list_installed_kernels
from linux_studio.sysinfo import get_system_overview
from linux_studio.system_tools import backup_system_config


SAMPLE_LSPCI = """00:00.0 Host bridge [0600]: Intel Corporation Device [8086:4660] (rev 02)
\tSubsystem: Device [1028:0b1a]
01:00.0 VGA compatible controller [0300]: NVIDIA Corporation GA107M [10de:25a2] (rev a1)
\tSubsystem: Device [1028:0b1a]
\tKernel modules: nvidiafb, nouveau
02:00.0 Network controller [0280]: Realtek Semiconductor Co., Ltd. Device [10ec:b852]
\tSubsystem: Device [10ec:b852]
03:00.0 Non-Volatile memory controller [0108]: Samsung Electronics Co Ltd NVMe SSD [144d:a80a]
\tKernel driver in use: nvme
\tKernel modules: nvme
"""


class TestLinuxStudio(unittest.TestCase):
    def test_parse_lspci_missing_and_unloaded_drivers(self) -> None:
        devs = _parse_lspci_nnk(SAMPLE_LSPCI)
        self.assertEqual(len(devs), 4)
        by_slot = {d.slot: d for d in devs}

        self.assertEqual(by_slot["00:00.0"].status, "Bridge/System")
        self.assertEqual(by_slot["01:00.0"].status, "Module Available (Unloaded)")
        self.assertEqual(by_slot["01:00.0"].available_modules, ["nvidiafb", "nouveau"])
        self.assertEqual(by_slot["02:00.0"].status, "Missing Driver")
        self.assertEqual(by_slot["03:00.0"].status, "OK")
        self.assertEqual(by_slot["03:00.0"].driver_in_use, "nvme")

    def test_tar_path_traversal_blocked(self) -> None:
        bad = tarfile.TarInfo("../etc/passwd")
        self.assertFalse(_is_safe_tar_member(bad))
        self.assertFalse(_is_safe_kernel_member(bad, include_grub=True))

        good_drv = tarfile.TarInfo("etc/modprobe.d/blacklist.conf")
        self.assertTrue(_is_safe_tar_member(good_drv))

        good_kern = tarfile.TarInfo("boot/vmlinuz-6.8.0-generic")
        self.assertTrue(_is_safe_kernel_member(good_kern, include_grub=False))

    def test_live_system_discovery(self) -> None:
        ov = get_system_overview()
        self.assertTrue(ov.kernel_release)
        self.assertGreater(ov.cpu_cores, 0)

        mods = list_loaded_modules(enrich_modinfo=False)
        self.assertIsInstance(mods, list)

        hw = detect_hardware_driver_status()
        self.assertIsInstance(hw, list)

        kernels = list_installed_kernels()
        self.assertIsInstance(kernels, list)
        _ = get_grub_settings()

    def test_driver_and_sysconfig_backup_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            drv_archive = backup_drivers(dest_dir=dest, include_debs=False)
            self.assertTrue(drv_archive.exists())
            manifest = inspect_driver_backup(drv_archive)
            self.assertEqual(manifest["type"], "drivers")
            self.assertIn("kernel_release", manifest)

            cfg_archive = backup_system_config(dest_dir=dest)
            self.assertTrue(cfg_archive.exists())


if __name__ == "__main__":
    unittest.main()
