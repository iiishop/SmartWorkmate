from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from smartworkmate.backends import ExecutionBackend, ExecutionRequest
from smartworkmate.backends.base import utc_now
from smartworkmate.worktree import GitError, GitWorktreeManager, Worktree, git
from smartworkmate.worktree.process import excerpt

from .checks import execute_checks
from .models import Attempt, Check, GateStatus, TaskRecord, new_gates
from .proofs import issue_proof, valid_freeze
from .spec import (
    TamperDetected, committed_protected_digest, digest, filesystem_protected_digest,
    protected_paths, spec_digest,
)
from .store import TaskStore


def event(task: TaskRecord, kind: str, message: str, **fields) -> dict:
    return {
        "type": kind,
        "task_id": task.task_id,
        "attempt": fields.pop("attempt", None),
        "gate_index": fields.pop("gate_index", None),
        "gate_status": fields.pop("gate_status", None),
        "title": fields.pop("title", task.definition.title),
        "message": message,
        "timestamp": utc_now(),
        "payload": {"status": task.status, **fields},
    }


class PinFailed(ValueError):
    pass


@dataclass(slots=True)
class Evaluation:
    number: int
    gate: int = 0
    timings: dict[str, int] = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)
    request: ExecutionRequest | None = None
    worktree: Worktree | None = None
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    checks: list[Check] = field(default_factory=list)
    head_sha: str | None = None
    retryable: bool = True

    def result(self, status: str, detail: str) -> Attempt:
        lines = [self.stdout, *(check.stdout for check in self.checks)]
        errors = [self.stderr, *(check.stderr for check in self.checks)]
        return Attempt(
            attempt=self.number, status=status, message=excerpt(detail), exit_code=self.exit_code,
            checks=self.checks, head_sha=self.head_sha,
            stdout=excerpt("\n".join(filter(None, lines))),
            stderr=excerpt("\n".join(filter(None, errors))),
        )


