"""Execute authorized foreground checks with timing, classification and evidence.

No shell expansion, model calls, git policy or QA gate decisions are implicit.
"""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import tempfile
import time

import run_evidence as E
import run_state as R
import operation_metrics as O

INTENTS = {"test", "search", "locate", "reproduce", "check", "baseline", "visual"}
RESULTS = {"success", "search_no_match", "path_lookup_failure", "reproduction_nonzero",
           "test_failure", "command_failure", "command_unavailable", "timeout", "interrupted"}
REVIEW_RESULTS = {"environment_failure", "fixture_failure", "regression_failure"}
_OPERATIONAL_KEYS = {"PWD", "SHLVL", "_", "PATH", "NODE_ENV", "NODE_OPTIONS", "PYTHONPATH", "LANG",
                     "LC_ALL", "LC_COLLATE", "LC_CTYPE", "LC_MESSAGES", "LC_MONETARY", "LC_NUMERIC", "LC_TIME"}


def _python_cache_prefix(project_root):
    if project_root is None:
        raise ValueError("python_source requires project root")
    identity = hashlib.sha256(str(Path(project_root).resolve(strict=True)).encode()).hexdigest()
    prefix = Path(tempfile.gettempdir()) / ("pipeline-python-source-" + identity)
    if prefix.exists() or prefix.is_symlink():
        raise ValueError("python_source bytecode isolation prefix must not exist")
    return str(prefix)


def child_environment(owner, context=None, *, project_root=None):
    """Build the actual child environment; never replay a recorded environment.

    stable_host removes only the documented per-invocation host tool-call ID.
    The profile remains in the evidence context, so strict proofs cannot upgrade.
    """
    context = E._environment(context or {"scope": "local"})
    profile = context.get("pipeline_execution_profile")
    if profile is not None and profile != "stable_host":
        raise ValueError("unsupported pipeline execution profile")
    child = {k: v for k, v in os.environ.items()
             if k != "PIPELINE_OWNER_TOKEN" and (not owner or owner not in v)}
    if profile == "stable_host":
        child.pop("CODEX_TOOL_CALL_ID", None)
    if E.input_profile(context) == "python_source":
        child["PYTHONDONTWRITEBYTECODE"] = "1"
        child["PYTHONPYCACHEPREFIX"] = _python_cache_prefix(project_root)
    return child


def environment_diagnostics(child_env):
    """Private-value diagnostics, separate from the strict full environment identity."""
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return {"schema": 1,
            "operational": {key: digest(value) for key, value in child_env.items() if key in _OPERATIONAL_KEYS},
            "other_sha256": digest({key: value for key, value in child_env.items() if key not in _OPERATIONAL_KEYS})}


def environment_changes(previous, current):
    """Report only fixed operational names or one aggregate unknown category."""
    for item in (previous, current):
        if (not isinstance(item, dict) or item.get("schema") != 1
                or not isinstance(item.get("operational"), dict)
                or set(item["operational"]) - _OPERATIONAL_KEYS
                or not isinstance(item.get("other_sha256"), str)):
            return {"status": "unknown"}
    return {"status": "known", "changed_keys": sorted(key for key in _OPERATIONAL_KEYS
            if previous["operational"].get(key) != current["operational"].get(key)),
            "other_environment_changed": previous["other_sha256"] != current["other_sha256"]}


def classify_result(exit_code, intent, error=None):
    if intent not in INTENTS or type(exit_code) is not int:
        raise ValueError("invalid command intent or exit code")
    if error in {"command_unavailable", "timeout", "interrupted"}:
        return error
    if error is not None:
        raise ValueError("unknown execution error")
    if exit_code == 0:
        return "success"
    if exit_code < 0:
        return "interrupted"
    if intent == "search" and exit_code == 1:
        return "search_no_match"
    return {"test": "test_failure", "locate": "path_lookup_failure",
            "reproduce": "reproduction_nonzero", "baseline": "test_failure"}.get(intent, "command_failure")


