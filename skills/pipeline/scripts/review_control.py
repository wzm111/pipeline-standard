"""Explicit review obligations across tasks and accepted deliveries."""
from pathlib import Path

import run_evidence as E
import run_state as R


def decision(state):
    tasks = state.get("tasks", [])
    return state.get("review_decisions", {}).get(tasks[-1]["task_id"], {}) if tasks else state.get("run_review_decision", {})


def required(state):
    current = decision(state)
    if state.get("inherited_review") and not state.get("tasks"):
        return True
    return current["required"] if "required" in current else bool(state.get("inherited_review"))


def supervised_high_risk(state):
    return bool(state.get("supervision_from")) and decision(state).get("risk") == "high"


def implementation_entered(state):
    return any(event.get("implementation_review_checked") is True
               and R._timestamp(event["at"]) >= R._timestamp(state["supervision_from"])
               for event in state["history"])


def implementation_fingerprint(root):
    """Git tree plus staged, unstaged and untracked worktree fingerprints."""
    from agent_handoff import _git_state
    snapshot = _git_state(root, implementation=True)
    if snapshot and snapshot["content_complete"]:
        return {key: snapshot[key] for key in ("tree", "fingerprint")}
    return None


def implementation_changed(root, state):
    before = state.get("implementation_baseline")
    if before is None:
        return None
    after = implementation_fingerprint(root)
    return None if after is None else before != after


def _current_developers(state):
    since = R._timestamp(state["supervision_from"])
    return [item for item in state.get("role_dispatches", [])
            if item.get("role") == "developer" and item.get("host_executor_id")
            and R._timestamp(item["requested_at"]) >= since]


def require_implementation_entry(root, state):
    if supervised_high_risk(state) and (
            not implementation_entered(state) or not _current_developers(state)):
        changed = implementation_changed(root, state)
        if changed is None:
            raise ValueError("current high-risk task has no verifiable Git implementation baseline")
        if changed:
            raise ValueError("project files changed before authorized high-risk implementation and developer dispatch")


def require_source_write(root, state, paths):
    """Check the current task before a host writes project source."""
    if not supervised_high_risk(state):
        return
    root = Path(root).resolve()
    targets = [(root / path).resolve().relative_to(root) for path in paths]
    targets = [path for path in targets if path.parts[:2] != ("tmp", "pipeline")]
    if not targets:
        return
    validate_development(root, state)
    if state["stage"] != "implementation" or not implementation_entered(state):
        raise ValueError("enter implementation for the current high-risk task before writing project files")
    R.require_not_waiting(state)
    developers = [item for item in _current_developers(state) if item["status"] == "working"]
    if not developers:
        raise ValueError("current high-risk project writes require an accepted native developer dispatch")
    decisions = state.get("work_allocation", {}).get("decisions", [])
    bindings = {(decision["revision"], item["id"]): item["write_paths"]
                for decision in decisions for item in decision["assignments"]}
    assigned = [(root / path).resolve() for item in developers
                for path in bindings.get((item.get("allocation_revision"), item.get("work_item")), [])]
    if not all(any((root / target).is_relative_to(path) for path in assigned) for target in targets):
        raise ValueError("high-risk project writes must be within an accepted developer's assigned paths")


def task_decision(root, state, risk, reason, continuation, retrospective, independent_goal=False):
    import managed_qa as Q
    previous_required = required(state) or bool(Q._review_reports(root, state, "dual_review"))
    if risk is None and continuation is None and not retrospective and not independent_goal:
        # Legacy API calls cannot silently discard an outstanding obligation.
        if previous_required:
            previous = decision(state)
            return {"risk": previous.get("risk", "unknown"), "reason": "continued review obligation",
                    "required": True, "retrospective": False, "continuation_of": None, "independent_goal": False}
        return None
    if risk is None or not isinstance(reason, str) or not reason.strip():
        raise ValueError("review decision requires risk and reason")
    if independent_goal and (continuation is not None or not state.get("tasks")):
        raise ValueError("independent goal requires a prior task and no continuation link")
    source = None
    if continuation is not None:
        task = next((t for t in state.get("tasks", []) if t["task_id"] == continuation), None)
        if task is None or task["status"] == "running":
            raise ValueError("continuation requires an ended task in this run")
        source = state.get("review_decisions", {}).get(continuation, {})
        # Manual declarations are obligations too.
        for ref in state["artifacts"]:
            if "/artifacts/dual_review/" not in ref:
                continue
            report = E.read_report(root, state["run_id"], ref)
            if R._timestamp(task["started_at"]) <= R._timestamp(report["recorded_at"]) <= R._timestamp(task["ended_at"]):
                source = {**source, "required": True}
    return {"risk": risk, "reason": reason, "required": risk in {"high", "unknown"} or retrospective
            or bool(source and source.get("required"))
            or (previous_required and not independent_goal),
            "retrospective": bool(retrospective), "continuation_of": continuation,
            "independent_goal": bool(independent_goal),
            **({"independent_after": state["tasks"][-1]["task_id"]} if independent_goal else {})}


