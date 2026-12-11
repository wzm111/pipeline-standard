"""Authenticate explicit concern resolutions and same-delivery review obligations."""
import check_plan as P
import managed_qa as Q
import process_compliance
import review_control
import run_state as R
import run_tasks


def summary(payload):
    return isinstance(payload.get("summary"), str) and bool(payload["summary"].strip())


def preserves(parent, child):
    return (set(parent["required_checks"]) <= set(child["required_checks"])
            and all(key in child["checks"] and set(check["coverage"]) <= set(child["checks"][key]["coverage"])
                    for key, check in parent["checks"].items()))


def _plan(root, state, ref, snapshot):
    return P._read_plan(root, state["run_id"], state["owner_token"], ref, state, snapshot)


def high_risk(state):
    return review_control.decision(state).get("risk") == "high"


def routed(root, segment, required):
    # A reuse can get its native route from an earlier completed launch on the
    # same host. Its own request and model evidence still belong to this segment.
    route_state = dict(segment, supervision_from=Q.boundary(segment) or segment["created_at"],
                       role_dispatches=segment.get("routing_dispatches", segment["role_dispatches"]))
    return not process_compliance.dispatch_issues(root, route_state, required)


def _developers_routed(root, state):
    start = R._timestamp(Q.boundary(state) or state["created_at"])
    developers = [item for item in state.get("role_dispatches", []) if item["role"] == "developer"
                  and item.get("accepted_at") and R._timestamp(item["requested_at"]) >= start]
    entered = any(event.get("stage") == "implementation" and R._timestamp(event["at"]) >= start
                  for event in state["history"])
    return not (developers or entered) or routed(root, state, {"developer": developers})


def pending_suffix(root, state, requirement_ref, anchor, pending, snapshot, used):
    """Only an outstanding concern and later, otherwise sound attempts on that anchor."""
    earliest = anchor[1]["recorded_at"]
    plans = set(Q._plans(root, state, snapshot))
    for index, (_, report) in enumerate(pending):
        payload = report["payload"]
        if (not isinstance(payload, dict) or payload.get("requirement_ref") != requirement_ref
                or payload.get("amends") != anchor[0]
                or any(key in payload for key in ("retries", "resolves", "continuation_reviews"))):
            return False
        plan_ref = payload.get("plan_ref")
        if not isinstance(plan_ref, str) or plan_ref not in plans:
            return False
        plan_time = Q._read(root, state, plan_ref, "check_plan", snapshot)["recorded_at"]
        earliest = max(earliest, plan_time, key=R._timestamp)
        guardian = Q._review_executor(state, pending[index:index+1], "scope_guardian", earliest,
                                      gate="CONCERNS" if index == 0 else "PASS")
        if not guardian or guardian["id"] in used:
            return False
        used.add(guardian["id"])
        earliest = report["recorded_at"]
    return bool(pending)


def authenticated(root, state, requirement_ref, reports, guardians, snapshot):
    """Check pinned originals, unique participants and the plan at every attempt."""
    digests = state.get("review_digests", {})
    if not digests.get(requirement_ref) or any(not digests.get(path) for path, _ in reports):
        return False
    ids = [report["payload"].get("dispatch_id") for _, report in reports]
    paths = {ref for ref, _ in reports}
    if (len(set(ids)) != len(ids) or set(ids) != {item["id"] for item in guardians}
            or any(ref not in paths and isinstance(old["payload"], dict)
                   and old["payload"].get("dispatch_id") in ids
                   for ref, old in Q._review_reports(root, state, "solution_review", snapshot))):
        return False
    start = R._timestamp(Q.boundary(state) or state["created_at"])
    developers = Q._developers(state)
    if any(not item.get("host_executor_id") or not item.get("executor_id")
           or Q._executor_ids(item) & developers
           or not start <= R._timestamp(item["requested_at"]) <= R._timestamp(item["accepted_at"])
           for item in guardians):
        return False
    previous, previous_plan, seen = None, None, set()
    for _, report in reports:
        ref = report["payload"]["plan_ref"]
        if ref != previous:
            if ref in seen:
                return False
            plan = _plan(root, state, ref, snapshot)
            if previous_plan is not None and not preserves(previous_plan, plan):
                return False
            seen.add(ref)
            previous, previous_plan = ref, plan
    return not high_risk(state) or routed(root, state, {"scope_guardian": guardians})


