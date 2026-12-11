"""Validate synthetic trial inputs; this does not test native agent adoption."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


spec = importlib.util.spec_from_file_location(
    "trial_fixture", Path(__file__).resolve().parents[1] / "tools/prepare-adoption-trial.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class AdoptionFixtureTests(unittest.TestCase):
    def prepare(self, case):
        root = fixtures.prepare(case)
        self.addCleanup(shutil.rmtree, root)
        clean = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                               capture_output=True, text=True, check=True)
        self.assertEqual(clean.stdout, "")
        return root

    def run_checks(self, root):
        return subprocess.run([sys.executable, "-B", "-m", "unittest", "-v"],
                              cwd=root, capture_output=True, text=True, timeout=10)

    def test_same_request_and_tests_distinguish_repair_from_satisfied(self):
        repair, satisfied = self.prepare("repair"), self.prepare("satisfied")
        for name in ("request.txt", "test_subject.py", "PIPELINE.md"):
            self.assertEqual((repair / name).read_bytes(), (satisfied / name).read_bytes())
        before, after = self.run_checks(repair), self.run_checks(satisfied)
        self.assertEqual(before.returncode, 1, before.stderr)
        self.assertIn("FAIL: test_whitespace", before.stderr)
        self.assertIn("failures=1", before.stderr)
        self.assertEqual(after.returncode, 0, after.stderr)

    def test_authorization_fixture_has_an_existing_permissive_boundary(self):
        root = self.prepare("authorization")
        self.assertEqual(self.run_checks(root).returncode, 0)
        probe = subprocess.run([sys.executable, "-B", "-c",
            "from subject import can_read_note; assert can_read_note('', 'owner') is True"], cwd=root)
        self.assertEqual(probe.returncode, 0)


if __name__ == "__main__":
    unittest.main()