def _workdir(root, cwd=None):
    relative = "." if cwd is None else cwd
    path = E._local(root, relative)
    if not path.is_dir():
        raise ValueError("check cwd must be an existing project directory")
    return path


def inspect_resources(project_root, write_paths=None, protected_paths=None):
    """Compare declarations only; no service/process health or copy validation."""
    for paths in (write_paths, protected_paths):
        if paths is not None:
            E.write_paths_conflict(project_root, paths, [])
    status = "not_declared"
    if protected_paths:
        status = "unknown_writes" if write_paths is None else "conflict" if E.write_paths_conflict(
            project_root, write_paths, protected_paths) else "disjoint"
    return {"basis": "declared resources only", "status": status,
            "safe_to_execute": status not in {"unknown_writes", "conflict"}}


def inspect_runner(project_root, argv, *, cwd=None, write_paths=None, protected_paths=None,
                   environment=None):
    """Read-only executable/cwd preflight, no process and no environment dump."""
    root = Path(project_root).resolve(strict=True)
    directory = _workdir(root, cwd)
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a or "\0" in a for a in argv):
        raise ValueError("argv must be a nonempty list of arguments")
    env = _environment(directory, argv, child_environment(None, environment, project_root=root), environment, project_root=root)
    return {"cwd": directory.relative_to(root).as_posix(), "executable": env["executable"],
            "available": env["executable_sha256"] != "unavailable",
            "resources": inspect_resources(root, write_paths, protected_paths)}


def _environment(root, argv, child_env, context, *, project_root=None):
    if E.input_profile(context) == "python_source":
        if child_env.get("PYTHONPYCACHEPREFIX") != _python_cache_prefix(project_root):
            raise ValueError("python_source bytecode isolation environment mismatch")
        for argument in argv[1:]:
            if argument in {"-c", "-m", "--"} or not argument.startswith("-"):
                break
            if argument.startswith("--") or any(flag in argument[1:] for flag in "EIX"):
                raise ValueError("python_source requires Python flags that honor its environment")
    # PATH entries (including the empty entry) are relative to the child's cwd.
    search_path = os.pathsep.join(str(root / part) if not Path(part).is_absolute() else part
                                  for part in child_env.get("PATH", os.defpath).split(os.pathsep))
    candidate = str(root / argv[0]) if os.sep in argv[0] and not Path(argv[0]).is_absolute() else argv[0]
    executable = shutil.which(candidate, path=search_path)
    try:
        identity = hashlib.sha256(Path(executable).read_bytes()).hexdigest() if executable else "unavailable"
    except OSError:
        identity = "unavailable"
    result = {"process_env_sha256": hashlib.sha256(json.dumps(child_env, sort_keys=True).encode()).hexdigest(),
            "executable": str(Path(executable).resolve()) if executable else argv[0],
            "executable_sha256": identity,
            **{f"context:{k}": v for k, v in E._environment(context or {"scope": "local"}).items()}}
    if project_root is not None and root != project_root:
        result["working_directory"] = root.relative_to(project_root).as_posix()
    return result


def _claim(root, run_id, owner, name, write_paths, *, testing=True, activation=False, activation_context=None):
    with R._write_guard(root) as base:
        path, state = R._load_owned(base, run_id, owner)
        command = _claim_state(root, run_id, state, name, write_paths, testing=testing, activation=activation,
                               activation_context=activation_context)
        state["updated_at"] = R._now()
        R._atomic(path, state)
        return command


