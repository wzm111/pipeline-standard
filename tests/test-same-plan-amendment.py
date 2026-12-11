"""Same immutable plan can receive a supplemental, independently observed review."""
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve()
ROOT = HERE.parents[1]
spec = importlib.util.spec_from_file_location("managed_qa_fixtures", ROOT / "tests/test-managed-qa.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
Q, P, R, RC = fixtures.Q, fixtures.P, fixtures.R, fixtures.RC

class SamePlanAmendmentTests(fixtures.ManagedQaTests):
    def supplement(self):
        plan, original = self.reviewed_plan({"unit": self.spec})
        R.update(*self.args, {"stage": "implementation"})
        leaf = self.review_report("solution_review", "supplement", {
            "gate": "PASS", "dispatch_id": self.review_dispatch("scope_guardian", "supplemental"),
            "requirement_ref": self.payload(original)["requirement_ref"], "amends": original, "plan_ref": plan})
        return plan, original, leaf

    def test_same_plan_preserves_root_requires_current_independent_verification(self):
        plan, original, leaf = self.supplement()
        state = R.status(self.root)["state"]
        self.assertEqual([ref for ref, _, _ in Q.solution_chain(self.root, state)], [original, leaf])
        RC.validate_development(self.root, state)
        P.run_planned(*self.args, plan, "unit", "current")
        refs = P.inspect_plan(*self.args, plan)["checks"]
        self.verified_refs(original, refs, "stale-leaf")
        self.assertEqual(self.payload(P.qa_from_plan(*self.args, plan, "stale"))["gate"], "CONCERNS")
        self.verified_refs(leaf, refs)
        self.assertEqual(self.payload(P.qa_from_plan(*self.args, plan, "current"))["gate"], "PASS")
        self.assertEqual(self.finish()["status"], "completed")

    def test_same_plan_supplement_does_not_turn_failed_check_into_pass(self):
        self.spec = self.spec | {"argv": [fixtures.sys.executable, "-B", "-c", "raise SystemExit(7)"]}
        plan, original, leaf = self.supplement()
        P.run_planned(*self.args, plan, "unit", "actual-failure")
        refs = P.inspect_plan(*self.args, plan)["checks"]
        self.verified_refs(leaf, refs)
        verdict = self.payload(P.qa_from_plan(*self.args, plan, "still-failed"))
        self.assertNotEqual(verdict["gate"], "PASS")
        self.assertEqual(verdict["check_failures"].get("unit"), "check_not_passed")

    def test_consecutive_same_plan_supplements_are_allowed(self):
        plan, original, first = self.supplement()
        second = self.review_report("solution_review", "supplement-again", {
            "gate": "PASS", "dispatch_id": self.review_dispatch("scope_guardian", "second-supplement"),
            "requirement_ref": self.payload(original)["requirement_ref"], "amends": first, "plan_ref": plan})
        self.assertEqual([ref for ref, _, _ in Q.solution_chain(self.root, R.status(self.root)["state"])],
                         [original, first, second])

    def test_cannot_return_to_an_older_plan_after_scope_expansion(self):
        plan, original = self.reviewed_plan({"unit": self.spec})
        (self.root / "extra").write_text("additional checked dependency")
        expanded = P.save_plan(*self.args, "expanded", {"unit": self.spec | {"scope": ["input", "extra"]}})
        first = self.review_report("solution_review", "expanded-review", {
            "gate": "PASS", "dispatch_id": self.review_dispatch("scope_guardian", "expanded-guardian"),
            "requirement_ref": self.payload(original)["requirement_ref"], "amends": original, "plan_ref": expanded})
        self.review_report("solution_review", "old-plan-return", {
            "gate": "PASS", "dispatch_id": self.review_dispatch("scope_guardian", "returning-guardian"),
            "requirement_ref": self.payload(original)["requirement_ref"], "amends": first, "plan_ref": plan})
        self.assertEqual(Q.solution_chain(self.root, R.status(self.root)["state"]), [])

    def test_same_plan_cannot_reuse_guardian_dispatch(self):
        plan, original = self.reviewed_plan({"unit": self.spec})
        self.review_report("solution_review", "replay", self.payload(original) | {"amends": original})
        self.assertEqual(Q.solution_chain(self.root, R.status(self.root)["state"]), [])

    def test_same_plan_cannot_skip_failed_supplement(self):
        plan, original = self.reviewed_plan({"unit": self.spec})
        self.review_report("solution_review", "failed", {"gate": "FAIL"})
        self.review_report("solution_review", "skipped", self.payload(original) | {
            "amends": original, "dispatch_id": self.review_dispatch("scope_guardian", "fresh")})
        self.assertEqual(Q.solution_chain(self.root, R.status(self.root)["state"]), [])

    def test_same_plan_still_detects_mutated_plan(self):
        plan, _, _ = self.supplement()
        file = self.root / plan
        file.write_text(file.read_text().replace('"unit"', '"changed"'))
        with self.assertRaises(ValueError):
            Q.solution_chain(self.root, R.status(self.root)["state"])

class RecoveryTests(unittest.TestCase):
    setUp = fixtures.ManagedQaTests.setUp
    reviewed_plan = fixtures.ManagedQaTests.reviewed_plan
    review_dispatch = fixtures.ManagedQaTests.review_dispatch
    review_report = fixtures.ManagedQaTests.review_report
    verified_refs = fixtures.ManagedQaTests.verified_refs
    payload = fixtures.ManagedQaTests.payload
    finish = fixtures.ManagedQaTests.finish

    def state(self):
        return R.status(self.root)["state"]

    def chain(self):
        return [ref for ref, _, _ in Q.solution_chain(self.root, self.state())]

    def judgment(self, name, parent, plan, *, gate="PASS", **changes):
        dispatch = changes.pop("dispatch_id", None) or self.review_dispatch("scope_guardian", name)
        return self.review_report("solution_review", name, {
            "requirement_ref": self.payload(parent)["requirement_ref"], "amends": parent,
            "plan_ref": plan, "gate": gate, "dispatch_id": dispatch,
            "summary": "Reviewed the missing observations and checked each candidate slot.",
            **changes})

    def task(self, name, **kwargs):
        tasks = self.state().get("tasks", [])
        if tasks:
            fixtures.T.end(*self.args, tasks[-1]["task_id"], outcome="paused")
        return fixtures.T.start(*self.args, name, "candidate " + name, ["verified candidate"],
                                review_risk="low", review_reason="same delivery", **kwargs)

    def root_review(self, name, checks):
        self.review_report("progress_feedback", name, {"messages": [
            {"text": "🔵 **[进行中]** 已核对范围，下一步检查候选。"}]})
        requirement = self.review_report("dual_review", name, {})
        plan = P.save_plan(*self.args, name, checks)
        review = self.review_report("solution_review", name, {
            "gate": "PASS", "dispatch_id": self.review_dispatch("scope_guardian", name),
            "requirement_ref": requirement, "plan_ref": plan})
        return plan, review

    def row(self, anchor, *pending):
        return {"requirement_ref": self.payload(anchor)["requirement_ref"],
                "solution_ref": anchor, "resolves": list(pending)}

    def verify(self, plan, solution, name, expect="PASS"):
        refs = P.inspect_plan(*self.args, plan)["checks"]
        self.verified_refs(solution, refs, name + "-tester")
        verdict = self.payload(P.qa_from_plan(*self.args, plan, name))
        self.assertEqual(verdict["gate"], expect, verdict)

    def test_full_suffix_three_plans_keeps_originals_and_requires_new_tester(self):
        plan, anchor = self.reviewed_plan({"unit": self.spec})
        expanded = self.spec | {"coverage": ["unit", "map"]}
        middle = P.save_plan(*self.args, "candidate", {"unit": expanded})
        gap = self.judgment("gap", anchor, middle, gate="CONCERNS")
        final = P.save_plan(*self.args, "full", {"unit": expanded | {"coverage": ["unit", "map", "weather"]}})
        attempt = self.judgment("attempt", anchor, final)
        self.assertEqual(self.chain(), [])
        originals = {ref: (self.root / ref).read_bytes() for ref in [anchor, gap, attempt, plan, middle, final]}
        P.run_planned(*self.args, final, "unit", "actual")
        self.verified_refs(anchor, P.inspect_plan(*self.args, final)["checks"], "old-tester")
        leaf = self.judgment("new", anchor, final, resolves=[gap, attempt])
        self.assertEqual(self.chain(), [anchor, leaf])
        self.assertEqual(self.payload(P.qa_from_plan(*self.args, final, "stale"))["gate"], "CONCERNS")
        self.verify(final, leaf, "renewed")
        self.assertEqual(Q.release_source_scope(self.root, self.state())[0], {"unit", "map", "weather"})
        self.assertEqual(self.finish()["status"], "completed")
        self.assertEqual(originals, {ref: (self.root / ref).read_bytes() for ref in originals})

    def test_concern_only_and_latest_check_failure(self):
        failing = self.spec | {"argv": [fixtures.sys.executable, "-c", "raise SystemExit(4)"]}
        plan, anchor = self.reviewed_plan({"unit": failing})
        gap = self.judgment("gap", anchor, plan, gate="CONCERNS")
        leaf = self.judgment("new", anchor, plan, resolves=[gap])
        self.assertEqual(self.chain(), [anchor, leaf])
        P.run_planned(*self.args, plan, "unit", "failed")
        self.verify(plan, leaf, "judged", "CONCERNS")
        with self.assertRaises(ValueError):
            self.finish()

    def test_cannot_skip_bad_suffix_or_reuse_early_dispatch(self):
        plan, anchor = self.reviewed_plan({"unit": self.spec})
        early = self.review_dispatch("scope_guardian", "early")
        gap = self.judgment("gap", anchor, plan, gate="CONCERNS")
        attempt = self.judgment("attempt", anchor, plan)
        ref = self.judgment("new", anchor, plan, resolves=[gap, attempt])
        state = self.state()
        # Independently register each negative candidate against the same immutable prefix.
        state["artifacts"].remove(ref)
        for n, changes in enumerate([{"resolves": [attempt]}, {"resolves": [attempt, gap]},
                                     {"resolves": [gap, gap]}, {"resolves": []},
                                     {"resolves": [gap, attempt], "summary": "  "},
                                     {"resolves": [gap, attempt], "retries": attempt},
                                     {"resolves": [gap, attempt], "dispatch_id": early},
                                     {"resolves": [gap, attempt], "dispatch_id": self.payload(attempt)["dispatch_id"]}]):
            with self.subTest(changes=changes):
                candidate = self.judgment("bad-" + str(n), anchor, plan, **changes)
                trial = self.state() | {"artifacts": [*state["artifacts"], candidate]}
                self.assertEqual(Q.solution_chain(self.root, trial), [])

    def test_no_new_root_over_failure_or_concern(self):
        plan, anchor = self.reviewed_plan({"unit": self.spec})
        original = self.payload(anchor)
        second = self.review_report("solution_review", "reroot", original | {
            "dispatch_id": self.review_dispatch("scope_guardian", "fresh")})
        self.assertEqual(self.chain(), [second])
        gap = self.judgment("gap", second, plan, gate="CONCERNS")
        self.review_report("solution_review", "skip-gap", original | {
            "dispatch_id": self.review_dispatch("scope_guardian", "skip-gap")})
        self.assertEqual(self.chain(), [])
        failed = self.judgment("failed", second, plan, gate="FAIL")
        self.judgment("skip-fail", second, plan, resolves=[gap, failed])
        self.assertEqual(self.chain(), [])

    def test_intermediate_plan_preservation_and_digests(self):
        plan, anchor = self.reviewed_plan({"unit": self.spec})
        middle = P.save_plan(*self.args, "extra", {"unit": self.spec | {"coverage": ["unit", "map"]},
                                                  "extra": self.spec})
        gap = self.judgment("gap", anchor, middle, gate="CONCERNS")
        state = self.state()
        for n, checks in enumerate([{"unit": self.spec, "extra": self.spec | {"coverage": ["map"]}},
                                    {"unit": self.spec | {"coverage": ["unit", "map"]}}]):
            candidate = P.save_plan(*self.args, "shrink-" + str(n), checks)
            ref = self.judgment("shrink-" + str(n), anchor, candidate, resolves=[gap])
            trial = self.state() | {"artifacts": [*state["artifacts"], candidate, ref],
                                    "check_plans": state["check_plans"] | {candidate: self.state()["check_plans"][candidate]}}
            self.assertEqual(Q.solution_chain(self.root, trial), [])
        leaf = self.judgment("full", anchor, middle, resolves=[gap])
        trial = self.state() | {"artifacts": [*state["artifacts"], leaf], "check_plans": state["check_plans"]}
        self.assertTrue(Q.solution_chain(self.root, trial))
        trial["review_digests"].pop(gap)
        self.assertEqual(Q.solution_chain(self.root, trial), [])
        (self.root / gap).write_text((self.root / gap).read_text() + "\n")
        with self.assertRaisesRegex(ValueError, "changed"):
            Q.solution_chain(self.root, self.state())

    def test_continuation_blocks_every_activation_entry_then_accepts_complete_leaf(self):
        old, anchor = self.reviewed_plan({"unit": self.spec})
        gap = self.judgment("gap", anchor, old, gate="CONCERNS")
        attempt = self.judgment("old-attempt", anchor, old)
        self.task("fixes")
        mutate = self.spec | {"coverage": ["release_activation"],
                              "argv": [fixtures.sys.executable, "-c", "from pathlib import Path; Path('activated').touch()"]}
        plan, initial = self.root_review("local", {"unit": self.spec, "publish": mutate})
        RC.validate_development(self.root, self.state())
        P.run_planned(*self.args, plan, "unit", "current-unit")
        for phase in ("preflight", "compatibility"):
            fixtures.F.execute(*self.args, phase, phase=phase, argv=self.spec["argv"], scope=["input"], write_paths=[])
        refs = sorted(Q._checks(self.root, self.state())[0])
        self.verified_refs(initial, refs, "local-tester")
        # All pre-activation checks and a local tester exist. Only the unresolved
        # delivery chain blocks each real execution entry before it can mutate.
        for run in [lambda: P.run_planned(*self.args, plan, "publish", "no-plan-activation"),
                    lambda: fixtures.C.execute_check(*self.args, "no-direct-activation", **mutate),
                    lambda: fixtures.F.execute(*self.args, "no-release-activation", phase="activate", **mutate)]:
            with self.assertRaisesRegex(ValueError, "current independent verification"):
                run()
            self.assertFalse((self.root / "activated").exists())
        blocked = self.payload(P.qa_from_plan(*self.args, plan, "incomplete"))
        self.assertEqual(blocked["check_failures"]["dual_review"], "incomplete_delivery_review_chain")
        with self.assertRaises(ValueError):
            Q.validate_finish(self.root, self.state())
        with self.assertRaises(ValueError):
            Q.release_source_scope(self.root, self.state())
        leaf = self.judgment("joined", initial, plan, continuation_reviews=[self.row(anchor, gap, attempt)])
        self.assertEqual(self.chain(), [initial, leaf])
        self.verified_refs(leaf, P.inspect_plan(*self.args, plan)["checks"], "source-tester")
        post_only = self.payload(P.qa_from_plan(*self.args, plan, "source-ready"))
        self.assertNotIn("dual_review", post_only["check_failures"])
        self.verified_refs(leaf, refs, "pre-activation-tester")
        RC.validate_pre_activation(self.root, self.state())
        P.run_planned(*self.args, plan, "publish", "real-activation")
        self.assertTrue((self.root / "activated").is_file())

    def test_multisegment_explicit_link_and_independent_boundary(self):
        self.task("original")
        old, anchor = self.root_review("original", {"unit": self.spec})
        gap = self.judgment("gap", anchor, old, gate="CONCERNS")
        self.task("middle")
        middle, mid = self.root_review("middle", {"unit": self.spec})
        self.task("last", continuation_of="original")
        plan, cur = self.root_review("last", {"unit": self.spec})
        P.run_planned(*self.args, plan, "unit", "last-unit")
        original = self.row(anchor, gap)
        bad = self.judgment("skips-middle", cur, plan, continuation_reviews=[original])
        self.verify(plan, bad, "skipped", "CONCERNS")
        self.task("separate", independent_goal=True)
        plan, independent = self.root_review("separate", {"unit": self.spec})
        P.run_planned(*self.args, plan, "unit", "independent-unit")
        self.verify(plan, independent, "independent")
        forbidden = self.judgment("cross-boundary", independent, plan,
                                  continuation_reviews=[original, self.row(mid), self.row(bad)])
        self.verify(plan, forbidden, "crossed", "CONCERNS")

    def test_implicit_start_retains_last_explicit_goal_and_recovers_legacy_copies(self):
        self.task("bootstrap")
        self.task("original", independent_goal=True)
        old, anchor = self.root_review("old", {"unit": self.spec})
        gap = self.judgment("gap", anchor, old, gate="CONCERNS")
        fixtures.T.end(*self.args, "original", outcome="paused")
        fixtures.T.start(*self.args, "continuation", "ordinary follow-up", ["unit"])
        decisions = self.state()["review_decisions"]
        self.assertEqual(decisions["original"]["independent_after"], "bootstrap")
        self.assertFalse(decisions["continuation"]["independent_goal"])
        plan, local = self.root_review("local", {"unit": self.spec})
        P.run_planned(*self.args, plan, "unit", "current")
        self.verify(plan, local, "unresolved", "CONCERNS")
        with self.assertRaises(ValueError):
            Q.validate_finish(self.root, self.state())
        request = {"gate": "PASS", "plan_ref": plan, "checks": P.inspect_plan(*self.args, plan)["checks"]}
        # Replay both possible old encodings. The compatibility start could
        # promote required from false, or copy a decision already set to true.
        for required in (False, True):
            trial = self.state()
            original = trial["review_decisions"]["original"]
            del original["independent_after"]
            original["required"] = required
            trial["review_decisions"]["continuation"] = {**original, "required": True}
            verdict = Q._apply_expert_reviews(self.root, trial, request.copy())
            self.assertEqual(verdict["check_failures"]["dual_review"], "incomplete_delivery_review_chain")
        leaf = self.judgment("carry", local, plan, continuation_reviews=[self.row(anchor, gap)])
        self.verify(plan, leaf, "accepted")
        self.task("adjacent", independent_goal=True)
        self.task("again", independent_goal=True)
        self.assertEqual(self.state()["review_decisions"]["again"]["independent_after"], "adjacent")
        plan, new = self.root_review("new", {"unit": self.spec})
        P.run_planned(*self.args, plan, "unit", "new-unit")
        self.verify(plan, new, "new-goal")

    def test_implicit_start_preserves_risk_and_leaves_audit_and_continuation_on_their_source(self):
        self.task("source")
        fixtures.T.end(*self.args, "source", outcome="paused")
        fixtures.T.start(*self.args, "audit", "historical review", ["unit"], continuation_of="source",
                         review_risk="high", review_reason="read-only review", retrospective=True)
        fixtures.T.end(*self.args, "audit", outcome="paused")
        fixtures.T.start(*self.args, "next", "ongoing delivery", ["unit"])
        choice = RC.decision(self.state())
        self.assertEqual(choice["risk"], "high")
        self.assertTrue(choice["required"])
        self.assertFalse(choice["retrospective"])
        self.assertIsNone(choice["continuation_of"])

    def test_retrospective_label_cannot_clear_original_activation_obligation(self):
        old, anchor = self.reviewed_plan({"unit": self.spec})
        self.judgment("gap", anchor, old, gate="CONCERNS")
        fixtures.T.start(*self.args, "audit", "review prior evidence", ["readback"], retrospective=True,
                         review_risk="high", review_reason="historical audit")
        mutate = self.spec | {"coverage": ["release_activation"],
                              "argv": [fixtures.sys.executable, "-c", "from pathlib import Path; Path('activated').touch()"]}
        with self.assertRaisesRegex(ValueError, "dual expert verification"):
            fixtures.C.execute_check(*self.args, "blocked-direct", **mutate, intent="check")
        plan, local = self.root_review("local", {"unit": self.spec, "publish": mutate})
        P.run_planned(*self.args, plan, "unit", "unit")
        for phase in ("preflight", "compatibility"):
            fixtures.F.execute(*self.args, phase, phase=phase, argv=self.spec["argv"], scope=["input"], write_paths=[])
        self.verified_refs(local, sorted(Q._checks(self.root, self.state())[0]))
        for run in [lambda: P.run_planned(*self.args, plan, "publish", "blocked-plan"),
                    lambda: fixtures.C.execute_check(*self.args, "blocked-after-local", **mutate, intent="check"),
                    lambda: fixtures.F.execute(*self.args, "blocked-adapter", phase="activate", **mutate)]:
            with self.assertRaisesRegex(ValueError, "current independent verification"):
                run()
            self.assertFalse((self.root / "activated").exists())

    def test_retrospective_cannot_clear_missing_declaration_on_an_earlier_high_risk_task(self):
        fixtures.T.start(*self.args, "delivery", "engineering delivery", ["unit"], review_risk="high",
                         review_reason="production repair")
        P.save_plan(*self.args, "old", {"unit": self.spec})
        fixtures.T.end(*self.args, "delivery", outcome="paused")
        fixtures.T.start(*self.args, "audit", "audit", ["readback"], retrospective=True,
                         review_risk="high", review_reason="historical audit")
        mutate = self.spec | {"coverage": ["release_activation"],
                              "argv": [fixtures.sys.executable, "-c", "from pathlib import Path; Path('activated').touch()"]}
        with self.assertRaisesRegex(ValueError, "dual expert verification"):
            fixtures.C.execute_check(*self.args, "blocked", **mutate, intent="check")
        self.assertFalse((self.root / "activated").exists())

    def test_empty_high_risk_prefix_and_pure_audit_keep_project_gate_and_blockers(self):
        R.finish(*self.args, "aborted", executors_stopped=True, stop_evidence="fixture reset")
        run = R.start(self.root, managed=True, review_risk="high", review_reason="initial classification")
        self.args = self.root, run["run_id"], run["owner_token"]
        fixtures.V.acknowledge(*self.args, fixtures.V.snapshot(self.root)["revision"])
        fixtures.T.start(*self.args, "audit", "audit", ["readback"], retrospective=True,
                         review_risk="high", review_reason="historical audit")
        observed = self.spec | {"coverage": ["release_activation"]}
        result = fixtures.C.execute_check(*self.args, "observed", **observed, intent="check")
        self.assertEqual(result["exit_code"], 0)
        (self.root / "guard.py").write_text("raise SystemExit(1)")
        (self.root / "pipeline.release.json").write_text(json.dumps({"activation_guard": "guard.py"}))
        with self.assertRaisesRegex(ValueError, "project release gate"):
            fixtures.C.execute_check(*self.args, "project-blocked", **observed, intent="check")
        self.review_report("release_blocker", "blocked", {"action": "open", "coverage": "release_readiness",
                                                         "reason": "pending evidence"})
        with self.assertRaisesRegex(ValueError, "unresolved release blockers"):
            fixtures.C.execute_check(*self.args, "release-blocked", **observed, intent="check")

    def test_continuation_checks_original_licence_suffix_and_each_historical_slot(self):
        old, anchor = self.reviewed_plan({"unit": self.spec})
        stronger = self.spec | {"coverage": ["unit", "map"]}
        expanded = P.save_plan(*self.args, "expanded", {"unit": stronger, "extra": self.spec})
        gap = self.judgment("gap", anchor, expanded, gate="CONCERNS")
        self.task("current")
        wrong = {"unit": self.spec, "extra": stronger}
        plan, local = self.root_review("local", wrong)
        row = self.row(anchor, gap)
        full = P.save_plan(*self.args, "full", {"unit": stronger, "extra": stronger})
        prefix = self.state()["artifacts"]
        for i, (candidate, rows) in enumerate([
                (plan, [row]), (full, []), (full, [row | {"solution_ref": gap}]),
                (full, [row | {"resolves": []}]), (full, [row | {"requirement_ref": self.payload(local)["requirement_ref"]}]),
                (full, [row, row])]):
            with self.subTest(i=i):
                leaf = self.judgment("bad-" + str(i), local, candidate, continuation_reviews=rows)
                trial = self.state() | {"artifacts": [*prefix, leaf]}
                result = Q._apply_expert_reviews(self.root, trial, {"gate": "PASS", "plan_ref": candidate, "checks": []})
                self.assertEqual(result["check_failures"]["dual_review"], "incomplete_delivery_review_chain")
        good = self.judgment("complete", local, full, continuation_reviews=[row])
        trial = self.state() | {"artifacts": [*prefix, good]}
        request = {"gate": "PASS", "plan_ref": full, "checks": []}
        self.assertEqual(Q._apply_expert_reviews(self.root, trial, request.copy())["check_failures"]["dual_review"],
                         "missing_current_independent_verification")
        trial["review_digests"].pop(gap)
        self.assertEqual(Q._apply_expert_reviews(self.root, trial, request.copy())["check_failures"]["dual_review"],
                         "incomplete_delivery_review_chain")

    def test_fail_or_missing_original_root_cannot_be_resolved_in_later_task(self):
        old, anchor = self.reviewed_plan({"unit": self.spec})
        failed = self.judgment("failed", anchor, old, gate="FAIL")
        skipped = self.judgment("skip", anchor, old, resolves=[failed])
        self.assertEqual(self.chain(), [])
        self.task("current")
        plan, local = self.root_review("local", {"unit": self.spec})
        leaf = self.judgment("attempt", local, plan, continuation_reviews=[self.row(anchor, failed, skipped)])
        P.run_planned(*self.args, plan, "unit", "unit")
        self.verify(plan, leaf, "rejected", "CONCERNS")
        current = self.state()
        current["artifacts"].remove(anchor)
        verdict = Q._apply_expert_reviews(self.root, current, {"gate": "PASS", "plan_ref": plan, "checks": []})
        self.assertEqual(verdict["check_failures"]["dual_review"], "incomplete_delivery_review_chain")

    def test_unassigned_judgment_between_tasks_is_not_silently_excluded(self):
        self.task("old")
        old, anchor = self.root_review("old", {"unit": self.spec})
        fixtures.T.end(*self.args, "old", outcome="paused")
        self.judgment("unowned", anchor, old, gate="CONCERNS")
        fixtures.T.start(*self.args, "new", "continued", ["verified"], review_risk="low", review_reason="continuation")
        plan, local = self.root_review("local", {"unit": self.spec})
        self.judgment("carry", local, plan, continuation_reviews=[self.row(anchor)])
        with self.assertRaisesRegex(ValueError, "unique delivery task interval"):
            Q._apply_expert_reviews(self.root, self.state(), {"gate": "PASS", "plan_ref": plan, "checks": []})

    def test_multisegment_inherits_checked_declarations_and_rejects_host_aliases(self):
        self.task("original")
        old, anchor = self.root_review("original", {"unit": self.spec})
        gap = self.judgment("gap", anchor, old, gate="CONCERNS")
        self.task("middle")
        middle, mid = self.root_review("middle", {"unit": self.spec})
        old_row = self.row(anchor, gap)
        accepted = self.judgment("middle-carry", mid, middle, continuation_reviews=[old_row])
        mid_leaf = self.judgment("middle-supplement", accepted, middle)
        self.task("last", continuation_of="original")
        plan, cur = self.root_review("last", {"unit": self.spec})
        current = self.judgment("last-carry", cur, plan, continuation_reviews=[old_row, self.row(mid_leaf)])
        leaf = self.judgment("last-supplement", current, plan)
        P.run_planned(*self.args, plan, "unit", "last-unit")
        refs = P.inspect_plan(*self.args, plan)["checks"]
        self.review_report("verification_review", "alias", {
            "gate": "PASS", "dispatch_id": self.review_dispatch("tester", "alias", "host-gap"),
            "solution_ref": leaf, "checks": refs})
        self.assertEqual(self.payload(P.qa_from_plan(*self.args, plan, "collides"))["gate"], "CONCERNS")
        self.verify(plan, leaf, "independent")
        fixtures.T.end(*self.args, "last")
        self.assertEqual(self.finish()["status"], "completed")

    def test_high_risk_history_routes_and_independence_survive_low_continuation(self):
        models = {"scope_guardian": "test-expert", "developer": "test-developer", "tester": "test-verifier"}
        roles = {role: {"model": model, "effort": "high"} for role, model in models.items()}
        for role, kind in (("developer", "high_risk_implementation"), ("tester", "high_risk_verification")):
            roles[role]["task_routes"] = {kind: {"model": models[role], "effort": "high"}}
        (self.root / "pipeline.models.json").write_text(json.dumps({"schema_version": 1, "runtimes": {"codex": roles}}))
        fixtures.V.acknowledge(*self.args, fixtures.V.snapshot(self.root)["revision"])

        def routed(role, name, host=None):
            model = models[role]
            dispatch = fixtures.D.begin(*self.args, role, routing_runtime="codex", requested_model=model,
                                        requested_effort="high", native_parameters={"model": model, "reasoning_effort": "high"},
                                        work_item="work" if role == "developer" else None)["id"]
            fixtures.D.accepted(*self.args, dispatch, name, host_executor_id=host or "host-" + name,
                                actual_model=model, actual_effort="high")
            fixtures.D.complete(*self.args, dispatch, executors_stopped=True, stop_evidence="fixture returned")
            return dispatch

        self.review_dispatch = routed
        fixtures.T.start(*self.args, "old", "old delivery", ["verified"], review_risk="high", review_reason="sensitive")
        old, anchor = self.root_review("old", {"unit": self.spec})
        fixtures.W.decide(*self.args, "serial", "small_scope",
                          [{"id": "work", "executor_id": "old-dev", "write_paths": ["input"], "depends_on": []}])
        old_dev = routed("developer", "old-dev")
        gap = self.judgment("gap", anchor, old, gate="CONCERNS")
        self.task("current", require_managed=True)
        fixtures.ManagedQaTests.start_feedback(self)
        plan, local = self.root_review("local", {"unit": self.spec})
        current = self.judgment("carry", local, plan, continuation_reviews=[self.row(anchor, gap)])
        P.run_planned(*self.args, plan, "unit", "current-unit")
        refs = P.inspect_plan(*self.args, plan)["checks"]
        verified = self.verified_refs(current, refs)
        request = {"gate": "PASS", "plan_ref": plan, "checks": refs}
        self.assertEqual(Q._apply_expert_reviews(self.root, self.state(), request.copy())["gate"], "PASS")
        for ref in [anchor, gap, current, verified]:
            dispatch = self.payload(ref)["dispatch_id"]
            with self.subTest(route=ref):
                trial = self.state()
                next(item for item in trial["role_dispatches"] if item["id"] == dispatch)["actual_model"] = "unknown"
                self.assertEqual(Q._apply_expert_reviews(self.root, trial, request.copy())["gate"], "CONCERNS")
        for change in [{"actual_model": "wrong"}, {"host_executor_id": "host-carry"},
                       {"host_executor_id": "host-verification"}, {"executor_id": "gap"}]:
            with self.subTest(developer=change):
                trial = self.state()
                next(item for item in trial["role_dispatches"] if item["id"] == old_dev).update(change)
                self.assertEqual(Q._apply_expert_reviews(self.root, trial, request.copy())["gate"], "CONCERNS")
        # A historical root recorded after the first developer cannot certify the delivery.
        trial = self.state()
        next(item for item in trial["role_dispatches"] if item["id"] == old_dev)["requested_at"] = trial["tasks"][0]["started_at"]
        self.assertEqual(Q._apply_expert_reviews(self.root, trial, request.copy())["gate"], "CONCERNS")

if __name__ == "__main__":
    unittest.main()
