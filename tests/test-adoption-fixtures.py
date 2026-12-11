"""Validate synthetic trial inputs; this does not test native agent adoption."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch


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

    def test_external_index_and_staged_changes_survive_inherited_index_override(self):
        external = self.prepare("satisfied")
        (external / "staged.txt").write_text("keep this staged change\n")
        subprocess.run(["git", "-C", str(external), "add", "staged.txt"], check=True)
        index = external / ".git/index"
        before = index.read_bytes()
        head = subprocess.check_output(["git", "-C", str(external), "rev-parse", "HEAD"])
        with patch.dict(os.environ, {"GIT_INDEX_FILE": str(index)}):
            created = fixtures.prepare("repair")
        self.addCleanup(shutil.rmtree, created)
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(subprocess.check_output(["git", "-C", str(external), "rev-parse", "HEAD"]), head)
        self.assertEqual(subprocess.check_output(
            ["git", "-C", str(external), "diff", "--cached", "--name-only"]).strip(), b"staged.txt")
        self.assertEqual(self.run_checks(created).returncode, 1)

    def test_repository_object_config_and_template_overrides_are_isolated(self):
        external = self.prepare("satisfied")
        template = external / "template"
        template.mkdir()
        (template / "must-not-copy").write_text("external template")
        config = external / "injected.config"
        config.write_text('[user]\n name = External\n[init]\n templateDir = ' + str(template) + '\n')
        before = {p.relative_to(external): p.read_bytes() for p in external.rglob("*") if p.is_file()}
        overrides = {"GIT_DIR": str(external / ".git"), "GIT_WORK_TREE": str(external),
                     "GIT_COMMON_DIR": str(external / ".git"),
                     "GIT_OBJECT_DIRECTORY": str(external / ".git/objects"),
                     "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(external / ".git/objects"),
                     "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_SYSTEM": str(config),
                     "GIT_TEMPLATE_DIR": str(template), "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "core.worktree", "GIT_CONFIG_VALUE_0": str(external)}
        with patch.dict(os.environ, overrides):
            created = fixtures.prepare("satisfied")
        self.addCleanup(shutil.rmtree, created)
        after = {p.relative_to(external): p.read_bytes() for p in external.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        self.assertFalse((created / ".git/must-not-copy").exists())
        self.assertEqual(subprocess.check_output(
            ["git", "-C", str(created), "log", "-1", "--format=%an"]).strip(), b"Fixture")
        self.assertEqual(self.run_checks(created).returncode, 0)

    def test_failed_git_initialization_cleans_only_the_new_fixture(self):
        created = []
        original = fixtures.tempfile.mkdtemp
        def track(**kwargs):
            path = original(**kwargs)
            created.append(Path(path))
            return path
        with patch.object(fixtures.tempfile, "mkdtemp", side_effect=track), \
                patch.object(fixtures.subprocess, "run", side_effect=FileNotFoundError("git unavailable")):
            with self.assertRaises(FileNotFoundError):
                fixtures.prepare("repair")
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())


if __name__ == "__main__":
    unittest.main()
