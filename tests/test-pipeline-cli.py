"""Actual CLI behavior, explicit run receipts and no runtime/global mutations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/pipeline/scripts"
CLI = SCRIPTS / "pipeline_cli.py"
sys.path.insert(0, str(SCRIPTS))
import run_state as R
import run_evidence as E


class PipelineCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        (self.root / "PIPELINE.md").write_text("authorized isolated fixture")
        (self.root / "source.py").write_text("fixture input")

    def cli(self, *args, expected=0, root=None):
        r = subprocess.run([sys.executable, str(CLI), *args], cwd=root or self.root,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"}, capture_output=True, text=True)
        self.assertEqual(r.returncode, expected, r.stdout+r.stderr)
        return json.loads(r.stdout)

    def start(self):
        s = self.cli("start", "--review-risk", "low", "--review-reason", "fixture scoped change")
        self.receipt = s["receipt"]
        self.cli("policy-ack", "--receipt", self.receipt, "--revision", s["policy"]["revision"])
        return s

    def check(self, name, command=None, expected=0, coverage="unit-fixture"):
        command = command or "from pathlib import Path; p=Path('counter'); p.write_text(str(int(p.read_text())+1) if p.exists() else '1')"
        return self.cli("check", "--receipt", self.receipt, "--name", name, "--scope", "source.py",
            "--coverage", coverage, "--impact-covered", "--timeout", "10", "--", sys.executable, "-c", command, expected=expected)

    def test_managed_run_is_discoverable_after_finish(self):
        for _ in range(2):
            latest = self.start()
            checked = self.check("audit-fixture", "print('synthetic audit check')")
            self.cli("update", "--receipt", self.receipt, "--stage", "acceptance", "--activity", "testing")
            self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "final", "--json",
                     json.dumps({"gate": "PASS", "checks": [checked["report"]],
                                 "required_checks": ["unit-fixture"]}))
            self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped",
                     "--stop-evidence", "fixture command exited")

        for mode in ((), ("--live",)):
            result = self.cli("scan-projects", "--project", str(self.root), "--limit", "1", *mode)
            project, = result["projects"]
            row, = result["runs"]
            self.assertEqual(project["state_files_found"], 2)
            self.assertTrue(project["state_enumeration_complete"])
            self.assertTrue(project["newest_state_mtime"])
            self.assertEqual(project["candidates_checked"], 1)
            self.assertEqual(project["truncation_reasons"], ["candidate_limit"])
            self.assertEqual(row["run_id"], latest["run_id"])
            self.assertEqual(row["snapshot_status"], "current")
            self.assertEqual(row["run_status"], "completed")
            self.assertEqual(row["checks"]["executed"], 1)
            self.assertEqual(row["adoption"], {"mode": "managed", "current": True,
                                               "caller_acknowledged": True, "stale": False})

    def test_paths_and_status_are_read_only_and_resolve_existing_names(self):
        before = sorted(self.root.iterdir())
        p = self.cli("paths")["paths"]
        self.assertTrue(all(Path(v).is_file() for v in p.values()))
        self.assertEqual(Path(p["developer"]).name, "pipeline-developer.md")
        self.assertEqual(self.cli("status")["active"], False)
        self.assertEqual(before, sorted(self.root.iterdir()))

    def test_reuse_preflight_diagnoses_without_execution_or_writes(self):
        state = self.start()
        command = "print('reuse-fixture')"
        self.check("reuse-original", command)
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob("*") if p.is_file()}
        result = self.cli("reuse-preflight", "--run-id", state["run_id"], "--scope", "source.py",
                          "--coverage", "unit-fixture", "--impact-covered", "--", sys.executable, "-c", command)
        self.assertTrue(result["reusable"])
        self.assertEqual(before, {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                                 for p in self.root.rglob("*") if p.is_file()})
        result = self.cli("reuse-preflight", "--run-id", state["run_id"], "--scope", "source.py",
                          "--coverage", "unit-fixture", "--", sys.executable, "-c", command, expected=1)
        self.assertEqual(result["reason"], "impact_not_confirmed")

    def test_recovery_without_active_and_explicit_old_run_remains_read_only(self):
        before = sorted(self.root.iterdir())
        empty = self.cli("status", "--recovery")["recovery"]
        self.assertIsNone(empty["progress"]["run_id"])
        self.assertFalse(empty["selected_run_active"])
        self.assertEqual(before, sorted(self.root.iterdir()))
        old = self.start()
        self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped", "--stop-evidence", "ended")
        current = self.start()
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}
        result = self.cli("status", "--run-id", old["run_id"], "--recovery")
        self.assertEqual(result["run_id"], old["run_id"])
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["recovery"]["selected_run_active"])
        self.assertTrue(result["active"])
        self.assertNotIn("owner_token", json.dumps(result))
        self.assertNotIn("recovery", self.cli("status"))
        self.assertEqual(self.cli("status", "--recovery")["run_id"], current["run_id"])
        self.assertEqual(before, {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()})

    def test_recovery_pointers_preserve_strict_reuse_and_later_failure_supersedes_pass(self):
        self.start()
        first = self.check("first")
        summary = self.cli("status", "--recovery")["recovery"]
        self.assertIn(first["report"], summary["checks"]["items"])
        self.assertEqual((self.root / "counter").read_text(), "1")
        self.assertTrue(self.check("valid-reuse")["reused"])
        proof = E.read_report(self.root, R.status(self.root)["state"]["run_id"], first["report"], kind="check")["payload"]
        state = R.status(self.root)["state"]
        (self.root / "failed.log").write_text("observed failure")
        E.record_check(self.root, state["run_id"], state["owner_token"], "later-failure",
                       command=proof["command"], scope=proof["scope"], environment=proof["environment"],
                       exit_code=1, log_path="failed.log", coverage=proof["coverage"],
                       started_fingerprint=E.fingerprint(self.root, proof["scope"]))
        self.cli("status", "--recovery")
        rerun = self.check("after-failure")
        self.assertFalse(rerun["reused"])
        self.assertEqual((self.root / "counter").read_text(), "2")

    def test_cli_without_environment_flag_does_not_generate_source_caches(self):
        scripts = self.root / "isolated-skill/scripts"
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        environment = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        result = subprocess.run([sys.executable, str(scripts / "pipeline_cli.py"), "paths"],
                                cwd=self.root, env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(list(scripts.rglob("*.pyc")))
        self.assertFalse(list(scripts.rglob("__pycache__")))

    def test_missing_optional_audit_preserves_start_and_finish_success(self):
        scripts = self.root / "isolated-skill/scripts"
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "run_audit.py"))
        shutil.copy2(SCRIPTS.parent / "SKILL.md", scripts.parent / "SKILL.md")
        shutil.copytree(SCRIPTS.parent / "references", scripts.parent / "references")
        command = [sys.executable, "-B", str(scripts / "pipeline_cli.py")]
        started = subprocess.run([*command, "start", "--review-risk", "low", "--review-reason", "fixture scoped change", "--project", str(self.root)], capture_output=True, text=True)
        state = R.status(self.root)["state"]
        self.assertEqual(state["status"], "running")
        receipt = self.root / f"tmp/pipeline/runs/{state['run_id']}/receipt.json"
        finished = subprocess.run([*command, "finish", "--project", str(self.root), "--receipt", str(receipt),
                                   "--outcome", "aborted", "--stopped", "--stop-evidence", "observed test exit"],
                                  capture_output=True, text=True)
        self.assertEqual(R.status(self.root, state["run_id"])["state"]["status"], "aborted")
        for result, status in ((started, "running"), (finished, "aborted")):
            with self.subTest(status=status):
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output["status"], status)
                self.assertEqual(output["audit"], {"status": "error", "error": "collector_unavailable"})

    def test_start_records_early_stage_without_printing_credentials(self):
        s = self.start()
        receipt = json.loads(Path(self.receipt).read_text())
        self.assertEqual(Path(self.receipt).stat().st_mode & 0o777, 0o600)
        self.assertNotIn("owner_token", json.dumps(s))
        self.assertNotIn(receipt["owner_token"], json.dumps(s))
        self.assertEqual(s["stage"], "execution")
        before = Path(self.receipt).read_bytes()
        self.assertEqual(self.cli("start", "--review-risk", "low", "--review-reason", "fixture scoped change", expected=2)["error"], "ValueError")
        self.assertEqual(Path(self.receipt).read_bytes(), before)

    def test_supervision_automatically_tracks_current_task_at_cli_checkpoints(self):
        start = self.cli("start", "--compact", "--review-risk", "low", "--review-reason", "fixture")
        self.receipt = start["receipt"]
        self.assertEqual(start["supervision"]["feedback_missing"], ["start"])
        self.cli("policy-ack", "--receipt", self.receipt, "--revision", start["policy"]["revision"])
        task = self.cli("task-start", "--receipt", self.receipt, "--task-id", "fixture",
                        "--goal", "Verify supervision", "--accept", "Current evidence is listed",
                        "--review-risk", "low", "--review-reason", "isolated fixture")
        self.assertEqual(task["supervision"]["checkpoint"], "startup")
        feedback = {"milestone": "start", "messages": [
            {"text": "🔵 **[进行中]** 正在运行本地检查。"}]}
        self.cli("report", "--receipt", self.receipt, "--kind", "progress_feedback",
                 "--name", "start", "--json", json.dumps(feedback))
        denied = self.cli("update", "--receipt", self.receipt, "--stage", "verification", expected=2)
        self.assertIn("verification_started", denied["message"])
        self.record_feedback("verification_started", "🔵 **[进行中]** 开始验证。")
        stage = self.cli("update", "--receipt", self.receipt, "--stage", "verification")
        self.assertEqual(stage["supervision"]["feedback_missing"], [])
        self.assertEqual(stage["supervision"]["host_dispatch"], "requires_host_crosscheck")
        check = self.check("unit-supervision", "print('fixture check passed')")
        qa = self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "accepted",
                      "--json", json.dumps({"gate": "PASS", "checks": [check["report"]],
                                            "required_checks": ["unit-fixture"]}))
        self.assertEqual(qa["gate"], "PASS")
        self.assertEqual(qa["supervision"]["checkpoint"], "qa")
        self.assertEqual(qa["supervision"]["feedback_missing"], [])

    def record_feedback(self, milestone, text):
        self.cli("report", "--receipt", self.receipt, "--kind", "progress_feedback",
                 "--name", milestone, "--json", json.dumps({"milestone": milestone, "messages": [{"text": text}]}))

    def test_attempt_names_change_but_stable_semantic_coverage_reuses_real_check(self):
        self.start()
        first = self.check("first")
        second = self.check("followup-r2")
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual((self.root / "counter").read_text(), "1")
        self.assertNotIn("owner_token", json.dumps(second))

    def test_plan_drives_actual_checks_and_qa_from_one_coverage_definition(self):
        self.start()
        plan = {"checks": {"unit": {"argv": [sys.executable, "-c", "print('fixture PASS')"],
                                    "scope": ["source.py"], "coverage": ["unit"]}}}
        ref = self.cli("plan", "--receipt", self.receipt, "--name", "acceptance", "--json", json.dumps(plan))["plan"]
        self.assertIn(ref, self.cli("status", "--recovery")["recovery"]["plans"]["items"])
        missing = self.cli("qa", "--receipt", self.receipt, "--plan", ref, "--name", "before", expected=1)
        self.assertEqual(missing["gate"], "CONCERNS")
        self.assertEqual(missing["missing_checks"], ["unit"])
        executed = self.cli("run", "--receipt", self.receipt, "--plan", ref, "--id", "unit",
                            "--name", "unit-r1", "--impact-covered")
        self.assertEqual(executed["exit_code"], 0)
        repeated = self.cli("run", "--receipt", self.receipt, "--plan", ref, "--id", "unit",
                            "--name", "unit-r2", "--impact-covered")
        self.assertTrue(repeated["reused"])
        accepted = self.cli("qa", "--receipt", self.receipt, "--plan", ref, "--name", "after")
        self.assertEqual(accepted["gate"], "PASS")
        self.assertEqual(accepted["required_checks"], ["unit"])

    def test_preflight_needs_no_run_and_check_uses_real_package_cwd(self):
        (self.root / "package").mkdir()
        result = self.cli("preflight", "--cwd", "package", "--", sys.executable)
        self.assertEqual(result["cwd"], "package")
        self.assertTrue(result["available"])
        self.assertFalse((self.root / "tmp/pipeline/.active").exists())
        self.start()
        result = self.cli("check", "--receipt", self.receipt, "--name", "nested", "--scope", "source.py",
                          "--cwd", "package", "--", sys.executable, "-c", "open('proof','w').write('observed')")
        self.assertEqual(result["exit_code"], 0)
        self.assertTrue((self.root / "package/proof").exists())

    def test_planned_finish_requires_real_qa_and_keeps_owned_run_active(self):
        self.start()
        plan = {"checks": {"unit": {"argv": [sys.executable, "-c", "print('fixture PASS')"],
                                    "scope": ["source.py"], "coverage": ["unit"]}}}
        ref = self.cli("plan", "--receipt", self.receipt, "--name", "acceptance", "--json", json.dumps(plan))["plan"]
        self.cli("run", "--receipt", self.receipt, "--plan", ref, "--id", "unit", "--name", "unit-r1")
        args = ("finish", "--receipt", self.receipt, "--direct", "--stopped", "--stop-evidence", "fixture commands ended")
        blocked = self.cli(*args, expected=2)
        self.assertEqual(blocked["error"], "ValueError")
        self.assertIsNotNone(R.status(self.root)["active"])
        self.assertEqual(R.status(self.root)["state"]["status"], "running")
        self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "concerns", "--json", '{"gate":"CONCERNS"}')
        self.assertEqual(self.cli(*args, expected=2)["error"], "ValueError")
        self.cli("qa", "--receipt", self.receipt, "--plan", ref, "--name", "final")
        final = self.cli(*args)
        self.assertTrue(final["delivery_sealed"])
        self.assertTrue(final["coverage_complete"])

    def test_legacy_finish_without_plan_stays_compatible_and_explains_unsealed_receipt(self):
        self.start()
        final = self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped", "--stop-evidence", "fixture ended")
        self.assertEqual(final["status"], "completed")
        self.assertFalse(final["delivery_sealed"])
        self.assertIsNotNone(final["delivery_reason"])
        self.assertIn("accepted", final["delivery_detail"])

    def test_human_handoff_keeps_task_and_requires_verification_after_continue(self):
        started = self.start()
        self.cli("update", "--receipt", self.receipt, "--next", "finish original acceptance")
        proof = self.check("before-wait")
        denied = self.cli("wait", "--receipt", self.receipt, "--reason", "platform login required",
                         "--action", "log in", "--verify", "check receipt", expected=2)
        self.assertIn("blocked", denied["message"])
        self.record_feedback("blocked", "🔴 **[需你处理]** 请登录平台，登录后核对收件。")
        waited = self.cli("wait", "--receipt", self.receipt, "--reason", "platform login required",
                          "--action", "log in to the platform console", "--verify", "verify server receipt and dedup")
        self.assertEqual(waited["activity"], "human_wait")
        self.assertEqual(waited["next"], "finish original acceptance")
        self.assertEqual(waited["run_id"], started["run_id"])
        self.assertNotIn("owner_token", json.dumps(waited))
        self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped",
                 "--stop-evidence", "fixture stopped", expected=2)
        self.assertIsNotNone(R.status(self.root)["active"])
        resumed = self.cli("continue", "--receipt", self.receipt, "--evidence", "user reports login complete")
        self.cli("wait", "--receipt", self.receipt, "--reason", "another login",
                 "--action", "log in again", "--verify", "check receipt", expected=2)
        self.assertEqual(resumed["next"], "verify server receipt and dedup")
        state = R.status(self.root)["state"]
        self.assertIn(proof["report"], state["artifacts"])
        self.assertFalse(any("/qa/" in item for item in state["artifacts"]))

    def test_host_idle_status_is_explicit_read_only_and_not_inferred_from_age(self):
        started = self.start()
        state = R.status(self.root)["state"]
        before = {str(p): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        observed = self.cli("status", "--run-id", started["run_id"], "--host-status", "idle",
                            "--host-ended-at", state["updated_at"])["observation"]
        self.assertTrue(observed["unclosed"])
        self.assertEqual(observed["host_observation"], "idle")
        self.assertGreaterEqual(observed["known_idle_seconds"], 0)
        self.assertNotIn("owner_token", json.dumps(observed))
        self.assertNotIn("observation", self.cli("status"))
        after = {str(p): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_release_timing_cli_is_read_only_with_unknown_unmeasured_steps(self):
        started = self.start()
        before = R.status(self.root)
        result = self.cli("release-timing", "--run-id", started["run_id"])
        self.assertEqual(result["coverage"], "unknown")
        self.assertIsNone(result["step_seconds"]["build"])
        self.assertEqual(R.status(self.root), before)

    def test_planned_finish_rejects_stale_pass_and_keeps_active_run(self):
        original_root = self.root
        for mutation in ("input", "log", "later_failure", "new_plan"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                self.root = Path(directory).resolve()
                try:
                    (self.root / "PIPELINE.md").write_text("fixture contract")
                    (self.root / "source.py").write_text("stable")
                    self.start()
                    check = {"argv": [sys.executable, "-c", "print('fixture PASS')"],
                             "scope": ["source.py"], "coverage": ["unit"]}
                    plan = {"checks": {"unit": check}}
                    ref = self.cli("plan", "--receipt", self.receipt, "--name", "initial", "--json", json.dumps(plan))["plan"]
                    result = self.cli("run", "--receipt", self.receipt, "--plan", ref, "--id", "unit", "--name", "executed")
                    self.cli("qa", "--receipt", self.receipt, "--plan", ref, "--name", "approved")
                    proof = json.loads((self.root / result["report"]).read_text())["payload"]
                    if mutation == "input":
                        (self.root / "source.py").write_text("changed after QA")
                    elif mutation == "log":
                        (self.root / proof["log_path"]).write_text("changed after QA")
                    elif mutation == "later_failure":
                        identity = json.loads(Path(self.receipt).read_text())
                        (self.root / "later.log").write_text("observed failure")
                        E.record_check(self.root, identity["run_id"], identity["owner_token"], "later",
                                       command=proof["command"], scope=proof["scope"], environment=proof["environment"],
                                       exit_code=1, log_path="later.log", coverage=["other"],
                                       started_fingerprint=E.fingerprint(self.root, proof["scope"]))
                    else:
                        plan["checks"]["added"] = {**check, "coverage": ["metadata"]}
                        self.cli("plan", "--receipt", self.receipt, "--name", "new-plan", "--json", json.dumps(plan))
                    blocked = self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped",
                                       "--stop-evidence", "fixture ended", expected=2)
                    self.assertEqual(blocked["error"], "ValueError")
                    self.assertEqual(R.status(self.root)["state"]["status"], "running")
                    self.assertIsNotNone(R.status(self.root)["active"])
                finally:
                    self.root = original_root

    def test_changed_source_reruns_and_coverage_is_not_silently_relabelled(self):
        self.start()
        self.check("first")
        (self.root / "source.py").write_text("changed")
        self.assertFalse(self.check("changed")["reused"])
        self.assertFalse(self.check("different-purpose", coverage="e2e-fixture")["reused"])
        self.assertEqual((self.root / "counter").read_text(), "3")

    def test_nonzero_retains_actual_result_and_never_generates_qa_pass(self):
        self.start()
        result = self.check("failed", "raise SystemExit(7)", expected=1)
        self.assertEqual(result["exit_code"], 7)
        self.assertEqual(result["result_class"], "test_failure")
        state = R.status(self.root)["state"]
        self.assertFalse(any("/qa/" in p for p in state["artifacts"]))

    def test_report_then_stopped_direct_finish_preserves_delivery_evidence(self):
        started = self.start()
        checked = self.check("unit")
        # Fast direct work still needs machine acceptance, but no plan, task
        # segmentation, role dispatch or duplicate check execution.
        blocked = self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped",
                           "--stop-evidence", "fixture commands ended", expected=2)
        self.assertIn("machine-validated QA", blocked["message"])
        self.assertIsNotNone(R.status(self.root)["active"])
        self.cli("update", "--receipt", self.receipt, "--stage", "acceptance", "--activity", "testing")
        self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "final", "--json",
                 json.dumps({"gate":"PASS", "checks": [checked["report"]], "required_checks":["unit-fixture"]}))
        blocked = self.cli("finish", "--receipt", self.receipt, "--direct", "--stop-evidence", "fixture commands ended", expected=2)
        self.assertEqual(blocked["error"], "ValueError")
        self.assertIsNotNone(R.status(self.root)["active"])
        final = self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped", "--stop-evidence", "fixture commands ended")
        self.assertTrue(final["delivery_sealed"])
        self.assertTrue(final["coverage_complete"])
        self.assertIsNone(R.status(self.root)["active"])
        state = R.status(self.root, started["run_id"])["state"]
        self.assertFalse(state.get("check_plans"))
        self.assertFalse(state.get("tasks"))
        self.assertFalse(state.get("role_dispatches"))
        self.assertEqual((self.root / "counter").read_text(), "1")

    def test_legacy_finish_explains_missing_reusable_categories_without_promoting_qa(self):
        # Preserve the old incomplete-delivery diagnostic only for explicit
        # legacy runs; managed QA rejects this hand-authored PASS path.
        state = R.start(self.root, managed=False)
        self.receipt = str(self.root / "legacy-receipt.json")
        R._atomic(Path(self.receipt), {"project_root": str(self.root),
                  **{key: state[key] for key in ("schema_version", "run_id", "owner_token")}})
        self.check("original", coverage="unit")
        (self.root / "source.py").write_text("changed release input")
        (self.root / "metadata.py").write_text("release fixture")
        self.cli("check", "--receipt", self.receipt, "--name", "metadata", "--scope", "metadata.py",
                 "--coverage", "metadata", "--", sys.executable, "-c", "print('fixture metadata PASS')")
        self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "final", "--json",
                 json.dumps({"gate": "PASS", "required_checks": ["unit", "metadata", "lint"]}))
        final = self.cli("finish", "--receipt", self.receipt, "--direct", "--stopped", "--stop-evidence", "fixture commands ended")
        self.assertTrue(final["delivery_sealed"])
        self.assertFalse(final["coverage_complete"])
        self.assertEqual(final["coverage_missing"], ["lint", "unit"])
        self.assertEqual(final["coverage_issues"], {"unit": ["inputs_changed"], "lint": ["no_valid_evidence"]})
        self.assertNotIn("owner_token", json.dumps(final))

    def test_explicit_receipt_cannot_be_replaced_by_an_active_marker_or_wrong_owner(self):
        self.start()
        marker = "tmp/pipeline/.active"
        denied = self.cli("update", "--receipt", marker, "--stage", "changed", expected=2)
        self.assertEqual(denied["error"], "ValueError")
        receipt = json.loads(Path(self.receipt).read_text())
        receipt["owner_token"] = "wrong"
        Path(self.receipt).write_text(json.dumps(receipt))
        self.assertEqual(self.cli("update", "--receipt", self.receipt, "--stage", "changed", expected=2)["error"], "ValueError")
        self.assertEqual(R.status(self.root)["state"]["stage"], "execution")

    def test_receipt_symlink_public_permissions_and_cross_project_are_rejected(self):
        self.start()
        alias = self.root / "alias.json"
        alias.symlink_to(self.receipt)
        self.cli("update", "--receipt", str(alias), "--stage", "changed", expected=2)
        Path(self.receipt).chmod(0o644)
        self.cli("update", "--receipt", self.receipt, "--stage", "changed", expected=2)
        Path(self.receipt).chmod(0o600)
        with tempfile.TemporaryDirectory() as d:
            other = Path(d).resolve()
            fake = other / "receipt.json"
            fake.write_bytes(Path(self.receipt).read_bytes())
            fake.chmod(0o600)
            self.cli("update", "--receipt", str(fake), "--stage", "changed", expected=2, root=other)
        self.assertEqual(R.status(self.root)["state"]["stage"], "execution")

    def test_report_rejects_owner_credentials(self):
        self.start()
        result = self.cli("report", "--receipt", self.receipt, "--kind", "qa", "--name", "bad", "--json",
                          '{"gate":"PASS","owner_token":"not-public"}', expected=2)
        self.assertEqual(result["error"], "ValueError")

    def test_policy_ack_batches_allocation_and_plan_and_solution_review_returns_next_action(self):
        started = self.cli("start", "--project", str(self.root), "--review-risk", "low",
                           "--review-reason", "batch startup", "--stage", "review", "--compact")
        self.receipt = started["receipt"]
        plan_json = json.dumps({
            "checks": {"unit": {"argv": [sys.executable, "-c", "print('ok')"], "scope": ["src"], "coverage": ["unit"], "write_paths": []}},
            "required_checks": ["unit"],
        })
        acked = self.cli("policy-ack", "--receipt", self.receipt, "--revision", started["policy"]["revision"],
                         "--allocation", '{"mode":"direct","reason":"small_scope","assignments":[]}',
                         "--plan", plan_json, "--plan-name", "p1")
        self.assertEqual(acked["allocation"]["mode"], "direct")
        self.assertIn("/artifacts/check_plan/p1.json", acked["plan"])
        review = self.cli("report", "--receipt", self.receipt, "--kind", "solution_review", "--name", "sr-1",
                          "--json", '{"gate":"PASS","summary":"ok"}')
        self.assertIn("solution_returned", review["next_action"])
        self.assertIn("supervision", review)


if __name__ == "__main__":
    unittest.main()