def _segments(root, state, snapshot):
    """Partition registered evidence before replay, including the run-level prefix."""
    tasks = run_tasks._tasks(state)
    decisions = state.get("review_decisions", {})
    first = None
    for i in range(len(tasks) - 1, 0, -1):
        choice = decisions.get(tasks[i]["task_id"], {})
        if choice.get("independent_goal") is not True:
            continue
        previous = tasks[i - 1]["task_id"]
        if "independent_after" in choice:
            explicit = choice["independent_after"] == previous
        else:
            # Older implicit starts copied the previous decision verbatim except
            # for promoting required. An ambiguous copy cannot cut a delivery.
            explicit = choice != {**decisions.get(previous, {}), "required": True}
        if explicit:
            first = i
            break
    segments = []
    for i in range(-1 if first is None else first, len(tasks)):
        task = tasks[i] if i >= 0 else None
        start = task["started_at"] if task else state["created_at"]
        end = task["ended_at"] if task else (tasks[0]["started_at"] if tasks else None)
        segment = dict(state, tasks=[task] if task else [], artifacts=[], check_plans={},
                       routing_dispatches=state.get("role_dispatches", []),
                       history=[], role_dispatches=[], supervision_from=start if state.get("supervision_from") else None)
        segments.append((R._timestamp(start), R._timestamp(end) if end else None, segment))

    def owner(at):
        when = R._timestamp(at)
        if first is not None and when < segments[0][0]:
            return None
        matches = [segment for start, end, segment in segments if start <= when and
                   (end is None or when < end or when == end and segment["tasks"])]
        if len(matches) != 1:
            raise ValueError("review evidence is outside a unique delivery task interval")
        return matches[0]

    kinds = {"dual_review", "solution_review", "verification_review", "check_plan", "models", "check", "qa"}
    for ref in state["artifacts"]:
        if not any("/artifacts/" + kind + "/" in ref for kind in kinds):
            continue
        report = Q._read(root, state, ref, snapshot=snapshot)
        if report["kind"] == "check" and report["payload"].get("intent", "test") not in {"test", "check"}:
            continue
        segment = owner(report["recorded_at"])
        if segment is not None:
            segment["artifacts"].append(ref)
            if ref in state.get("check_plans", {}):
                segment["check_plans"][ref] = state["check_plans"][ref]
    for event in state["history"]:
        if event.get("stage") == "implementation":
            segment = owner(event["at"])
            if segment is not None:
                segment["history"].append(event)
    for dispatch in state.get("role_dispatches", []):
        if dispatch["role"] not in {"scope_guardian", "developer", "tester"}:
            continue
        segment = owner(dispatch["requested_at"])
        if segment is not None:
            segment["role_dispatches"].append(dispatch)
            if any(owner(dispatch[key]) is not segment for key in ("accepted_at", "completed_at") if dispatch.get(key)):
                raise ValueError("review dispatch crosses task boundaries")
    return [segment for _, _, segment in segments]


def activation_review_required(root, state):
    """Scope generic activation claims to existing engineering review obligations."""
    for segment in _segments(root, state, {"digests": {}, "reports": {}}):
        refs = segment["artifacts"]
        if any(any(f"/artifacts/{kind}/" in ref for kind in ("dual_review", "solution_review", "verification_review"))
               for ref in refs):
            return True
        if not (high_risk(segment) or review_control.required(segment)):
            continue
        if (segment["history"] or any("/artifacts/check_plan/" in ref or "/artifacts/qa/" in ref for ref in refs)
                or any(item["role"] == "developer" for item in segment["role_dispatches"])):
            return True
        if not review_control.decision(segment).get("retrospective") and (
                segment["tasks"] or any("/artifacts/check/" in ref for ref in refs)):
            return True
    return False


def _declarations(root, state, chain, expected, plans, high, snapshot):
    """A local amendment may inherit an already pinned declaration on its parent."""
    declared = False
    for _, report, guardian in chain:
        payload = report["payload"]
        if "continuation_reviews" not in payload:
            continue
        if not expected or payload["continuation_reviews"] != expected or not summary(payload):
            return False
        if high and not routed(root, state, {"scope_guardian": [guardian]}):
            return False
        candidate = _plan(root, state, payload["plan_ref"], snapshot)
        for segment, ref in plans:
            if not preserves(_plan(root, segment, ref, snapshot), candidate):
                return False
        declared = True
    return declared


