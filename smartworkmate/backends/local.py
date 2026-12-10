from __future__ import annotations

import json
import sys
from pathlib import Path

from smartworkmate.verification.models import SuiteCheck
from smartworkmate.worktree import git, task_key
from smartworkmate.worktree.process import CommandResult, run_command

from .base import BackendResult, ExecutionBackend, ExecutionRequest, failure


def _built_in(name: str, capabilities: tuple[str, ...]) -> dict:
    return {
        "name": name, "kind": "backend", "available": True,
        "executable": sys.executable, "version": None, "status": "ready",
        "guidance": "", "capabilities": list(capabilities),
    }


class LocalCommandBackend(ExecutionBackend):
    name = "local"
    capabilities = ("execute", "argv", "rework")

    def doctor(self, cwd: Path) -> dict:
        return _built_in(self.name, self.capabilities)

    def execute(self, request: ExecutionRequest) -> BackendResult:
        command = request.task.command
        if not command or not command[0]:
            return failure("The local backend requires a command argv on the task.")
        result = run_command(
            command, cwd=request.worktree.path, timeout=self.timeout_seconds,
            extra_env={
                "SMARTWORKMATE_ATTEMPT": str(request.attempt),
                "SMARTWORKMATE_TASK_ID": request.worktree.task_id,
                "SMARTWORKMATE_COUNTEREXAMPLE": json.dumps(
                    request.counterexample(), ensure_ascii=False,
                ),
            },
        )
        return BackendResult(result, retryable=result.error is None)


class ScriptedDemoBackend(ExecutionBackend):
    name = "demo"
    capabilities = ("execute", "fail_rework_pass", "tamper_detect", "pass_immediately")

    def doctor(self, cwd: Path) -> dict:
        return _built_in(self.name, self.capabilities)

    @staticmethod
    def _module(task_id: str) -> str:
        return f"swm_demo_{task_key(task_id)[:12]}"

    @classmethod
    def acceptance(cls, task_id: str) -> tuple[str, list[SuiteCheck]]:
        module = cls._module(task_id)
        return (
            f"using python;\ntest {module}.answer as answer;\ngiven {{}}\n"
            "expect {\n  answer() == 42;\n}\n",
            [SuiteCheck(
                title="Demo returns 42", command=[
                    sys.executable, "-c", f"from {module} import answer; print(answer())",
                ],
                regex=r"^42\s*$", stream="stdout",
            )],
        )

    @classmethod
    def matches_default_acceptance(cls, task_id: str, source: str, checks: list[SuiteCheck]) -> bool:
        if len(checks) != 1:
            return False
        demo_source, (demo_check,) = cls.acceptance(task_id)
        check, = checks
        # The implicitly generated command retains the Python path used at creation.
        command = [sys.executable, *(check.command or [])[1:]]
        return (
            source == demo_source.rstrip()
            and check.model_copy(update={"command": command}) == demo_check
        )

    def execute(self, request: ExecutionRequest) -> BackendResult:
        scenario = request.task.demo_scenario
        if scenario is None:
            # Ordinary tasks using this backend check the current worktree as-is.
            return BackendResult(CommandResult(0, "", ""))
        root = request.worktree.path
        if scenario == "tamper_detect":
            relative = f"tests/swm_tamper_{task_key(request.worktree.task_id)[:12]}.py"
            content = "# Demo modification of a frozen test path.\n"
        else:
            relative = f"{self._module(request.worktree.task_id)}.py"
            answer = 41 if scenario == "fail_rework_pass" and request.attempt == 1 else 42
            content = f"def answer():\n    return {answer}\n"
        path = root / relative
        if path.resolve() != path:
            return failure(f"Demo file is redirected: {relative}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        if git(root, "status", "--porcelain", "--", relative):
            git(root, "add", "--", relative)
            git(root, "-c", "user.name=SmartWorkmate Demo",
                "-c", "user.email=demo@smartworkmate.local", "-c", "commit.gpgSign=false",
                "commit", "-m", f"Demo {scenario} attempt {request.attempt}",
                discard_hooks=True)
        return BackendResult(CommandResult(0, f"Committed {relative} in the task worktree.", ""))
