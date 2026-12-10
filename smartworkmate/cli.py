from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from smartworkmate.backends import BackendRegistry
from smartworkmate.verification.models import SuiteSpec, TaskCreate
from smartworkmate.verification.service import TaskService
from smartworkmate.verification.store import TaskNotFound


def _repository(parser: argparse.ArgumentParser, *, default: str | None = None) -> None:
    parser.add_argument(
        "--repo-root", type=Path, default=argparse.SUPPRESS if default is None else Path(default),
        help="Repository for tasks and verification (default: current directory)",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="smartworkmate", description="Git-pinned acceptance workbench")
    _repository(parser, default=".")
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="Serve the local control center")
    _repository(serve)
    serve.add_argument("--host", choices=("127.0.0.1", "localhost", "::1"), default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    doctor = commands.add_parser("doctor", help="Probe installed tool and backend versions")
    _repository(doctor)
    doctor.add_argument("--json", action="store_true", help="Print the API result as JSON")

    task = commands.add_parser("task", help="Create, freeze, run or verify tasks")
    _repository(task)
    tasks = task.add_subparsers(dest="action", required=True)
    create = tasks.add_parser("create", help="Create a task from flags or a JSON definition")
    _repository(create)
    create.add_argument("definition", nargs="?", type=Path)
    create.add_argument("--task-id")
    create.add_argument("--title")
    create.add_argument("--description")
    create.add_argument("--backend")
    create.add_argument("--asl-file", type=Path)
    create.add_argument("--suite-file", type=Path)
    create.add_argument("--protected-path", dest="protected_paths", action="append")
    create.add_argument("--max-attempts", type=int)
    create.add_argument("--freeze-fin", action="store_true", default=None)
    create.add_argument("--demo-scenario", choices=("fail_rework_pass", "tamper_detect", "pass_immediately"))
    create.add_argument("--exec", dest="execution_command", nargs=argparse.REMAINDER,
                        help="Local backend argv (place last)")

    list_tasks = tasks.add_parser("list", help="List repository tasks")
    _repository(list_tasks)
    for action in ("freeze", "run", "verify"):
        operation = tasks.add_parser(action)
        _repository(operation)
        operation.add_argument("task_id")
        if action == "freeze":
            operation.add_argument("--unfreeze", action="store_true", help="Release --FIN-- for editing")

    worktree = commands.add_parser("worktree", help="Inspect or safely clean managed worktrees")
    _repository(worktree)
    worktrees = worktree.add_subparsers(dest="action", required=True)
    _repository(worktrees.add_parser("list"))
    prune = worktrees.add_parser("prune", help="Remove stale registrations or a specified clean worktree")
    _repository(prune)
    prune.add_argument("--task-id", help="Clean this task's worktree and retain its branch")
    return parser


def _json(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _from_arguments(args: argparse.Namespace) -> TaskCreate:
    if args.definition:
        payload = json.loads(args.definition.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("A task definition must be a JSON object")
    else:
        payload = {}
    for field in (
        "task_id", "title", "description", "backend", "protected_paths",
        "max_attempts", "freeze_fin", "demo_scenario",
    ):
        if (value := getattr(args, field)) is not None:
            payload[field] = value
    if args.asl_file:
        payload["asl_spec"] = args.asl_file.read_text(encoding="utf-8")
    if args.suite_file:
        suite = json.loads(args.suite_file.read_text(encoding="utf-8"))
        if isinstance(suite, list):
            suite = {"checks": suite}
        payload["suite_checks"] = SuiteSpec.model_validate(suite).checks
    if args.execution_command:
        payload["command"] = args.execution_command
    return TaskCreate.model_validate(payload)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        if args.command == "serve":
            from uvicorn import run

            from smartworkmate.server import create_app

            run(create_app(args.repo_root), host=args.host, port=args.port, proxy_headers=False)
            return 0
        if args.command == "doctor":
            result = BackendRegistry().doctor(args.repo_root.expanduser().resolve(strict=True))
            if args.json:
                _json(result)
            else:
                for tool in result["tools"]:
                    notes = "  ".join(filter(None, (tool["version"], tool["guidance"])))
                    print(f"{tool['name']:<12} {tool['status']:<10} {notes}".rstrip())
            return 0

        service = TaskService(args.repo_root)
        if args.command == "worktree":
            if args.action == "list":
                _json({"worktrees": service.list_worktrees()})
            elif args.task_id:
                _json(service.cleanup(args.task_id))
            else:
                _json({"pruned": service.prune()})
            return 0
        if args.action == "list":
            _json({"tasks": [task.model_dump(mode="json") for task in service.list()]})
            return 0
        if args.action == "create":
            task = service.create(_from_arguments(args))
        elif args.action == "freeze":
            task = service.freeze(args.task_id, freeze=not args.unfreeze)
        else:
            task = service.run(args.task_id, only_verify=args.action == "verify")
        _json(task.model_dump(mode="json"))
        return int(args.action in ("run", "verify") and task.status != "PASSED")
    except (OSError, ValueError, TaskNotFound) as exc:
        print(f"smartworkmate: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