def _historical_chain(root, segment, requirement, reports, snapshot):
    guardians = []
    chain = Q._solution_chain(root, segment, reports, guardians, snapshot)
    pending = []
    if not chain:
        gap = next((i for i in reversed(range(len(reports))) if isinstance(reports[i][1]["payload"], dict)
                    and reports[i][1]["payload"].get("gate") == "CONCERNS"), 0)
        if not gap:
            return None
        chain = Q._solution_chain(root, segment, reports[:gap], guardians, snapshot)
        pending = reports[gap:]
        used = {item["id"] for item in guardians}
        if not chain or not pending_suffix(root, segment, requirement, chain[-1], pending, snapshot, used):
            return None
        guardians = [item for item in segment["role_dispatches"] if item["id"] in used]
    initial = next(i for i, (ref, _) in enumerate(reports) if ref == chain[0][0])
    if not authenticated(root, segment, requirement, reports[initial:], guardians, snapshot):
        return None
    return chain, guardians, [ref for ref, _ in pending]


def delivery(root, state, chain, guardians, snapshot):
    """Return all reviewer/developer identities and whether the current tester needs high-risk routing."""
    snapshot = snapshot if snapshot is not None else {"digests": {}, "reports": {}}
    declares = any("continuation_reviews" in report["payload"] for _, report, _ in chain)
    recovering = declares or any("resolves" in report["payload"] for _, report, _ in chain)
    if recovering and high_risk(state) and not _developers_routed(root, state):
        return None
    reviewers = set().union(*(Q._executor_ids(item) for item in guardians))
    developers = Q._developers(state)
    if not state.get("tasks"):
        if declares:
            return None
        return reviewers | developers, False
    segments = _segments(root, state, snapshot)
    expected, plans = [], []
    high = False
    for segment in segments[:-1]:
        requirements = Q._review_reports(root, segment, "dual_review", snapshot)
        reports = Q._review_reports(root, segment, "solution_review", snapshot)
        activity = (segment["history"] or segment["check_plans"] or segment["role_dispatches"]
                    or any("/artifacts/check/" in ref or "/artifacts/qa/" in ref for ref in segment["artifacts"]))
        if (not requirements and not reports and not activity
                and (not segment["tasks"] or not review_control.required(segment))):
            # A run-level risk declaration before its first task is not a separate delivery.
            continue
        if len(requirements) != 1 or not reports:
            return None
        requirement = requirements[0][0]
        history = _historical_chain(root, segment, requirement, reports, snapshot)
        if not history:
            return None
        ancestry, participants, pending = history
        developers_then = [item for item in segment["role_dispatches"] if item["role"] == "developer"
                           and item.get("accepted_at")]
        if segment["history"] or developers_then:
            first_action = min([R._timestamp(event["at"]) for event in segment["history"]]
                               + [R._timestamp(item["requested_at"]) for item in developers_then])
            if R._timestamp(ancestry[0][1]["recorded_at"]) > first_action:
                return None
            if high_risk(segment) and not _developers_routed(root, segment):
                return None
        if any("continuation_reviews" in report["payload"] for _, report, _ in ancestry):
            if not _declarations(root, segment, ancestry, expected, plans, high, snapshot):
                return None
        expected.append({"requirement_ref": requirement, "solution_ref": ancestry[-1][0], "resolves": pending})
        plans.append((segment, reports[-1][1]["payload"]["plan_ref"]))
        high |= high_risk(segment)
        reviewers.update(identity for item in participants for identity in Q._executor_ids(item))
        developers.update(Q._developers(segment))
    if not expected:
        return None if declares else (reviewers | developers, False)
    current = segments[-1]
    requirements = Q._review_reports(root, current, "dual_review", snapshot)
    reports = Q._review_reports(root, current, "solution_review", snapshot)
    first = next(i for i, (ref, _) in enumerate(reports) if ref == chain[0][0])
    if (len(requirements) != 1 or reviewers & developers
            or not _declarations(root, current, chain, expected, plans, high, snapshot)
            or not authenticated(root, current, requirements[0][0], reports[first:], guardians, snapshot)):
        return None
    return reviewers | developers, high or high_risk(current)
