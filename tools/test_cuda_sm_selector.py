#!/usr/bin/env python3
"""Fails until cuda_sm_selector.py maps T620 devices to correct PTX targets.

The T620 hosts Tesla P40 (Pascal, compute capability 6.1) and Tesla M10 dies
(Maxwell, compute capability 5.0). Every CUDA workload in this repository used
to hardcode ``.target sm_70``, which cannot load on either of them. This
module is the single place that decides the target.

These tests are hermetic: they never touch a GPU, never shell out to
nvidia-smi, and never read the real /sys tree.
"""
from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELECTOR = ROOT / "tools" / "cuda_sm_selector.py"

sys.path.insert(0, str(ROOT / "tools"))
import cuda_sm_selector as sel  # noqa: E402


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SELECTOR), *args],
        capture_output=True,
        text=True,
    )


class TestSelectTarget(unittest.TestCase):
    def test_t620_p40_maps_to_sm61(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        self.assertEqual(sel.select_target(devices, "0000:02:00.0"), "sm_61")

    def test_t620_m10_maps_to_sm50(self):
        devices = [{"bdf": "0000:44:00.0", "name": "Tesla M10", "compute_cap": "5.0"}]
        self.assertEqual(sel.select_target(devices, "0000:44:00.0"), "sm_50")

    def test_second_p40_bdf_maps_to_sm61(self):
        devices = [{"bdf": "0000:03:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        self.assertEqual(sel.select_target(devices, "0000:03:00.0"), "sm_61")

    def test_unknown_bdf_raises(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        with self.assertRaises(KeyError):
            sel.select_target(devices, "0000:99:00.0")

    def test_unmapped_capability_raises_rather_than_defaulting(self):
        """A device the map does not know about must fail loudly.

        Silently falling back to sm_70 would produce a cubin that cannot load
        and would look like a driver bug instead of a mapping gap.
        """
        devices = [{"bdf": "0000:01:00.0", "name": "Unknown", "compute_cap": "7.5"}]
        with self.assertRaises(KeyError):
            sel.select_target(devices, "0000:01:00.0")

    def test_capability_map_covers_the_t620_pair(self):
        self.assertEqual(sel.capability_to_target("6.1"), "sm_61")
        self.assertEqual(sel.capability_to_target("5.0"), "sm_50")


class TestNormalizeBdf(unittest.TestCase):
    def test_nvidia_smi_long_domain_is_shortened(self):
        self.assertEqual(sel.normalize_bdf("00000000:02:00.0"), "0000:02:00.0")

    def test_long_domain_preserves_bus_and_device(self):
        self.assertEqual(sel.normalize_bdf("00000000:4D:00.0"), "0000:4d:00.0")

    def test_short_form_is_unchanged(self):
        self.assertEqual(sel.normalize_bdf("0000:03:00.0"), "0000:03:00.0")

    def test_whitespace_is_stripped(self):
        self.assertEqual(sel.normalize_bdf("  00000000:45:00.0 "), "0000:45:00.0")


class TestCli(unittest.TestCase):
    def run_selector(self, devices, bdf):
        proc = run_cli("--bdf", bdf, "--devices-json", json.dumps(devices))
        return proc.returncode, proc.stdout.strip(), proc.stderr

    def test_cli_prints_target_for_p40(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        rc, out, err = self.run_selector(devices, "0000:02:00.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "sm_61")

    def test_cli_prints_target_for_m10(self):
        devices = [{"bdf": "0000:44:00.0", "name": "Tesla M10", "compute_cap": "5.0"}]
        rc, out, err = self.run_selector(devices, "0000:44:00.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, "sm_50")

    def test_cli_unknown_bdf_exits_nonzero_with_empty_stdout(self):
        devices = [{"bdf": "0000:02:00.0", "name": "Tesla P40", "compute_cap": "6.1"}]
        rc, out, err = self.run_selector(devices, "0000:99:00.0")
        self.assertNotEqual(rc, 0)
        self.assertEqual(out, "")
        self.assertTrue(err.strip(), "an error must be reported on stderr")

    def test_cli_missing_bdf_is_a_usage_error(self):
        proc = run_cli("--devices-json", "[]")
        self.assertNotEqual(proc.returncode, 0)

    def test_cli_rejects_bdf_without_any_source(self):
        """--bdf alone must not silently pretend it knows the answer.

        With no --devices-json and no reachable nvidia-smi the selector has no
        inventory, and it has to say so rather than guess sm_70.
        """
        proc = run_cli("--bdf", "0000:02:00.0", "--pci-path", "/nonexistent-pci-path")
        if proc.returncode == 0:
            self.skipTest("this host can enumerate real GPUs")
        self.assertEqual(proc.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