class VerificationPipeline:
    def __init__(self, worktrees: GitWorktreeManager, store: TaskStore, save: Callable):
        self.worktrees = worktrees
        self.store = store
        self.save = save

    def run(self, task: TaskRecord, backend: ExecutionBackend | None) -> None:
        task.run_id = uuid4().hex
        task.attempts_history = []
        task.current_attempt = 0
        task.gates = new_gates()
        task.last_error = None
        task.status = "RUNNING"
        self.save(task, event(task, "run.started", "Dispatch started" if backend else "Verification started"))
        limit = task.definition.max_attempts if backend else 1
        for number in range(1, limit + 1):
            evaluation = Evaluation(number)
            task.current_attempt = number
            task.gates = new_gates()
            task.status = "RUNNING"
            try:
                outcome = self._evaluate(task, evaluation, backend)
            except TamperDetected as exc:
                self._fail(task, evaluation, str(exc), tamper=True)
                self._report(task, evaluation, backend, str(exc))
                return
            except PinFailed as exc:
                self._fail(task, evaluation, str(exc), gate=3)
            except (OSError, ValueError, RuntimeError) as exc:
                self._fail(task, evaluation, str(exc))
            else:
                self._report(task, evaluation, backend, outcome.message)
                return
            last = task.attempts_history[-1]
            if number == limit or not evaluation.retryable:
                task.status = "BLOCKED"
                self.save(task, event(task, "run.blocked", last.message, attempt=number))
                self._report(task, evaluation, backend, last.message)
                return
            task.status = "REWORK"
            self.save(task, event(
                task, "rework.triggered", last.message, attempt=number,
                next_attempt=number + 1, exit_code=last.exit_code,
                checks=[check.model_dump(mode="json") for check in last.checks if check.status == "failed"],
                stdout=last.stdout, stderr=last.stderr,
            ))
            self._report(task, evaluation, backend, last.message)

    def _evaluate(
        self, task: TaskRecord, step: Evaluation, backend: ExecutionBackend | None,
    ) -> Attempt:
        self._start(task, step, 0)
        self.assert_freeze(task)
        assert task.freeze is not None and task.run_id is not None
        self._finish(task, step, "passed", f"Frozen specification {task.freeze.spec_sha256}")

        self._start(task, step, 1)
        worktree = step.worktree = self.worktrees.create(task.task_id, task.freeze.base_sha)
        self._guard(task, worktree)
        self._finish(task, step, "passed", "Frozen paths match the committed baseline and checkout")

        if backend is not None:
            step.request = self.execution_request(task, worktree, step.number)
            try:
                result = backend.execute(step.request)
                process = result.command
                step.exit_code, step.stdout, step.stderr = process.exit_code, process.stdout, process.stderr
                step.retryable = result.retryable
            finally:
                # A backend crash or nonzero exit can coincide with a protected write.
                self._guard(task, worktree)
            if process.error or process.exit_code != 0:
                self._start(task, step, 2)
                raise ValueError(process.error or f"Execution backend exited with {process.exit_code}")
            if result.stage_candidate:
                self.worktrees.commit_candidate(worktree, step.number)
                self._guard(task, worktree)

        step.head_sha = self.worktrees.head(worktree.path)
        task.status = "VERIFYING"
        self._start(task, step, 2)
        # Check the immutable commit in a fresh checkout. Ignored files, local
        # index flags and caches left behind by an executor never supply inputs.
        with self.worktrees.baseline_checkout(step.head_sha, disposable=True) as checkout:
            self._protected(task, checkout, step.head_sha)
            for check in execute_checks(task.definition, checkout, task.task_id, task.run_id):
                step.checks.append(check)
                self._guard(task, worktree)
                actual_sha = self.worktrees.head(checkout)
                self._protected(task, checkout, actual_sha)
                if actual_sha != step.head_sha:
                    raise PinFailed("HEAD changed during checks in the verification worktree")
            verified_clean = self.worktrees.clean(checkout, independent_index=True)
        failed = [check for check in step.checks if check.status == "failed"]
        if failed:
            step.exit_code = next(
                (check.exit_code for check in failed if check.exit_code is not None),
                step.exit_code,
            )
            raise ValueError("\n".join(f"{check.title}: {check.detail}" for check in failed))
        if not step.checks:
            raise ValueError("No acceptance checks were executed")
        self._finish(task, step, "passed", f"{len(step.checks)} acceptance checks passed")

        self._start(task, step, 3)
        if not verified_clean:
            raise PinFailed("The verification worktree became dirty during checks")
        self._assert_pin(task, worktree, step.head_sha)
        self._finish(task, step, "passed", f"Clean worktree pinned to {step.head_sha}")

        self._start(task, step, 4)
        # Sign a bundle containing the final gate result, then publish that result.
        gate = task.gates[4]
        gate.status, gate.detail = "passed", "Signed .lvf and .proof.json"
        step.timings[gate.key] = self._elapsed(step)
        timings = {**step.timings, **{check.key: check.duration_ms for check in step.checks}}
        passed = step.result("PASSED", "All five verification gates passed")
        bundle = issue_proof(
            self.store, task, passed, step.head_sha, timings,
            self.worktrees.diff_summary(worktree.path, task.freeze.base_sha),
        )
        self._assert_pin(task, worktree, step.head_sha)
        task.attempts_history.append(passed)
        task.proof_run_id = task.run_id
        task.status = "PASSED"
        task.last_error = None
        self.save(
            task,
            self._gate_event(task, step),
            event(task, "proof.signed", gate.detail, attempt=step.number,
                  head_sha=bundle.head_sha, bundle_sha256=bundle.bundle_sha256),
            event(task, "run.completed", passed.message, attempt=step.number, head_sha=bundle.head_sha),
        )
        return passed

    def assert_freeze(self, task: TaskRecord) -> None:
        freeze = task.freeze
        if freeze is None:
            raise ValueError("Freeze acceptance with --FIN-- before running checks")
        actual = spec_digest(
            task.definition.title, task.definition.asl_spec, task.definition.suite_checks,
        )
        if (
            not valid_freeze(self.store, task.task_id, freeze)
            or actual != freeze.spec_sha256
            or digest(task.definition.model_dump(mode="json")) != freeze.definition_sha256
        ):
            raise TamperDetected("The frozen task definition or its signed snapshot changed")

    def _guard(self, task: TaskRecord, worktree: Worktree) -> None:
        assert task.freeze is not None
        actual = self.worktrees.get(task.task_id)
        if actual is None or not actual.active or actual.path != worktree.path:
            raise GitError("Task worktree is no longer registered")
        self.worktrees.assert_base(actual, task.freeze.base_sha)
        self._protected(task, actual.path, self.worktrees.head(actual.path))

    def _protected(self, task: TaskRecord, root: Path, current_sha: str) -> None:
        assert task.freeze is not None
        paths = protected_paths(task.definition)
        if committed_protected_digest(root, current_sha, paths) != task.freeze.protected_paths_sha256:
            raise TamperDetected("A committed file in the protected paths changed")
        touched = git(
            root, "--literal-pathspecs", "log", "--format=%H", "--full-history",
            f"{task.freeze.base_sha}..{current_sha}", "--", *paths,
        )
        if touched:
            raise TamperDetected("The candidate commit history changes a protected path")
        if filesystem_protected_digest(root, paths) != task.freeze.filesystem_sha256:
            raise TamperDetected("A protected file or directory was added, modified or deleted")

    def _assert_pin(self, task: TaskRecord, worktree: Worktree, sha: str) -> None:
        self._guard(task, worktree)
        if self.worktrees.head(worktree.path) != sha:
            raise PinFailed("HEAD changed after the candidate commit was selected")
        if not self.worktrees.clean(worktree.path, independent_index=True):
            raise PinFailed("Git status reports a dirty task worktree")
        if self.worktrees.head(worktree.path) != sha:
            raise PinFailed("HEAD changed while checking the task worktree status")

    def validate_pin(self, task: TaskRecord, worktree: Worktree, sha: str) -> None:
        self.assert_freeze(task)
        self._assert_pin(task, worktree, sha)

    def execution_request(self, task: TaskRecord, worktree: Worktree, number: int) -> ExecutionRequest:
        def record(key: str, value: str) -> None:
            task.backend_state[key] = value
            self.save(task)

        return ExecutionRequest(
            task=task.definition, worktree=worktree, run_id=task.run_id or "",
            attempt=number, counterexamples=task.attempts_history,
            state=task.backend_state, record=record,
        )

    def _start(self, task: TaskRecord, step: Evaluation, index: int) -> None:
        step.gate, step.started = index, time.monotonic()
        gate = task.gates[index]
        gate.status = "running"
        gate.detail = ""
        self.save(task, self._gate_event(task, step))

    def _finish(self, task: TaskRecord, step: Evaluation, status: GateStatus, detail: str) -> None:
        gate = task.gates[step.gate]
        gate.status, gate.detail = status, excerpt(detail)
        step.timings[gate.key] = self._elapsed(step)
        self.save(task, self._gate_event(task, step))

    @staticmethod
    def _elapsed(step: Evaluation) -> int:
        return round((time.monotonic() - step.started) * 1000)

    @staticmethod
    def _gate_event(task: TaskRecord, step: Evaluation) -> dict:
        gate = task.gates[step.gate]
        return event(
            task, "gate.updated", gate.detail or gate.title, attempt=step.number,
            gate_index=step.gate, gate_status=gate.status, title=gate.title,
            gate_key=gate.key, detail=gate.detail, elapsed_ms=step.timings.get(gate.key),
        )

    def _fail(
        self, task: TaskRecord, step: Evaluation, reason: str, *,
        tamper: bool = False, gate: int | None = None,
    ) -> None:
        terminal_gate = (0 if step.gate == 0 else 1) if tamper else (
            gate if gate is not None else step.gate
        )
        if step.gate != terminal_gate and task.gates[step.gate].status in ("running", "passed"):
            task.gates[step.gate].status = "failed"
            task.gates[step.gate].detail = excerpt(reason)
            self.save(task, self._gate_event(task, step))
        step.gate = terminal_gate
        failed = step.result("TAMPER_DETECTED" if tamper else "FAILED", reason)
        task.attempts_history.append(failed)
        task.last_error = failed.message
        if tamper:
            task.status = "TAMPER_DETECTED"
        self._finish(task, step, "tamper" if tamper else "failed", failed.message)
        if tamper:
            self.save(
                task,
                event(task, "tamper.detected", failed.message, attempt=step.number,
                      gate_index=terminal_gate, gate_status="tamper"),
                event(task, "run.completed", failed.message, attempt=step.number),
            )

    def _report(
        self, task: TaskRecord, step: Evaluation, backend: ExecutionBackend | None, message: str,
    ) -> None:
        if backend is None or step.request is None:
            return
        try:
            problem = backend.report(step.request, task.status, message)
        except (OSError, ValueError, RuntimeError) as exc:
            problem = f"Execution receipt failed: {exc}"
        if problem:
            task.last_error = excerpt("\n".join(filter(None, (task.last_error, problem))))
            self.save(task)
