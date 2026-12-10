#!/usr/bin/env python3
"""Read-only role preference resolver. Never starts models or saves files."""
import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_config import (ROLES, claude_role_parameters, codex_spawn_parameters,
                          gemini_subagent_parameters, orca_worker_parameters,
                          read_document, read_layer, resolve, routine_release_execution, select_task_route)  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", choices=("codex", "claude", "gemini", "orca"), required=True)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    parser.add_argument("--personal", type=Path, default=Path.home() / ".config/pipeline-standard/models.json")
    parser.add_argument("--temporary", help="session-only role object as JSON; never persisted")
    parser.add_argument("--read", action="store_true", help="read project document and revision instead of resolving")
    parser.add_argument("--role", choices=sorted(ROLES), help="return only the role being delegated")
    parser.add_argument("--compact", action="store_true", help="compact JSON for agent handoff")
    parser.add_argument("--host-evidence", type=Path, help="current host capability JSON; requires --role; previews parameters only")
    parser.add_argument("--task-kind", help="task type for an explicitly configured role route")
    parser.add_argument("--risk", choices=("low", "medium", "high", "unknown"), default="unknown")
    parser.add_argument("--complexity", choices=("simple", "moderate", "complex", "unknown"), default="unknown")
    parser.add_argument("--routine-release", action="store_true", help="plan one executor for a confirmed routine release")
    parser.add_argument("--current-model", help="observed main-session model for --routine-release")
    parser.add_argument("--current-effort", help="observed main-session reasoning effort for --routine-release")
    args = parser.parse_args()
    try:
        project = args.project / "pipeline.models.json"
        routing_requested = args.task_kind is not None or args.risk != "unknown" or args.complexity != "unknown"
        if args.routine_release and (args.runtime != "codex" or args.role != "releaser" or args.read
                                     or routing_requested or args.temporary is not None):
            raise ValueError("--routine-release requires Codex releaser without task-route or model overrides")
        if not args.routine_release and (args.current_model is not None or args.current_effort is not None):
            raise ValueError("--current-model and --current-effort require --routine-release")
        if routing_requested and (args.role is None or args.task_kind is None):
            raise ValueError("task routing requires both --role and --task-kind")
        if args.host_evidence is not None and args.role is None:
            raise ValueError("--host-evidence requires --role")
        if args.read and (args.role is not None or args.host_evidence is not None):
            raise ValueError("--read cannot select or plan a role")
        if args.read:
            if args.temporary is not None:
                raise ValueError("--read does not accept --temporary")
            document, revision = read_document(project)
            result = {"document": document, "revision": revision, "path": str(project)}
        else:
            temporary = json.loads(args.temporary) if args.temporary is not None else None
            if args.temporary is not None and not isinstance(temporary, dict):
                raise ValueError("temporary roles must be an object")
            result = resolve(args.runtime, args.personal, project, temporary)
            if args.role is not None:
                if args.role not in result["roles"]:
                    raise ValueError(f"no preference for role {args.role}")
                result = {"runtime": args.runtime, "role": args.role, **result["roles"][args.role]}
                if routing_requested:
                    result.update(select_task_route(args.role, result["preference"], task_kind=args.task_kind,
                                                    risk=args.risk, complexity=args.complexity))
                host = None
                if args.host_evidence is not None:
                    host = json.loads(args.host_evidence.read_text(encoding="utf-8"))
                    if not isinstance(host, dict):
                        raise ValueError("host evidence must be an object")
                if args.routine_release:
                    result["release_execution"] = routine_release_execution(
                        result["preference"], current_model=args.current_model,
                        current_effort=args.current_effort, host=host)
                elif host is not None:
                    converters = {
                        "codex": codex_spawn_parameters,
                        "claude": claude_role_parameters,
                        "gemini": gemini_subagent_parameters,
                        "orca": orca_worker_parameters,
                    }
                    result["launch_plan"] = converters[args.runtime](result["preference"], host)
    except (OSError, ValueError) as error:
        print(f"模型配置未加载：{error}", file=sys.stderr)
        return 1
    options = {"separators": (",", ":")} if args.compact else {"indent": 2}
    print(json.dumps(result, ensure_ascii=False, **options))
    return 0


if __name__ == "__main__":
    sys.exit(main())