def validate_development(root, state):
    import managed_qa as Q
    if not required(state) and not Q._review_reports(root, state, "dual_review"):
        return
    if decision(state).get("retrospective"):
        raise ValueError("retrospective review is read-only; start an authorized repair task for implementation")
    reports = Q._review_reports(root, state, "solution_review")
    requirements = Q._review_reports(root, state, "dual_review")
    if not reports or not requirements:
        raise ValueError("solution review is required before implementation")
    chain = Q.solution_chain(root, state)
    if not chain:
        raise ValueError("current passed solution review is required before implementation")
    if supervised_high_risk(state):
        import progress_feedback
        ref, report, _ = chain[-1]
        progress_feedback.require_transition(root, state, "solution_returned", review=(ref, report["recorded_at"]))


def validate_pre_activation(root, state, *, generic_check=False):
    """Only pre-activation obligations, never post-release smoke or closeout."""
    import release_blockers
    release_blockers.require_clear(root, state)
    import managed_qa as Q
    if generic_check:
        import review_recovery
        if not review_recovery.activation_review_required(root, state):
            return
    elif not required(state) and not Q._review_reports(root, state, "dual_review"):
        return
    verifications = Q._review_reports(root, state, "verification_review")
    solutions = Q._review_reports(root, state, "solution_review")
    if not verifications or not solutions:
        raise ValueError("dual expert verification is required before activation")
    plan_ref = solutions[-1][1]["payload"].get("plan_ref")
    if plan_ref not in Q._plans(root, state):
        raise ValueError("activation requires current reviewed source plan")
    import check_plan as P
    plan = P._read_plan(root, state["run_id"], state["owner_token"], plan_ref, state,
                        P._snapshot(root, state["run_id"], state))
    refs = verifications[-1][1]["payload"].get("checks")
    if not isinstance(refs, list) or not refs or any(ref not in state["artifacts"] for ref in refs):
        raise ValueError("activation requires complete observed verification checks")
    coverage = set()
    applicable, _ = Q._checks(root, state)
    for ref in refs:
        if ref not in applicable:
            raise ValueError("activation requires current task checks or explicit reuse")
        proof = Q._validate_ref(root, state, ref)
        coverage.update(proof.get("coverage", []))
    # Direct and planned activation can run without a release adapter. Their
    # reviewed source slots still precede activation and live readback.
    release = state.get("release_plan", {"required_before": [], "required_after": ["release_identity", "release_smoke"]})
    snapshot = P._snapshot(root, state["run_id"], state)
    post_only = set(release["required_after"]) | {"release_activation"}
    for check_id, check in plan["checks"].items():
        if set(check["coverage"]) <= post_only:
            continue
        observed, reason = P._valid(root, state["run_id"], state["owner_token"],
                                    state, plan_ref, check_id, check, snapshot)
        if observed is None or observed not in refs:
            raise ValueError("reviewed pre-activation check missing, failed or not verified: " + check_id)
    release_refs = {attempt.get("report") for attempt in release.get("attempts", [])}
    if any(ref not in release_refs for ref in Q.unplanned_checks(root, state, plan_ref, plan, snapshot)):
        raise ValueError("unplanned source checks require reviewed plan coverage before activation")
    source_qa = Q._review_reports(root, state, "qa")
    if source_qa:
        judgment = source_qa[-1][1]["payload"]
        if judgment.get("gate") == "FAIL":
            raise ValueError("latest source QA failed; resolve before activation")
        if judgment.get("gate") == "CONCERNS":
            post_checks = {key for key, check in plan["checks"].items()
                           if set(check["coverage"]) <= post_only}
            failures = set(judgment.get("check_failures", {}))
            missing = set(judgment.get("missing_checks", []))
            if (not (failures or missing) or not failures <= post_checks
                    or not missing <= post_only):
                raise ValueError("source QA has unresolved pre-activation concerns")
    required_before = set(release["required_before"]) | (
        set(plan["required_checks"]) - set(release["required_after"]) - {"build", "release_activation"})
    if not required_before <= coverage:
        raise ValueError("independent verification has missing pre-activation coverage")
    result = Q._apply_expert_reviews(root, state, {"gate": "PASS", "plan_ref": plan_ref,
                                                  "checks": refs})
    if result["gate"] != "PASS":
        raise ValueError("current independent verification is required before activation")