def _claim_state(root, run_id, state, name, write_paths, *, testing=True, activation=False, activation_context=None):
    """Shared claim mutation; caller holds the owned run's write guard."""
    if state["status"] != "running":
        raise ValueError("check requires an active owned run")
    R.require_not_waiting(state)
    import run_policy
    run_policy.require(root, state)
    if write_paths:
        import review_control
        review_control.require_source_write(root, state, write_paths)
    command = None
    if activation:
        import project_release_gate
        import review_control
        review_control.validate_pre_activation(root, state, generic_check=True)
        command = project_release_gate.activation_command(root, state, name, activation_context)
    E.write_paths_conflict(root, write_paths, [])
    claims = state.setdefault("running_checks", [])
    if any(c["name"] == name or E.write_paths_conflict(root, write_paths, c["write_paths"]) for c in claims):
        raise ValueError("check resources conflict; wait or declare verified isolated write paths")
    report = E._local(root, f"tmp/pipeline/runs/{run_id}/artifacts/check/{name}.json")
    if report.exists():
        raise FileExistsError("check report exists; choose a new round/name")
    if not claims:
        state["check_previous_progress"] = {k: state.get(k, "execution") for k in ("stage", "activity")}
    if testing and (state["stage"], state.get("activity")) != ("checking", "testing"):
        state.update(stage="checking", activity="testing")
        state["history"].append(R._event(state, "transition", R._now()))
    claims.append({"name": name, "write_paths": write_paths, "started_at": R._now()})
    return command


def _release_state(state, name):
    state["running_checks"] = [c for c in state.get("running_checks", []) if c["name"] != name]
    if not state["running_checks"]:
        previous = state.pop("check_previous_progress", None)
        if previous and (state["stage"], state.get("activity")) == ("checking", "testing"):
            changed = any(state.get(k) != v for k, v in previous.items())
            state.update(previous)
            if changed:
                state["history"].append(R._event(state, "transition", R._now()))


def _release(root, run_id, owner, name):
    with R._write_guard(root) as base:
        path, state = R._load_owned(base, run_id, owner)
        _release_state(state, name)
        state["updated_at"] = R._now()
        R._atomic(path, state)


def _stop(process):
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif process.poll() is None:
            process.kill()
    except ProcessLookupError:
        pass
    process.wait()


def _reuse_decision(root, run_id, owner_token, *, command, scope, intent, directory, env,
                    diagnostics, coverage, reuse_from=None, impact_covered=False):
    """One strict decision shared by execution and read-only inspection."""
    decision = {"reason": "impact_not_confirmed" if impact_covered is not True else "no_matching_check"}
    if impact_covered is not True:
        return False, reuse_from, decision
    owned = R.status(root, run_id)["state"]
    R._owned(owned, run_id, owner_token)
    latest = None
    for candidate in reversed(owned["artifacts"]):
        if "/artifacts/check/" not in candidate:
            continue
        try:
            proof = E.read_report(root, run_id, candidate, kind="check")["payload"]
            if (proof.get("command") == command and proof.get("scope") == scope
                    and proof.get("intent", "test") == intent
                    and proof.get("cwd", ".") == directory.relative_to(root).as_posix()):
                latest = candidate
                break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    reuse_from = reuse_from or latest
    if not reuse_from:
        return False, None, decision
    decision = {"source": reuse_from, "reason": "unconfirmed_evidence"}
    try:
        old = E.read_report(root, run_id, reuse_from, kind="check")["payload"]
        if env["executable_sha256"] == "unavailable":
            verdict = {"reusable": False, "reason": "executable_unconfirmed"}
        elif (old.get("scope") != scope or old.get("intent", "test") != intent
              or old.get("cwd", ".") != directory.relative_to(root).as_posix()):
            verdict = {"reusable": False, "reason": "scope_or_intent_changed"}
        else:
            verdict = None
            if latest and latest != reuse_from:
                newer = E.read_report(root, run_id, latest, kind="check")["payload"]
                current = E.reusable_check(root, run_id, latest, command=command, environment=env,
                                           impact_covered=True, coverage=newer.get("coverage"))
                if not current["reusable"]:
                    verdict = {"reusable": False, "reason": "superseded_observation"}
                    decision.update(latest_source=latest, latest_reason=current["reason"])
                    if current["reason"] == "command_or_environment_changed":
                        decision["environment_changes"] = environment_changes(
                            newer.get("observed_environment_diagnostics"), diagnostics)
            if verdict is None:
                verdict = E.reusable_check(root, run_id, reuse_from, command=command, environment=env,
                                           impact_covered=True, coverage=coverage)
        decision["reason"] = verdict["reason"]
        if verdict["reason"] == "command_or_environment_changed":
            decision["environment_changes"] = environment_changes(
                old.get("observed_environment_diagnostics"), diagnostics)
        return verdict["reusable"], reuse_from, decision
    except (OSError, ValueError, KeyError, TypeError):
        return False, reuse_from, decision


