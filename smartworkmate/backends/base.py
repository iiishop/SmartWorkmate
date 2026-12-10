from __future__ import annotations

import json
import os
import shutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from smartworkmate.verification.models import Attempt, TaskCreate
from smartworkmate.worktree import Worktree
from smartworkmate.worktree.process import CommandResult, excerpt, run_command


@dataclass(frozen=True, slots=True)
class BackendResult:
    command: CommandResult
    retryable: bool = True
    stage_candidate: bool = False


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    task: TaskCreate
    worktree: Worktree
    run_id: str
    attempt: int
    counterexamples: list[Attempt]
    state: dict[str, str] = field(repr=False)
    record: Callable[[str, str], None] = field(repr=False)

    def counterexample(self) -> dict | None:
        if not self.counterexamples:
            return None
        failure = self.counterexamples[-1]
        return {
            "attempt": failure.attempt,
            "message": excerpt(failure.message, 1500),
            "exit_code": failure.exit_code,
            "checks": [
                {"title": check.title, "detail": excerpt(check.detail, 750),
                 "exit_code": check.exit_code}
                for check in failure.checks if check.status == "failed"
            ][:5],
            "stdout": excerpt(failure.stdout, 1000),
            "stderr": excerpt(failure.stderr, 1000),
        }

    def prompt(self, *, commit: bool = True) -> str:
        submission = (
            "Commit the solution in this checkout so the verifier can test and pin its commit."
            if commit else
            "Leave the intended changes in this checkout for SmartWorkmate to commit and verify."
        )
        return (
            f"Task {self.worktree.task_id}, attempt {self.attempt}: {self.task.title}\n"
            f"{self.task.description}\n\n"
            f"Use only the registered checkout {self.worktree.path} on branch "
            f"{self.worktree.branch}. Keep all frozen tests, contracts and acceptance "
            f"inputs intact. {submission}\n\n"
            f"ASL:\n{self.task.asl_spec}\n\n"
            f"Suite: {json.dumps([check.model_dump() for check in self.task.suite_checks], ensure_ascii=False)}\n"
            f"Counterexamples from the previous attempt: {json.dumps(self.counterexample(), ensure_ascii=False)}"
        )


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def executable(name: str, override: str | None = None) -> str | None:
    candidate = os.environ.get(override, "").strip() if override else ""
    if not candidate:
        return shutil.which(name)
    return shutil.which(candidate) or (
        str(Path(candidate).resolve()) if Path(candidate).is_file() else None
    )


def failure(message: str, *, retryable: bool = False) -> BackendResult:
    return BackendResult(CommandResult(None, "", "", message), retryable)


class ExecutionBackend(ABC):
    name: str
    capabilities: tuple[str, ...] = ("execute",)
    timeout_seconds = 300.0

    @abstractmethod
    def execute(self, request: ExecutionRequest) -> BackendResult:
        """Finish the backend attempt and return its result from the assigned checkout."""

    @abstractmethod
    def doctor(self, cwd: Path) -> dict:
        """Probe CLI availability and report missing configuration without dispatching."""

    def reconcile(self, request: ExecutionRequest) -> str | None:
        """Return a blocker while a prior dispatch could still be running."""
        return request.state.get("remote_pending") or None

    def report(self, request: ExecutionRequest, status: str, message: str) -> str | None:
        """Optionally post a receipt after the verifier has committed local state."""
        return None


def tool_probe(
    name: str, path: str | None, cwd: Path, *, kind: str = "tool",
    capabilities: tuple[str, ...] = (), install: str = "", readiness: str = "",
    version_args: tuple[str, ...] = ("--version",),
) -> dict:
    version = None
    guidance = install
    status = "missing"
    if path:
        result = run_command([path, *version_args], cwd=cwd, timeout=5)
        lines = (result.stdout or result.stderr).splitlines()
        if result.exit_code == 0 and not result.error and lines:
            version = excerpt(lines[0], 250)
        status = "ready" if version and not readiness else "degraded"
        guidance = readiness or ("" if version else "The executable did not return a version.")
    return {
        "name": name, "kind": kind, "available": path is not None,
        "executable": path, "version": version, "status": status,
        "guidance": guidance, "capabilities": list(capabilities),
    }


class CliBackend(ExecutionBackend):
    install: str
    version_args = ("--version",)

    def discover(self) -> str | None:
        return executable(self.name)

    def check_configuration(self) -> str:
        return ""

    def doctor(self, cwd: Path) -> dict:
        return tool_probe(
            self.name, self.discover(), cwd, kind="backend", capabilities=self.capabilities,
            install=self.install, readiness=self.check_configuration(), version_args=self.version_args,
        )
