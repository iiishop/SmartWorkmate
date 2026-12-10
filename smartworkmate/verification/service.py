from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from smartworkmate.backends import BackendRegistry, ScriptedDemoBackend
from smartworkmate.backends.base import utc_now
from smartworkmate.worktree import GitError, GitWorktreeManager, Worktree

from .models import (
    ACTIVE_STATES, ProofResponse, TaskCreate, TaskDetail, TaskPatch, TaskRecord, TaskSummary,
    new_gates,
)
from .pipeline import VerificationPipeline, event
from .proofs import read_proof, sign_freeze
from .spec import (
    asl_body, committed_protected_digest, digest, filesystem_protected_digest, lint_asl,
    protected_paths,
)
from .store import TaskConflict, TaskNotFound, TaskStore


class TaskService:
    def __init__(self, repo_root: Path | str, registry: BackendRegistry | None = None):
        self.worktrees = GitWorktreeManager(repo_root)
        self.registry = registry if registry is not None else BackendRegistry()
        self.store = TaskStore(self.worktrees.state_dir)
        self.pipeline = VerificationPipeline(self.worktrees, self.store, self._save)

    @property
    def repo_root(self) -> Path:
        return self.worktrees.repo_root

    def project(self) -> dict:
        return self.worktrees.project()

    def create(self, definition: TaskCreate) -> TaskDetail:
        task_id = definition.task_id or f"task-{uuid4().hex[:16]}"
        candidate = definition.model_dump(mode="json")
        candidate["task_id"] = task_id
        candidate["backend"] = self.registry.get(definition.backend).name
        if (
            candidate["backend"] == "demo" and definition.demo_scenario is not None
            and not asl_body(definition.asl_spec) and not definition.suite_checks
        ):
            asl, checks = ScriptedDemoBackend.acceptance(task_id)
            candidate["asl_spec"] = asl
            candidate["suite_checks"] = [check.model_dump(mode="json") for check in checks]
        normalized = TaskCreate.model_validate(candidate)
        now = utc_now()
        record = TaskRecord(definition=normalized, task_id=task_id, created_at=now, updated_at=now)
        with self.store.locked(task_id):
            try:
                self.store.read(task_id)
            except TaskNotFound:
                pass
            else:
                raise TaskConflict(f"Task {task_id} already exists")
            created = event(record, "task.created", "Task created")
            if normalized.freeze_fin:
                self._freeze(record)
                self.store.save(
                    record, created, event(record, "task.frozen", "Acceptance frozen with --FIN--"),
                    create=True,
                )
            else:
                self.store.save(record, created, create=True)
        return self._detail(record)

    def list(self) -> list[TaskSummary]:
        active_trees = {tree.task_id: tree for tree in self.worktrees.list() if tree.active}
        summaries = []
        for record in self.store.tasks():
            record = self._recover(record)
            tree = active_trees.get(record.task_id)
            stale = record.status == "PASSED" and (tree is None or self._proof(record, tree).stale)
            summaries.append(self._summary(record, tree is not None, stale))
        return summaries

    def get(self, task_id: str) -> TaskDetail:
        return self._detail(self._recover(self.store.read(task_id)))

    def patch(self, task_id: str, patch: TaskPatch) -> TaskDetail:
        with self.store.locked(task_id):
            record = self.store.read(task_id)
            if record.freeze is not None:
                raise TaskConflict("Release --FIN-- before editing this frozen task")
            self._mark_interrupted(record)
            updates = patch.model_dump(mode="json", exclude_unset=True)
            if "archived" in updates:
                record.archived = updates.pop("archived")
            if "backend" in updates:
                updates["backend"] = self.registry.get(updates["backend"]).name
            record.definition = TaskCreate.model_validate({
                **record.definition.model_dump(mode="json"), **updates,
            })
            self._save(record)
        return self._detail(record)

    def freeze(self, task_id: str, *, freeze: bool = True) -> TaskDetail:
        with self.store.locked(task_id):
            record = self.store.read(task_id)
            self._mark_interrupted(record)
            if freeze and record.freeze is None:
                self._freeze(record)
                self._save(record, event(record, "task.frozen", "Acceptance frozen with --FIN--"))
            elif freeze:
                self._require_acceptance(record)
            elif record.freeze is not None:
                self._reconcile(record)
                record.status, record.freeze, record.last_error = "DRAFT", None, None
                record.gates = new_gates()
                self._save(record, event(record, "task.frozen", "--FIN-- released", fin_frozen=False))
        return self._detail(record)

    def run(self, task_id: str, *, only_verify: bool = False) -> TaskDetail:
        with self.store.locked(task_id):
            record = self.store.read(task_id)
            self._mark_interrupted(record)
            if record.archived:
                raise TaskConflict("Restore the archived task before running verification")
            if record.freeze is None:
                raise TaskConflict("Freeze acceptance with --FIN-- before running verification")
            self._require_acceptance(record)
            self._reconcile(record)
            backend = None if only_verify else self.registry.get(record.definition.backend)
            self.pipeline.run(record, backend)
        return self._detail(record)

    def demo(self) -> TaskDetail:
        task = self.create(TaskCreate(
            task_id=f"demo-{uuid4().hex[:12]}",
            title="Fail → Rework → Pass",
            description="Prove a real worktree change against frozen acceptance checks.",
            backend="demo", demo_scenario="fail_rework_pass", max_attempts=2, freeze_fin=True,
        ))
        return self.run(task.task_id)

    def proof(self, task_id: str) -> ProofResponse:
        return self._proof(self._recover(self.store.read(task_id)))

    def list_worktrees(self) -> list[dict]:
        return [
            {
                **tree.to_dict(),
                "clean": self.worktrees.clean(tree.path) if tree.active else False,
            }
            for tree in self.worktrees.list()
        ]

    def cleanup(self, task_id: str) -> dict:
        with self.store.locked(task_id):
            record = self.store.read(task_id)
            self._mark_interrupted(record)
            self._reconcile(record)
            tree = self.worktrees.get(task_id)
            removed = self.worktrees.cleanup(task_id)
            if removed:
                self._save(record, event(record, "worktree.cleaned", "Task worktree removed",
                                         path=str(tree.path), branch=tree.branch))
            return {
                "task_id": task_id, "cleaned": removed,
                "path": str(tree.path) if tree else None, "worktree_active": False,
            }

    def prune(self) -> list[str]:
        removed = []
        for tree in self.worktrees.list():
            if tree.active:
                continue
            try:
                result = self.cleanup(tree.task_id)
            except (TaskConflict, TaskNotFound):
                continue
            if result["cleaned"]:
                removed.append(tree.task_id)
        return removed

    @staticmethod
    def _require_acceptance(record: TaskRecord) -> None:
        definition = record.definition
        source = asl_body(definition.asl_spec)
        if not source and not definition.suite_checks:
            raise ValueError("请至少添加一条验收条件，再锁定任务。")
        if definition.demo_scenario is None and ScriptedDemoBackend.matches_default_acceptance(
            record.task_id, source, definition.suite_checks,
        ):
            raise ValueError("任务使用了自动填入的演示条件。请解锁并替换为实际验收条件，再锁定任务。")

    def _freeze(self, record: TaskRecord) -> None:
        self._require_acceptance(record)
        definition = record.definition
        validation = lint_asl(definition.title, definition.asl_spec, definition.suite_checks)
        if not validation["valid"]:
            raise ValueError("Acceptance does not compile: " + " | ".join(
                error["message"] for error in validation["errors"]
            ))
        base_sha = self.worktrees.head(self.repo_root)
        paths = protected_paths(definition)
        protected_sha = committed_protected_digest(self.repo_root, base_sha, paths)
        with self.worktrees.baseline_checkout(base_sha) as baseline:
            filesystem_sha = filesystem_protected_digest(baseline, paths)
        record.freeze = sign_freeze(self.store, record.task_id, {
            "base_sha": base_sha, "spec_sha256": validation["spec_sha256"],
            "protected_paths_sha256": protected_sha,
            "definition_sha256": digest(definition.model_dump(mode="json")),
            "filesystem_sha256": filesystem_sha,
        })
        record.status, record.last_error = "FROZEN", None
        record.gates = new_gates()

    def _save(self, record: TaskRecord, *events: dict) -> None:
        record.updated_at = utc_now()
        self.store.save(record, *events)

    def _recover(self, record: TaskRecord) -> TaskRecord:
        if record.status not in ACTIVE_STATES:
            return record
        try:
            with self.store.locked(record.task_id):
                record = self.store.read(record.task_id)
                self._mark_interrupted(record)
        except TaskConflict:
            pass
        return record

    def _mark_interrupted(self, record: TaskRecord) -> None:
        if record.status in ACTIVE_STATES:
            record.status = "BLOCKED"
            record.last_error = "The previous run stopped before committing a verification result"
            for gate in record.gates:
                if gate.status == "running":
                    gate.status, gate.detail = "failed", record.last_error
            self._save(record, event(record, "run.blocked", record.last_error))

    def _reconcile(self, record: TaskRecord) -> None:
        if not record.backend_state.get("remote_pending"):
            return
        backend = self.registry.get(record.definition.backend)
        tree = self.worktrees.get(record.task_id)
        if tree is None or not tree.active:
            raise TaskConflict(record.backend_state["remote_pending"])
        request = self.pipeline.execution_request(record, tree, len(record.attempts_history) or 1)
        if message := backend.reconcile(request):
            raise TaskConflict(message)

    def _proof(self, record: TaskRecord, tree: Worktree | None = None) -> ProofResponse:
        history = record.attempts_history
        response = ProofResponse(
            task_id=record.task_id,
            stdout=history[-1].stdout if history else "",
            stderr=history[-1].stderr if history else "",
        )
        if record.proof_run_id is None:
            if record.status == "PASSED":
                response.stale, response.stale_reason = True, "The task has no signed proof"
                return response
            pin = record.gates[3]
            if pin.status == "failed":
                response.stale, response.stale_reason = True, pin.detail
            if history and record.freeze is not None:
                try:
                    tree = tree or self.worktrees.get(record.task_id)
                    if tree and tree.active:
                        response.diff_summary = self.worktrees.diff_summary(tree.path, record.freeze.base_sha)
                except GitError:
                    pass
            return response
        try:
            proof, lvf = read_proof(self.store, record)
        except (OSError, ValueError) as exc:
            response.stale, response.stale_reason = True, f"Proof integrity check failed: {exc}"
            return response
        response.proof, response.lvf = proof, lvf
        response.stdout, response.stderr = proof.logs_excerpt["stdout"], proof.logs_excerpt["stderr"]
        response.diff_summary = proof.diff_summary
        try:
            self._require_acceptance(record)
            if record.run_id != record.proof_run_id or record.status != "PASSED":
                raise ValueError("Task state changed after this proof was issued")
            tree = tree or self.worktrees.get(record.task_id)
            if not tree or not tree.active:
                raise ValueError("The proven worktree is no longer active")
            self.pipeline.validate_pin(record, tree, proof.head_sha)
            if (
                record.freeze.spec_sha256 != proof.spec_sha256
                or record.freeze.protected_paths_sha256 != proof.protected_paths_sha256
            ):
                raise ValueError("The frozen acceptance no longer matches this proof")
        except (OSError, ValueError) as exc:
            response.stale = proof.stale = True
            response.stale_reason = str(exc)
        return response

    @staticmethod
    def _summary(record: TaskRecord, active: bool, stale: bool) -> TaskSummary:
        definition = record.definition
        return TaskSummary(
            task_id=record.task_id, title=definition.title, description=definition.description,
            backend=definition.backend, status=record.status, fin_frozen=record.freeze is not None,
            max_attempts=definition.max_attempts, archived=record.archived,
            created_at=record.created_at, updated_at=record.updated_at,
            attempt=record.current_attempt, worktree_active=active,
            stale=record.status == "PASSED" and stale,
        )

    def _detail(self, record: TaskRecord) -> TaskDetail:
        try:
            tree = self.worktrees.get(record.task_id)
        except GitError:
            tree = None
        proof = self._proof(record, tree)
        return TaskDetail(
            **self._summary(record, bool(tree and tree.active), proof.stale).model_dump(),
            asl_spec=record.definition.asl_spec, suite_checks=record.definition.suite_checks,
            protected_paths=protected_paths(record.definition),
            demo_scenario=record.definition.demo_scenario,
            spec_sha256=record.freeze.spec_sha256 if record.freeze else None,
            protected_paths_sha256=record.freeze.protected_paths_sha256 if record.freeze else None,
            gates=record.gates, latest_proof=proof.proof, latest_lvf=proof.lvf,
            attempts_history=record.attempts_history,
            worktree_path=str(tree.path) if tree else None,
            worktree_branch=tree.branch if tree else None, last_error=record.last_error,
        )
