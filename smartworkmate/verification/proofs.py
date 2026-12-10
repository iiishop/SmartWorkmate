from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from smartworkmate.acceptance_spec.reporting import render_lvf
from smartworkmate.acceptance_spec.verdict_schema import (
    SpecResult, StatementResult, UnifiedVerdict,
)
from smartworkmate.backends.base import utc_now
from smartworkmate.worktree import task_key

from .models import Attempt, FrozenSpec, ProofBundle, TaskRecord
from .spec import canonical, digest
from .store import TaskStore, atomic_write


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _signed(key: bytes, domain: bytes, fields: dict) -> str:
    return hmac.digest(key, domain + b"\0" + canonical(fields), "sha256").hex()


def sign_freeze(store: TaskStore, task_id: str, fields: dict) -> FrozenSpec:
    signature = _signed(store.signing_key(), b"freeze-v1", {"task_id": task_id, **fields})
    return FrozenSpec(**fields, signature=signature)


def valid_freeze(store: TaskStore, task_id: str, freeze: FrozenSpec) -> bool:
    fields = {"task_id": task_id, **freeze.model_dump(exclude={"signature"})}
    return hmac.compare_digest(freeze.signature, _signed(store.signing_key(), b"freeze-v1", fields))


def issue_proof(
    store: TaskStore, task: TaskRecord, attempt: Attempt, head_sha: str,
    timings: dict[str, int], diff_summary: str,
) -> ProofBundle:
    assert task.freeze is not None and task.run_id is not None
    lvf = _render(task, attempt, head_sha).encode("utf-8")
    fields = {
        "task_id": task.task_id,
        "run_id": task.run_id,
        "attempt": attempt.attempt,
        "created_at": utc_now(),
        "spec_sha256": task.freeze.spec_sha256,
        "protected_paths_sha256": task.freeze.protected_paths_sha256,
        "head_sha": head_sha,
        "clean_tree": True,
        "gates": [gate.model_dump(mode="json") for gate in task.gates],
        "checks": [check.model_dump(mode="json") for check in attempt.checks],
        "step_timings_ms": timings,
        "logs_excerpt": {"stdout": attempt.stdout, "stderr": attempt.stderr},
        "diff_summary": diff_summary,
        "lvf_sha256": _sha256(lvf),
    }
    bundle_hash = digest(fields)
    signature = _signed(store.signing_key(), b"proof-v1", {**fields, "bundle_sha256": bundle_hash})
    bundle = ProofBundle(**fields, bundle_sha256=bundle_hash, signature=signature)
    destination = _destination(store, task.task_id, task.run_id)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Publish both files together. The task points here only after this rename.
    with TemporaryDirectory(prefix=".issue-", dir=destination.parent) as temp:
        staged = Path(temp) / "bundle"
        staged.mkdir(mode=0o700)
        atomic_write(staged / "verdict.lvf", lvf)
        atomic_write(staged / "verdict.proof.json", bundle.model_dump_json(indent=2).encode("utf-8"))
        staged.rename(destination)
    return bundle


def read_proof(store: TaskStore, task: TaskRecord) -> tuple[ProofBundle, str]:
    assert task.proof_run_id is not None
    directory = _destination(store, task.task_id, task.proof_run_id)
    bundle = ProofBundle.model_validate_json((directory / "verdict.proof.json").read_bytes())
    lvf = (directory / "verdict.lvf").read_bytes()
    signed = bundle.model_dump(mode="json", exclude={"signature", "stale"})
    fields = bundle.model_dump(mode="json", exclude={"signature", "stale", "bundle_sha256"})
    if (
        bundle.task_id != task.task_id or bundle.run_id != task.proof_run_id
        or not bundle.clean_tree or bundle.stale
        or not hmac.compare_digest(bundle.signature, _signed(store.signing_key(), b"proof-v1", signed))
        or not hmac.compare_digest(bundle.bundle_sha256, digest(fields))
        or not hmac.compare_digest(bundle.lvf_sha256, _sha256(lvf))
    ):
        raise ValueError("Proof files did not match their signature or task identity")
    return bundle, lvf.decode("utf-8")


def _destination(store: TaskStore, task_id: str, run_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("Invalid proof run ID")
    destination = store.proofs / task_key(task_id) / run_id
    if destination.resolve() != destination:
        raise ValueError("Invalid proof directory")
    return destination


def _render(task: TaskRecord, attempt: Attempt, sha: str) -> str:
    assert task.freeze is not None and task.run_id is not None
    verdict = UnifiedVerdict(
        task_id=task.task_id, run_id=task.run_id, status="pass",
        summary=f"{len(attempt.checks)} check(s) passed on attempt {attempt.attempt}",
        spec_results=[SpecResult(
            spec_id="ASL+SUITE", status="pass",
            statement_results=[
                StatementResult(statement_index=index, status="pass", detail=f"{check.title} | {check.detail}")
                for index, check in enumerate(attempt.checks, start=1)
            ],
        )],
        artifacts=["verdict.proof.json"],
    )
    return "\n".join([
        render_lvf(verdict),
        f"head_sha={sha}", "clean_tree=true",
        f"spec_sha256={task.freeze.spec_sha256}",
        f"protected_paths_sha256={task.freeze.protected_paths_sha256}",
        "",
    ])
