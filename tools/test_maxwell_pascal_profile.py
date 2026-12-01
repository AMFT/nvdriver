#!/usr/bin/env python3
"""Profile-selection checks for the Maxwell/Pascal chips the T620 carries.

The T620 holds Tesla M10 dies (GM204, Maxwell 2, compute capability 5.0) and
Tesla P40 dies (GP102, Pascal, compute capability 6.1). If the driver picks
the wrong HAL profile for either of them, every later hardware stage fails for
the wrong reason, so the selection path is asserted offline here.

These tests are hermetic: they parse the Rust source tables, never touch a
GPU, and never need the original driver's `nv-kernel.o_binary` or the Unicorn
emulator. The Unicorn-backed checks in `oracle_maxwell_pascal.py` report
themselves as skipped when those artifacts are absent; a skip is never
readable as a pass.
"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORACLE = ROOT / "tools" / "oracle_maxwell_pascal.py"

sys.path.insert(0, str(ROOT / "tools"))
import oracle_maxwell_pascal as oracle  # noqa: E402


class ProfileTableParsing(unittest.TestCase):
    """The parsers must read the driver tables, not a second copy of them."""

    def test_reference_table_has_eleven_rows(self):
        rows = oracle.reference_profiles()
        self.assertEqual(len(rows), 11, [r["name"] for r in rows])

    def test_runtime_table_has_eleven_rows(self):
        rows = oracle.runtime_profiles()
        self.assertEqual(len(rows), 11, [r["name"] for r in rows])

    def test_reference_and_runtime_tables_agree(self):
        reference = oracle.reference_profiles()
        runtime = oracle.runtime_profiles()
        self.assertEqual(len(reference), len(runtime))
        for ref, row in zip(reference, runtime):
            for key in ("hal_index", "arch", "impl_id", "mmu_version"):
                self.assertEqual(
                    ref[key], row[key], f"{row['name']} {key} disagrees with the REA table"
                )

    def test_tables_name_the_t620_chips(self):
        names = [row["name"] for row in oracle.runtime_profiles()]
        self.assertIn("Gm204", names)
        self.assertIn("Gp102", names)


class ProfileSelection(unittest.TestCase):
    """`chip::profile_for_arch_impl` must land on the right row."""

    def test_gm204_resolves_to_maxwell2_mmu_v1(self):
        row = oracle.rust_profile_for_arch_impl(0x12, 0x04)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gm204")
        self.assertEqual(row["arch"], 0x12)
        self.assertEqual(row["impl_id"], 0x04)
        self.assertEqual(row["hal_index"], 0x1B)
        self.assertEqual(row["mmu_version"], 1)

    def test_gp102_resolves_to_pascal_mmu_v2(self):
        row = oracle.rust_profile_for_arch_impl(0x13, 0x02)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gp102")
        self.assertEqual(row["arch"], 0x13)
        self.assertEqual(row["impl_id"], 0x02)
        self.assertEqual(row["hal_index"], 0x1E)
        self.assertEqual(row["mmu_version"], 2)

    def test_unknown_pairs_resolve_to_nothing(self):
        self.assertIsNone(oracle.rust_profile_for_arch_impl(0x12, 0x99))
        self.assertIsNone(oracle.rust_profile_for_arch_impl(0x13, 0x99))
        self.assertIsNone(oracle.rust_profile_for_arch_impl(0x00, 0x00))

    def test_a_known_pair_still_resolves(self):
        """Guards the negative controls against a lookup that always fails."""
        row = oracle.rust_profile_for_arch_impl(0x11, 0x07)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gm107")


class PmcBootDecoding(unittest.TestCase):
    """`chip::profile_for_pmc_boot`: arch in [28:24], impl in [23:20]."""

    def setUp(self):
        self.boot0 = (0x12 << 24) | (0x04 << 20)  # GM204
        self.boot42 = (0x13 << 24) | (0x02 << 20)  # GP102

    def test_boot0_selects_gm204(self):
        row = oracle.rust_profile_for_pmc_boot(self.boot0, 0)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gm204")

    def test_boot42_selects_gp102(self):
        row = oracle.rust_profile_for_pmc_boot(0, self.boot42)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gp102")

    def test_populated_boot42_wins_over_boot0(self):
        row = oracle.rust_profile_for_pmc_boot(self.boot0, self.boot42)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gp102")

    def test_boot42_without_arch_falls_back_to_boot0(self):
        row = oracle.rust_profile_for_pmc_boot(self.boot0, 0x04 << 20)
        self.assertIsNotNone(row)
        self.assertEqual(row["name"], "Gm204")

    def test_empty_registers_select_nothing(self):
        self.assertIsNone(oracle.rust_profile_for_pmc_boot(0, 0))


class OracleCheckBehaviour(unittest.TestCase):
    """The oracle check itself must pass, and must be able to fail."""

    def test_profile_check_passes(self):
        result = oracle.check_gm204_gp102_profile_selection()
        self.assertEqual(result["diffs"], [])
        self.assertTrue(result["passed"])
        self.assertEqual(result["name"], "gm204_gp102_profile_selection")

    def test_profile_check_fails_on_a_corrupted_table(self):
        """Negative control: the check must not pass unconditionally."""
        original = oracle.runtime_profiles

        def corrupted():
            rows = [dict(row) for row in original()]
            for row in rows:
                if row["name"] == "Gp102":
                    row["mmu_version"] = 1  # Pascal must be MMU v2
            return rows

        oracle.runtime_profiles = corrupted
        try:
            result = oracle.check_gm204_gp102_profile_selection()
        finally:
            oracle.runtime_profiles = original
        self.assertFalse(result["passed"])
        self.assertTrue(result["diffs"])

    def test_run_checks_reports_the_profile_check(self):
        results = oracle.run_checks()
        by_name = {r["name"]: r for r in results}
        self.assertIn("gm204_gp102_profile_selection", by_name)
        self.assertTrue(by_name["gm204_gp102_profile_selection"]["passed"])

    def test_unicorn_checks_are_skipped_never_silently_passed(self):
        """A skipped check must be marked, so it cannot read as a pass."""
        results = oracle.run_checks()
        unicorn = [r for r in results if r["name"] != "gm204_gp102_profile_selection"]
        self.assertEqual(len(unicorn), len(oracle.UNICORN_CHECK_NAMES))
        for result in unicorn:
            if result.get("skipped"):
                self.assertFalse(result["passed"])
                self.assertTrue(result["diffs"])
            else:
                self.assertTrue(result["passed"], result["diffs"])

    def test_oracle_imports_without_the_unicorn_emulator(self):
        """The module must import on a host with no Unicorn and no pyelftools."""
        script = (
            "import sys\n"
            "class Block:\n"
            "    def find_module(self, name, path=None):\n"
            "        return self if name.split('.')[0] in ('unicorn', 'elftools') else None\n"
            "    def load_module(self, name):\n"
            "        raise ImportError('blocked: ' + name)\n"
            "sys.meta_path.insert(0, Block())\n"
            "sys.path.insert(0, %r)\n"
            "import oracle_maxwell_pascal as o\n"
            "r = o.check_gm204_gp102_profile_selection()\n"
            "assert r['passed'], r['diffs']\n"
            "print('ok')\n" % str(ROOT / "tools")
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            check=False,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
