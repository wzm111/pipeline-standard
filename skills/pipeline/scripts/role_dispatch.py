"""Observed host dispatch boundaries; does not create or stop any host agent."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import uuid

import role_metrics as M
import run_state as R

EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "inherit", "unknown"}
WORKFLOW_PHASES = {"implementation": "execution", "verification": "testing"}
DEVELOPER_LIMIT = 3


def _developer_reservations(state):
    pending = [d for d in state.get("role_dispatches", [])
               if d["role"] == "developer" and d["status"] in {"dispatching", "working"}]
    executors = {d["executor_id"] for d in pending if d["executor_id"] is not None}
    executors.update(key for key, actor in M._actors(state.get("role_events", [])).items()
                     if actor["role"] == "developer" and actor["entries"][-1]["event"] != "stopped")
    return len(executors) + sum(d["executor_id"] is None for d in pending)


def _progress(state):
    task = state.get("tasks", [])[-1] if state.get("tasks") else None
    return {"stage": state.get("stage"), "activity": state.get("activity", "execution"),
            "history_size": len(state["history"]), "revision": state.get("progress_revision", 0),
            "task": {key: task.get(key) for key in ("task_id", "status", "started_at", "ended_at")} if task else None}


def _transition(state, stage, activity, now, *, force=False):
    if force or (state.get("stage"), state.get("activity", "execution")) != (stage, activity):
        state.update(stage=stage, activity=activity)
        state["history"].append(R._event(state, "transition", now))


def _human_wait(state):
    return state.get("activity") == "human_wait" or state.get("continuity_wait", {}).get("status") == "waiting"


def _checking(state):
    return bool(state.get("running_checks")) or any(
        item.get("status") == "running" for item in state.get("observed_checks", {}).values())


def _model(value):
    value = "unknown" if value is None else value
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,95}", value):
        raise ValueError("model must be a safe identifier or unknown")
    return value


def _effort(value):
    value = "unknown" if value is None else value
    if not isinstance(value, str) or value not in EFFORTS:
        raise ValueError("unknown reasoning effort")
    return value


def _owned(base, run_id, owner):
    path, state = R._load_owned(base, run_id, owner)
    if state["status"] != "running":
        raise ValueError("dispatch requires an active owned run")
    return path, state


def _ticket(state, dispatch_id):
    item = next((d for d in state.get("role_dispatches", []) if d["id"] == dispatch_id), None)
    if item is None:
        raise ValueError("dispatch does not belong to this run")
    return item


def _record(state, role, executor_id, event, now):
    entry = {"role": role, "executor_id": executor_id, "event": event, "at": now}
    events = [*state.get("role_events", []), entry]
    M._actors(events)
    state["role_events"] = events


def _parameters(value, model, effort):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"model", "reasoning_effort", "effort", "fork_turns"}:
        raise ValueError("record only native model, effort and fork parameters")
    if any(not isinstance(v, str) or not v for v in value.values()):
        raise ValueError("native parameter values must be nonempty strings")
    if "reasoning_effort" in value and "effort" in value and value["reasoning_effort"] != value["effort"]:
        raise ValueError("native effort parameters conflict")
    if "model" in value:
        _model(value["model"])
        if model not in {"unknown", "inherit", value["model"]}:
            raise ValueError("native model differs from requested model")
    elif model not in {"unknown", "inherit"}:
        raise ValueError("explicit model request requires its native parameter")
    if effort not in {"unknown", "inherit"} and not {"reasoning_effort", "effort"} & value.keys():
        raise ValueError("explicit effort request requires its native parameter")
    for key in ("reasoning_effort", "effort"):
        if key in value:
            _effort(value[key])
            if effort not in {"unknown", "inherit", value[key]}:
                raise ValueError("native effort differs from requested effort")
    if "fork_turns" in value and value["fork_turns"] not in {"all", "none"}:
        raise ValueError("unsupported fork parameter")
    return deepcopy(value)


def begin(project_root, run_id, owner_token, role, *, executor_id=None, requested_model=None, requested_effort=None,
          native_parameters=None, workflow_phase=None, work_item=None, advice_case=None, routing_runtime=None,
          task_kind=None, risk="unknown", complexity="unknown", personal_models=None):
    """Before native spawn/follow-up: one compact attempt, no invented creation."""
    M._validate(role, executor_id or "new-executor", "reused" if executor_id else "created")
    if routing_runtime not in (None, "codex", "claude", "gemini", "orca"):
        raise ValueError("unsupported dispatch routing runtime")
    model_source = None
    if routing_runtime is not None and requested_model is None and requested_effort is None:
        import model_config as MC
        personal = (Path(personal_models) if personal_models is not None
                    else Path.home() / ".config/pipeline-standard/models.json")
        resolved = MC.resolve(routing_runtime, personal, Path(project_root) / "pipeline.models.json")
        role_entry = resolved["roles"].get(role)
        if role_entry:
            pref = role_entry["preference"]
            model_source = role_entry["source"]
            if task_kind is not None:
                pref = MC.select_task_route(role, pref, task_kind=task_kind, risk=risk, complexity=complexity)["preference"]
            requested_model = pref.get("model")
            requested_effort = pref.get("effort")
    model, effort = _model(requested_model), _effort(requested_effort)
    parameters = _parameters(native_parameters, model, effort)
    if workflow_phase is not None and workflow_phase not in WORKFLOW_PHASES:
        raise ValueError("workflow phase must be implementation or verification")
    if any(owner_token in text for text in (model, effort, executor_id or "")):
        raise ValueError("owner cannot appear in dispatch metadata")
    if parameters is not None and any(owner_token in str(v) for v in parameters.values()):
        raise ValueError("owner cannot appear in native parameters")
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        import run_policy
        run_policy.require(project_root, state)
        R.require_not_waiting(state)
        if workflow_phase == "verification":
            import progress_feedback
            if state.get("stage") != "verification" or not progress_feedback.entered_verification(state):
                progress_feedback.require_transition(project_root, state, "verification_started")
        if workflow_phase == "implementation":
            import review_control
            review_control.validate_development(project_root, state)
            review_control.require_implementation_entry(project_root, state)
        binding = {}
        if advice_case is not None:
            import expert_advice
            binding.update(expert_advice.require_dispatch(project_root, state, advice_case, role, parameters))
        if role == "developer":
            import review_control
            review_control.validate_development(project_root, state)
            if workflow_phase != "implementation":
                review_control.require_implementation_entry(project_root, state)
            import work_allocation
            binding = work_allocation.require_dispatch(state, work_item=work_item, executor_id=executor_id)
        elif work_item is not None:
            raise ValueError("work_item binds developer assignments only")
        reserved_executor = executor_id or binding.get("planned_executor_id")
        if reserved_executor and any(reserved_executor in {d.get("executor_id"), d.get("planned_executor_id")}
                                     and d["status"] in {"dispatching", "working"}
                                     for d in state.get("role_dispatches", [])):
            raise ValueError("executor already has an outstanding dispatch")
        actor = M._actors(state.get("role_events", [])).get(reserved_executor)
        if actor and executor_id is None:
            raise ValueError("planned executor already exists; explicitly request reuse before calling the host")
        if actor and (actor["role"] != role or actor["entries"][-1]["event"] != "stopped"):
            raise ValueError("existing executor must finish its current episode before a new dispatch")
        if role == "developer" and _developer_reservations(state) >= DEVELOPER_LIMIT:
            raise ValueError("developer concurrency limit reached (3); wait for confirmed completion before dispatch")
        boundary = state.get("supervision_from")
        if boundary is not None and not any(
                R._timestamp(item["requested_at"]) >= R._timestamp(boundary)
                for item in state.get("role_dispatches", [])):
            import progress_feedback
            progress_feedback.require_transition(project_root, state, "start")
        now = R._now()
        item = {"id": uuid.uuid4().hex, "role": role, "mode": "reuse" if executor_id else "create",
                "executor_id": executor_id, "requested_model": model, "requested_effort": effort,
                "actual_model": "unknown", "actual_effort": "unknown", "status": "dispatching",
                "requested_at": now, "accepted_at": None, "completed_at": None}
        item.update(binding)
        if parameters is not None:
            item["native_parameters"] = parameters
        if routing_runtime is not None:
            item["routing_runtime"] = routing_runtime
        if model_source is not None:
            item["model_source"] = model_source
        if task_kind is not None:
            item["task_kind"] = task_kind
        if workflow_phase is not None:
            item.update(workflow_phase=workflow_phase, workflow_origin=_progress(state))
        state.setdefault("role_dispatches", []).append(item)
        state["role_execution"] = "delegated"
        state["updated_at"] = now
        R._atomic(path, state)
        return deepcopy(item)


def accepted(project_root, run_id, owner_token, dispatch_id, executor_id, *, actual_model=None, actual_effort=None,
             host_executor_id=None):
    """Only after host acceptance; actual feedback is separate from request."""
    model, effort = _model(actual_model), _effort(actual_effort)
    if host_executor_id is not None and (not isinstance(host_executor_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_./:-]{1,192}", host_executor_id)
            or owner_token in host_executor_id):
        raise ValueError("host executor identity must be a safe native identifier")
    if any(isinstance(text, str) and owner_token in text for text in (model, effort, executor_id)):
        raise ValueError("owner cannot appear in dispatch metadata")
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        item = _ticket(state, dispatch_id)
        M._validate(item["role"], executor_id, "working")
        if item.get("planned_executor_id") not in {None, executor_id}:
            raise ValueError("host acceptance must use the planned executor alias")
        if host_executor_id is not None and any(
                d.get("executor_id") == executor_id and d.get("host_executor_id") not in {None, host_executor_id}
                for d in state.get("role_dispatches", [])):
            raise ValueError("host executor mapping cannot be rewritten across reuse")
        if item["status"] == "working" and (item["executor_id"], item["actual_model"], item["actual_effort"]) == (executor_id, model, effort):
            if host_executor_id is not None and item.get("host_executor_id") != host_executor_id:
                raise ValueError("host executor mapping cannot be rewritten")
            return deepcopy(item)
        if item["status"] != "dispatching" or (item["mode"] == "reuse" and item["executor_id"] != executor_id):
            raise ValueError("dispatch acceptance does not match request")
        if item["role"] == "developer":
            import review_control
            review_control.require_implementation_entry(project_root, state)
        actors = M._actors(state.get("role_events", []))
        if executor_id in actors and (item["mode"] == "create" or actors[executor_id]["entries"][-1]["event"] != "stopped"):
            raise ValueError("executor is already observed working or was previously created")
        now = R._now()
        if R._timestamp(now) < R._timestamp(item["requested_at"]):
            raise ValueError("dispatch clock moved backwards")
        if any(R._timestamp(item["requested_at"]) < R._timestamp(e["at"]) <= R._timestamp(now)
               for e in state["history"] if e["event"] in R.FINAL | {"resumed"}):
            raise ValueError("old dispatch crossed recovery; close it with observed stop evidence and dispatch anew")
        _record(state, item["role"], executor_id, "reused" if item["mode"] == "reuse" else "created", now)
        _record(state, item["role"], executor_id, "working", now)
        item.update(executor_id=executor_id, actual_model=model, actual_effort=effort, status="working", accepted_at=now)
        if host_executor_id is not None:
            item["host_executor_id"] = host_executor_id
        if "workflow_phase" in item:
            item["workflow_applied"] = (item["workflow_origin"] == _progress(state)
                                        and not _human_wait(state) and not _checking(state))
            if item["workflow_applied"]:
                phase = item["workflow_phase"]
                first_verification = False
                check_feedback = False
                implementation_entry = False
                if phase == "verification":
                    import progress_feedback
                    first_verification = bool(state.get("supervision_from")) and not progress_feedback.entered_verification(state)
                    check_feedback = state.get("stage") != "verification" or first_verification
                    if check_feedback:
                        progress_feedback.require_transition(project_root, state, "verification_started")
                if phase == "implementation":
                    import review_control
                    review_control.validate_development(project_root, state)
                    review_control.require_implementation_entry(project_root, state)
                    implementation_entry = review_control.supervised_high_risk(state) and (
                        state["stage"] != "implementation" or not review_control.implementation_entered(state))
                _transition(state, phase, WORKFLOW_PHASES[phase], now, force=first_verification or implementation_entry)
                if implementation_entry:
                    state["history"][-1]["implementation_review_checked"] = True
                if check_feedback and state.get("supervision_from"):
                    state["history"][-1]["verification_feedback_checked"] = True
        state["updated_at"] = now
        R._atomic(path, state)
        return deepcopy(item)


def complete(project_root, run_id, owner_token, dispatch_id, *, executors_stopped=False, stop_evidence=None,
             outcome="completed", actual_model=None, actual_effort=None):
    """Observe completion/failure after checking the host; never stops it itself."""
    R._stopped(executors_stopped, stop_evidence)
    if outcome not in {"completed", "failed", "interrupted"}:
        raise ValueError("invalid dispatch outcome")
    observed = {key: value for key, value in
                (("actual_model", _model(actual_model)), ("actual_effort", _effort(actual_effort)))
                if value != "unknown"}
    if any(owner_token in value or value == "inherit" for value in observed.values()):
        raise ValueError("completion feedback must contain actual host model or effort")
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        item = _ticket(state, dispatch_id)
        if item["status"] in {"completed", "failed", "interrupted"}:
            if item["status"] != outcome or any(item[key] != value for key, value in observed.items()):
                raise ValueError("cannot rewrite a closed dispatch outcome")
            return deepcopy(item)
        if observed and (item["status"] != "working" or any(
                item[key] not in {"unknown", value} for key, value in observed.items())):
            raise ValueError("completion feedback conflicts with host acceptance")
        if item["status"] == "dispatching" and outcome == "completed":
            raise ValueError("unaccepted dispatch cannot be completed")
        now = R._now()
        if R._timestamp(now) < R._timestamp(item["accepted_at"] or item["requested_at"]):
            raise ValueError("dispatch clock moved backwards")
        if item["status"] == "working":
            _record(state, item["role"], item["executor_id"], "stopped", now)
        item.update(observed, status=outcome, completed_at=now)
        waiting = state.get("role_wait")
        if (waiting and dispatch_id in waiting["dispatch_ids"] and not _human_wait(state) and not _checking(state)
                and waiting["progress"] == _progress(state)
                and all(_ticket(state, key)["status"] not in {"dispatching", "working"}
                        for key in waiting["dispatch_ids"])):
            _transition(state, state["stage"], "handoff", now)
        state["updated_at"] = now
        R._atomic(path, state)
        return deepcopy(item)


def wait_for_dispatches(project_root, run_id, owner_token, dispatch_ids):
    """Caller is now waiting for these accepted roles; never infer from names."""
    if (not isinstance(dispatch_ids, list) or not dispatch_ids
            or any(not isinstance(key, str) for key in dispatch_ids)
            or len(set(dispatch_ids)) != len(dispatch_ids)):
        raise ValueError("supply distinct dispatch IDs for the actual main workflow wait")
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        if _human_wait(state):
            raise ValueError("resolve the registered human wait before waiting for roles")
        if _checking(state):
            raise ValueError("close foreground checks before waiting for roles")
        keys = sorted(dispatch_ids)
        waiting = state.get("role_wait")
        if waiting and waiting["dispatch_ids"] == keys and waiting["progress"] == _progress(state):
            return deepcopy(waiting)
        if any(_ticket(state, key)["status"] != "working" for key in keys):
            raise ValueError("role wait requires currently accepted working dispatches")
        now = R._now()
        _transition(state, state["stage"], "role_wait", now)
        waiting = {"dispatch_ids": keys, "started_at": now, "progress": _progress(state)}
        state.update(role_wait=waiting, updated_at=now)
        R._atomic(path, state)
        return deepcopy(waiting)


# Native Codex may include an ordinal between timestamp and type.
_HOST_HEADER = re.compile(
    rb'\s*\{\s*(?:"timestamp"\s*:\s*"([0-9T:.+Z-]+)"\s*,\s*'
    rb'(?:"ordinal"\s*:\s*-?(?:0|[1-9][0-9]*)\s*,\s*)?)?'
    rb'"type"\s*:\s*"([a-z_0-9]+)"\s*,\s*'
    rb'(?:"timestamp"\s*:\s*"([0-9T:.+Z-]+)"\s*,\s*)?"payload"\s*:\s*(?=\{)')
_HOST_STRUCTURE = re.compile(rb'"[^"\\]*(?:\\.[^"\\]*)*"|[{}\[\]"]')
_RESPONSE_METADATA = re.compile(rb'\s*,\s*"metadata"\s*:\s*(?=\{)')


def _opaque_object_end(line, start):
    """Find the end of an object without decoding any of its quoted bytes."""
    closing = []
    for token in _HOST_STRUCTURE.finditer(line, start):
        char = line[token.start():token.start() + 1]
        if char == b'"':
            if token.end() == token.start() + 1:
                break
            continue
        if char in (b'{', b'['):
            closing.append(b'}' if char == b'{' else b']')
        elif not closing or char != closing.pop():
            break
        elif not closing:
            return token.end()
    raise ValueError("invalid Codex event envelope")


def _host_header(line):
    header = _HOST_HEADER.match(line)
    if not header or (header[1] and header[3]):
        raise ValueError("invalid Codex event header")
    end = _opaque_object_end(line, header.end())
    if header[2] == b"response_item":
        metadata = _RESPONSE_METADATA.match(line, end)
        if metadata:
            end = _opaque_object_end(line, metadata.end())
    if line[end:].strip() != b'}':
        raise ValueError("invalid Codex event envelope")
    return header[2], (header[1] or header[3] or b'').decode("ascii")


def _host_observation(root, state, item, ref):
    """Read only host identity and turn metadata; never return transcript content."""
    import run_evidence as E
    import run_tasks
    host = item.get("host_executor_id")
    if item["status"] != "completed" or not host or item.get("routing_runtime") != "codex":
        raise ValueError("binding requires a completed Codex host dispatch")
    start, end = (R._timestamp(item[key]) for key in ("requested_at", "completed_at"))
    tasks = run_tasks._tasks(state)
    if tasks and (start < R._timestamp(tasks[-1]["started_at"])
                  or tasks[-1]["ended_at"] and end > R._timestamp(tasks[-1]["ended_at"])):
        raise ValueError("dispatch does not belong to the current task")
    if not isinstance(ref, str) or ref not in state["artifacts"] or "/artifacts/models/" not in ref:
        raise ValueError("expected a registered models observation from this run")
    report = E.read_report(root, state["run_id"], ref, kind="models")
    reported = R._timestamp(report["recorded_at"])
    if tasks and tasks[-1]["ended_at"] and reported > R._timestamp(tasks[-1]["ended_at"]):
        raise ValueError("observation report does not belong to the current task")
    payload = report["payload"]
    groups = [group for group in payload.values() if isinstance(group, dict)
              and group.get("host_executor_id") == host] if isinstance(payload, dict) else []
    if len(groups) != 1:
        raise ValueError("expected one observation group for this host executor")
    group = groups[0]
    session = group.get("host_session_id")
    if not isinstance(session, str) or str(uuid.UUID(session)) != session:
        raise ValueError("invalid host session identity")
    home = Path.home()
    source = Path(group.get("metadata_source", ""))
    if not source.is_relative_to(home / ".codex/sessions") or not source.match("rollout-*-" + session + ".jsonl"):
        raise ValueError("expected a local Codex session transcript for this session ID")
    source = E._local(home, str(source.relative_to(home)))
    if not source.is_file():
        raise ValueError("host session evidence unavailable")
    rows = group.get("turn_context_evidence")
    if not isinstance(rows, list):
        raise ValueError("per-turn host observations are required")
    selected = [row for row in rows if isinstance(row, dict) and start <= R._timestamp(row.get("recorded_at")) <= end]
    if len(selected) != 1:
        raise ValueError("host observation is missing or ambiguous for the dispatch window")
    row = selected[0]
    at = R._timestamp(row["recorded_at"])
    if at > reported:
        raise ValueError("host observation report predates its turn")
    if any(other["id"] != item["id"] and other.get("host_executor_id") == host
           and R._timestamp(other["requested_at"]) <= at
           and (not other.get("completed_at") or at <= R._timestamp(other["completed_at"]))
           for other in state["role_dispatches"]):
        raise ValueError("host observation belongs to overlapping dispatches")
    matches = 0
    with source.open("rb") as stream:
        first = stream.readline()
        if _host_header(first)[0] != b"session_meta":
            raise ValueError("expected a host session metadata header")
        meta = json.loads(first)
        identity = meta.get("payload") if isinstance(meta, dict) else None
        if not isinstance(identity, dict) or meta.get("type") != "session_meta" or identity.get("id") != session or host not in (
                identity.get("agent_path"), identity.get("id")):
            raise ValueError("host session metadata does not match the dispatch")
        for line in stream:
            kind, timestamp = _host_header(line)
            if kind != b"turn_context" or not start <= R._timestamp(timestamp) <= end:
                continue
            matches += 1
            if timestamp != row["recorded_at"] or row.get("record_sha256") != hashlib.sha256(line).hexdigest():
                raise ValueError("turn metadata or original record digest does not match")
            data = json.loads(line)["payload"]
            if data.get("model") != row.get("model") or data.get("effort") != row.get("effort"):
                raise ValueError("turn metadata or original record digest does not match")
    if matches != 1:
        raise ValueError("expected exactly one original host turn in the dispatch window")
    model, effort = _model(row.get("model")), _effort(row.get("effort"))
    if model in {"inherit", "unknown"} or effort in {"inherit", "unknown"} or any(
            item[key] not in {"unknown", value} for key, value in (("actual_model", model), ("actual_effort", effort))):
        raise ValueError("host observation is unknown or conflicts with recorded feedback")
    return {"dispatch_id": item["id"], "host_executor_id": host, "host_session_id": session,
            "observation_ref": ref, "observation_sha256": hashlib.sha256(E._local(Path(root).resolve(), ref).read_bytes()).hexdigest(),
            "report_recorded_at": report["recorded_at"], "record_sha256": row["record_sha256"], "observed_at": row["recorded_at"],
            "actual_model": model, "actual_effort": effort}


def bind_host_observation(project_root, run_id, owner_token, dispatch_id, observation_ref):
    """Append verified feedback without reopening or modifying the dispatch."""
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        item = _ticket(state, dispatch_id)
        if "unknown" not in (item["actual_model"], item["actual_effort"]):
            raise ValueError("closed dispatch already has complete host feedback")
        seen = _host_observation(project_root, state, item, observation_ref)
        bindings = state.setdefault("dispatch_observations", {})
        if dispatch_id in bindings:
            previous = bindings[dispatch_id]
            if previous != dict(seen, registered_at=previous["registered_at"]):
                raise ValueError("cannot replace registered host observation")
            return deepcopy(previous)
        now = R._now()
        if R._timestamp(now) < max(R._timestamp(item["completed_at"]), R._timestamp(seen["report_recorded_at"])):
            raise ValueError("observation registration clock moved backwards")
        binding = bindings[dispatch_id] = dict(seen, registered_at=now)
        state["updated_at"] = now
        R._atomic(path, state)
        return deepcopy(binding)


def effective_feedback(root, state, item):
    binding = state.get("dispatch_observations", {}).get(item["id"])
    if not binding:
        return item.get("actual_model"), item.get("actual_effort")
    seen = _host_observation(root, state, item, binding["observation_ref"])
    if binding != dict(seen, registered_at=binding["registered_at"]):
        raise ValueError("registered host evidence changed")
    return seen["actual_model"], seen["actual_effort"]


def validate_direct(state):
    """Check the caller's direct declaration without changing execution history."""
    if state.get("role_events") or state.get("role_dispatches"):
        raise ValueError("observed role work cannot be relabeled direct")


def confirm_direct(project_root, run_id, owner_token):
    """Caller confirms the completed batch had no actual role delegation."""
    with R._write_guard(project_root) as base:
        path, state = _owned(base, run_id, owner_token)
        validate_direct(state)
        if state.get("role_execution") != "direct":
            state["role_execution"] = "direct"
            state["updated_at"] = R._now()
            R._atomic(path, state)
        return {"run_id": run_id, "role_execution": "direct"}


def summary(project_root, run_id=None):
    state = R.status(project_root, run_id)["state"]
    entries = deepcopy(state.get("role_dispatches", [])) if state else []
    return {"run_id": state["run_id"] if state else run_id, "attempts": entries,
            "supplemental_host_observations": deepcopy(state.get("dispatch_observations", {})) if state else {},
            "actual_models_are_host_reported_only": True, "metrics": M.summary(project_root, run_id)}