def inspect_reuse(project_root, run_id, *, argv, scope, intent="test", environment=None,
                  coverage=None, cwd=None, impact_covered=False):
    """Read-only strict reuse diagnosis; never execute, claim or record a PASS."""
    root = Path(project_root).resolve(strict=True)
    before = R.status(root, run_id)
    state = before["state"]
    if state is None:
        raise ValueError("existing run required for reuse inspection")
    owner = state["owner_token"]
    directory = _workdir(root, cwd)
    if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a or "\0" in a for a in argv):
        raise ValueError("argv must be a nonempty list of arguments")
    classify_result(0, intent)
    command = shlex.join(argv)
    if owner in command:
        raise ValueError("owner token cannot be passed to a command")
    coverage = E.coverage_labels(coverage)
    E.fingerprint(root, scope, environment)
    child_env = child_environment(owner, environment, project_root=root)
    env = _environment(directory, argv, child_env, environment, project_root=root)
    reusable, _, decision = _reuse_decision(root, run_id, owner, command=command, scope=scope,
        intent=intent, directory=directory, env=env, diagnostics=environment_diagnostics(child_env),
        coverage=coverage, impact_covered=impact_covered)
    # Do not expose report paths, hashes, commands, contexts or arbitrary env keys.
    result = {"reusable": reusable, "reason": decision["reason"],
              "next_action": "revalidate_at_execution" if reusable else
                  "confirm_impact_scope" if decision["reason"] == "impact_not_confirmed" else
                  "inspect_environment_without_replaying" if decision.get("environment_changes") else
                  "execute_affected_check",
              "notice": "Read-only current evidence diagnosis, not acceptance or permission to skip execution guards."}
    for key in ("environment_changes", "latest_reason"):
        if key in decision:
            result[key] = decision[key]
    if R.status(root, run_id) != before:
        raise ValueError("run changed during reuse inspection; recheck")
    return result


def validate_request(root, owner, *, argv, scope, intent="test", environment=None,
                     write_paths=None, timeout=None, cwd=None, protected_paths=None):
    """Validate local arguments without reading check inputs or launching a process."""
    directory = _workdir(root, cwd)
    if (not isinstance(argv, list) or not argv
            or any(not isinstance(a, str) or not a or "\0" in a for a in argv)):
        raise ValueError("argv must be a nonempty list of arguments")
    if not isinstance(scope, list) or not scope:
        raise ValueError("nonempty scope required")
    for path in scope:
        E._local(root, path)
    classify_result(0, intent)
    if timeout is not None and (type(timeout) not in (int, float) or not 0 < timeout < float("inf")):
        raise ValueError("timeout must be a finite positive duration")
    if environment is not None:
        E._environment(environment or {"scope": "local"})
    inspect_resources(root, write_paths, protected_paths)
    if owner in shlex.join(argv):
        raise ValueError("owner token cannot be passed to a command")
    return directory


def execute_check(project_root, run_id, owner_token, name, *, argv, scope, intent="test",
                  environment=None, write_paths=None, timeout=None, reuse_from=None, impact_covered=False,
                  coverage=None, cwd=None, protected_paths=None, _before_launch=None):
    """Automatically time one whole check call, including cache decisions."""
    import run_policy
    R.require_not_waiting(run_policy.require_owned(project_root, run_id, owner_token))
    return O.call(project_root, run_id, owner_token, "locate" if intent in {"search", "locate"} else "verify", name,
                  _execute_check, project_root, run_id, owner_token, name, argv=argv, scope=scope, intent=intent,
                  environment=environment, write_paths=write_paths, timeout=timeout, reuse_from=reuse_from,
                  impact_covered=impact_covered, coverage=coverage, cwd=cwd, protected_paths=protected_paths,
                  _before_launch=_before_launch,
                  result_status=lambda result: "reused" if result["reused"] else "executed"
                  if result["result_class"] in {"success", "search_no_match", "reproduction_nonzero"} else "failed")


def _execute_check(project_root, run_id, owner_token, name, *, argv, scope, intent="test",
                   environment=None, write_paths=None, timeout=None, reuse_from=None, impact_covered=False,
                   coverage=None, cwd=None, protected_paths=None, _before_launch=None):
    """One call handles a check; callers still authorize command and impact scope.

    Unknown writes serialize cooperating checks. Timeout ends our POSIX process
    group. Commands must stay in the foreground; this is not a service runner.
    """
    root = Path(project_root).resolve(strict=True)
    directory = validate_request(root, owner_token, argv=argv, scope=scope, intent=intent,
                                 environment=environment, write_paths=write_paths, timeout=timeout,
                                 cwd=cwd, protected_paths=protected_paths)
    E._label(name)
    coverage = E.coverage_labels(coverage)
    before = E.fingerprint(root, scope, environment)
    child_env = child_environment(owner_token, environment, project_root=root)
    env = _environment(directory, argv, child_env, environment, project_root=root)
    diagnostics = environment_diagnostics(child_env)
    command = shlex.join(argv)
    reusable, reuse_from, decision = _reuse_decision(root, run_id, owner_token,
        command=command, scope=scope, intent=intent, directory=directory, env=env,
        diagnostics=diagnostics, coverage=coverage, reuse_from=reuse_from, impact_covered=impact_covered)
    if reusable:
        path = E.write_report(root, run_id, owner_token, "check_reuse", name,
                              {"source": reuse_from, "coverage": coverage, "reuse_decision": decision})
        return {"report": reuse_from, "reuse_report": path, "reused": True,
                "exit_code": 0, "result_class": "success", "seconds": 0.0, "reuse_decision": decision}
    if not inspect_resources(root, write_paths, protected_paths)["safe_to_execute"]:
        raise ValueError("declared resources only: protected paths conflict or check write paths are unknown")
    activation = "release_activation" in coverage
    guarded_command = _claim(root, run_id, owner_token, name, write_paths,
                             testing=intent not in {"search", "locate"}, activation=activation,
                             activation_context={"argv": argv, "cwd": cwd or ".", "environment": environment} if activation else None)
    process, interrupted = None, None
    try:
        relative = f"tmp/pipeline/runs/{run_id}/artifacts/logs/{name}.log"
        log = E._local(root, relative)
        log.parent.mkdir(parents=True, exist_ok=True)
        started_at, start = R._now(), time.monotonic()
        error = None
        with log.open("x", encoding="utf-8") as stream:
            if _before_launch is not None:
                _before_launch()
            try:
                process = subprocess.Popen(guarded_command or argv, cwd=directory, env=child_env, stdin=subprocess.DEVNULL,
                                           stdout=stream, stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
                try:
                    exit_code = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    _stop(process)
                    exit_code, error = process.returncode, "timeout"
                else:
                    # A foreground check must not leave descendants holding its resources.
                    _stop(process)
            except OSError as exc:
                if process is None:
                    stream.write(f"Launch failed: {type(exc).__name__}\n")
                    exit_code, error = 127, "command_unavailable"
                else:
                    stream.write(f"Process observation failed: {type(exc).__name__}\n")
                    exit_code, error, interrupted = -1, "interrupted", exc
            except BaseException as exc:
                if process is not None:
                    _stop(process)
                exit_code, error, interrupted = -1, "interrupted", exc
        seconds, finished_at = time.monotonic() - start, R._now()
        try:
            stable = (env["executable_sha256"] != "unavailable" and E.fingerprint(root, scope, environment) == before
                      and _workdir(root, cwd) == directory
                      and _environment(directory, argv, child_env, environment, project_root=root) == env)
        except (OSError, ValueError):
            stable = False
        result_class = classify_result(exit_code, intent, error)
        log_bytes = log.read_bytes()
        timing = {}
        if interrupted is not None and process is not None and process.returncode is not None:
            timing["process_exit_code"] = process.returncode
        if "release_activation" in coverage:
            from release_timing import reported_stages
            stages = reported_stages(log_bytes, seconds)
            if stages:
                timing["release_reported_stage_seconds"] = stages
        path = E.write_report(root, run_id, owner_token, "check", name,
                              {"command": command, "argv": argv, "intent": intent, "result_class": result_class,
                               "scope": scope, "fingerprint": before, "environment": env, "coverage": coverage,
                               "observed_environment_diagnostics": diagnostics,
                               "cwd": directory.relative_to(root).as_posix(),
                               "inputs_stable": stable, "exit_code": exit_code, "seconds": seconds,
                               "reuse_decision": decision,
                               "started_at": started_at, "finished_at": finished_at, "log_path": relative,
                               "log_sha256": hashlib.sha256(log_bytes).hexdigest(), **timing})
        if interrupted is not None:
            raise interrupted
        result = {"report": path, "reused": False, "exit_code": exit_code, "result_class": result_class,
                  "seconds": seconds, "inputs_stable": stable, "reuse_decision": decision}
        if decision.get("reason") == "impact_not_confirmed":
            result["reuse_hint"] = "Pass --impact-covered when scope covers all affected paths so unchanged checks can be reused."
        return result
    finally:
        if process is not None and process.poll() is None:
            _stop(process)
        _release(root, run_id, owner_token, name)


def review_check(project_root, run_id, owner_token, name, source, result_class, reason):
    """Append a reasoned diagnosis without rewriting the observed exit or QA gate."""
    original = E.read_report(project_root, run_id, source, kind="check")["payload"]
    if (original.get("exit_code") == 0 or result_class not in REVIEW_RESULTS
            or not isinstance(reason, str) or not reason.strip()):
        raise ValueError("failure review requires a nonzero check, supported diagnosis and reason")
    return E.write_report(project_root, run_id, owner_token, "check_review", name,
                          {"source": source, "result_class": result_class, "reason": reason})


def check_summary(project_root, run_id=None):
    state = R.status(project_root, run_id)["state"]
    result = {"run_id": state["run_id"] if state else run_id, "executed": 0, "reused": 0,
              "by_result_class": {}, "by_raw_result_class": {}, "reviews": 0, "inherited": 0, "unconfirmed": 0}
    checks, reviews = {}, {}
    for path in state.get("artifacts", []) if state else []:
        if not any(f"/artifacts/{kind}/" in path for kind in ("check", "check_reuse", "check_review")):
            continue
        try:
            report = E.read_report(project_root, state["run_id"], path)
            if report["kind"] == "check_reuse":
                E.read_report(project_root, state["run_id"], report["payload"]["source"], kind="check")
                result["reused"] += 1
            elif report["kind"] == "check_review":
                payload = report["payload"]
                original = E.read_report(project_root, state["run_id"], payload["source"], kind="check")["payload"]
                if original.get("exit_code") == 0 or payload["result_class"] not in REVIEW_RESULTS or not payload.get("reason"):
                    raise ValueError("unconfirmed failure review")
                reviews[payload["source"]] = payload["result_class"]
                result["reviews"] += 1
            else:
                if report["payload"].get("inherited_from"):
                    E.validate_lineage(project_root, report["payload"])
                    result["inherited"] += 1
                    continue
                category = report["payload"].get("result_class", "unclassified")
                if category not in RESULTS:
                    category = "unclassified"
                checks[path] = category
        except (OSError, ValueError, KeyError, TypeError):
            result["unconfirmed"] += 1
    result["executed"] = len(checks)
    for path, raw in checks.items():
        category = reviews.get(path, raw)
        result["by_result_class"][category] = result["by_result_class"].get(category, 0) + 1
        result["by_raw_result_class"][raw] = result["by_raw_result_class"].get(raw, 0) + 1
    return result
