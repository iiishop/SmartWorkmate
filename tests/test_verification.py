from __future__ import annotations

import hashlib
import hmac
import json
import shutil
import sys
from pathlib import Path

import pytest

from smartworkmate.acceptance_spec.pytest_runner import run_pytest
from smartworkmate.backends import ScriptedDemoBackend
from smartworkmate.verification.checks import _pytest
from smartworkmate.verification.models import SuiteCheck, TaskCreate, TaskPatch
from smartworkmate.verification.service import TaskService
from smartworkmate.verification.store import TaskConflict
from smartworkmate.worktree import GitError, GitWorktreeManager, git

ASL = """using python;
test feature.add as add;
given {}
expect { add(2, 3) == 5; }
"""


def _local(service: TaskService, command: str, **options):
    return service.create(TaskCreate(
        task_id="local-check", title="Local verification", backend="local",
        command=[sys.executable, "-c", command], freeze_fin=True,
        **{"asl_spec": ASL, **options},
    ))


def test_demo_reworks_and_signs_a_clean_real_commit(verification_repo: Path):
    service = TaskService(verification_repo)
    parent_sha = git(verification_repo, "rev-parse", "HEAD")

    task = service.demo()

    assert task.status == "PASSED"
    assert [attempt.status for attempt in task.attempts_history] == ["FAILED", "PASSED"]
    assert "41 == 42" in task.attempts_history[0].message
    assert [check.kind for check in task.attempts_history[1].checks] == ["asl", "command"]
    assert all(gate.status == "passed" for gate in task.gates)
    assert [gate.key for gate in task.gates] == [
        "gate_1_fin_freeze", "gate_2_worktree_guard", "gate_3_asl_suite",
        "gate_4_head_clean_pin", "gate_5_proof_bundle",
    ]
    assert [gate.title for gate in task.gates] == [
        "--FIN-- Spec Freeze", "Worktree & Protected Diff Guard", "ASL + Suite Execution",
        "HEAD SHA & Clean Tree Pin", "Signed .lvf Proof Bundle",
    ]

    cold_service = TaskService(verification_repo)
    proof = cold_service.proof(task.task_id)
    worktree = Path(task.worktree_path)
    assert proof.proof.head_sha == git(worktree, "rev-parse", "HEAD")
    assert proof.proof.head_sha != parent_sha
    assert proof.proof.clean_tree and not proof.stale
    assert proof.proof.spec_sha256 == task.spec_sha256
    assert proof.proof.protected_paths_sha256 == task.protected_paths_sha256
    assert proof.proof.step_timings_ms["asl"] >= 0
    assert proof.proof.diff_summary
    assert "VERDICT v1" in proof.lvf
    assert git(verification_repo, "status", "--porcelain") == ""
    assert git(verification_repo, "rev-parse", "HEAD") == parent_sha
    assert git(worktree, "status", "--porcelain") == ""
    artifacts, = cold_service.store.proofs.glob("*/*/verdict.proof.json")
    on_disk = json.loads(artifacts.read_bytes())
    assert artifacts.with_name("verdict.lvf").read_bytes() == proof.lvf.encode("utf-8")
    assert on_disk.pop("stale") is False
    signature = on_disk.pop("signature")
    assert signature == hmac.digest(
        cold_service.store.signing_key(), b"proof-v1\0" + json.dumps(
            on_disk, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8"), "sha256",
    ).hex()
    bundle_hash = on_disk.pop("bundle_sha256")
    assert bundle_hash == hashlib.sha256(json.dumps(
        on_disk, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()

    assert cold_service.cleanup(task.task_id)["cleaned"]
    assert not worktree.exists()
    assert git(verification_repo, "rev-parse", task.worktree_branch) == proof.proof.head_sha
    assert cold_service.proof(task.task_id).stale
    assert cold_service.list()[0].stale


def test_ordinary_goal_cannot_freeze_unapproved_demo_checks(verification_repo):
    service = TaskService(verification_repo)
    request = TaskCreate(title="生成销售汇总文件 sales.csv", backend="demo", freeze_fin=True)
    with pytest.raises(ValueError, match="请至少添加一条验收条件"):
        service.create(request)

    assert service.list() == []
    assert service.list_worktrees() == []
    assert service.store.events_after(0) == []


def test_old_implicit_demo_proof_is_stale_after_restart(verification_repo, monkeypatch):
    task_id = "legacy-demo"
    service = TaskService(verification_repo)
    source, checks = ScriptedDemoBackend.acceptance(task_id)
    module = f"{ScriptedDemoBackend._module(task_id)}.py"
    (verification_repo / module).write_text("def answer(): return 42\n", encoding="utf-8")
    git(verification_repo, "add", module)
    git(verification_repo, "commit", "-m", "Seed the old demo output")

    # Recreate a signed result from before the service required explicit acceptance.
    with monkeypatch.context() as legacy:
        legacy.setattr(service, "_require_acceptance", lambda record: None)
        service.create(TaskCreate(
            task_id=task_id, title="Legacy ordinary goal", asl_spec=source,
            suite_checks=checks, freeze_fin=True,
        ))
        assert service.run(task_id).status == "PASSED"
        assert not service.proof(task_id).stale

    cold = TaskService(verification_repo)
    proof = cold.proof(task_id)
    assert proof.stale and proof.proof.stale and "自动填入的演示条件" in proof.stale_reason
    detail = cold.get(task_id)
    assert detail.stale and detail.latest_proof.stale
    [summary] = cold.list()
    assert summary.status == "PASSED" and summary.stale
    for operation in (cold.freeze, cold.run, lambda name: cold.run(name, only_verify=True)):
        with pytest.raises(ValueError, match="自动填入的演示条件"):
            operation(task_id)
    assert cold.proof(task_id).proof.run_id == proof.proof.run_id

    assert not cold.freeze(task_id, freeze=False).fin_frozen
    cold.patch(task_id, TaskPatch(asl_spec=ASL, suite_checks=[]))
    assert cold.freeze(task_id).fin_frozen
    result = cold.run(task_id)
    assert result.status == "PASSED" and not result.latest_proof.stale
    assert result.latest_proof.run_id != proof.proof.run_id
    assert not cold.list()[0].stale


@pytest.mark.parametrize("edit", [
    "Path('tests/escape.py').write_text('# unauthorized')",
    "Path('tests/test_feature.py').write_text('def test_add(): pass')",
    "Path('tests/test_feature.py').unlink()",
    "Path('tests/__pycache__').mkdir(); Path('tests/__pycache__/payload').touch()",
])
def test_detects_protected_add_modify_remove_and_ignored_add(verification_repo, edit):
    service = TaskService(verification_repo)
    task = _local(service, "from pathlib import Path\n" + edit)

    result = service.run(task.task_id)

    assert result.status == "TAMPER_DETECTED"
    assert result.gates[1].status == "tamper"
    assert result.latest_proof is None
    assert len(result.attempts_history) == 1
    assert git(verification_repo, "status", "--porcelain") == ""


def test_detects_committed_tampering_even_if_tip_restores_original(verification_repo):
    service = TaskService(verification_repo)
    task = _local(service, """
import subprocess
from pathlib import Path
path = Path('tests/test_feature.py')
original = path.read_bytes()
path.write_text('def test_add(): pass')
subprocess.run(['git', 'commit', '-am', 'change protected test'], check=True)
path.write_bytes(original)
subprocess.run(['git', 'commit', '-am', 'restore protected test'], check=True)
""")

    result = service.run(task.task_id)

    assert result.status == "TAMPER_DETECTED"
    assert "history" in result.last_error


def test_demo_tamper_and_immediate_pass_scenarios(verification_repo):
    service = TaskService(verification_repo)
    for name, expected in [("tamper_detect", "TAMPER_DETECTED"), ("pass_immediately", "PASSED")]:
        task = service.create(TaskCreate(title=name, demo_scenario=name, freeze_fin=True))
        result = service.run(task.task_id)
        assert result.status == expected
        assert len(result.attempts_history) == 1
        assert service.cleanup(task.task_id)["cleaned"]


def test_guard_runs_after_a_verification_command_modifies_a_protected_file(verification_repo):
    service = TaskService(verification_repo)
    request = TaskCreate(
        title="Check changed its own tests", backend="local", freeze_fin=True,
        suite_checks=[SuiteCheck(command=[
            sys.executable, "-c", "from pathlib import Path; Path('tests/deleted.py').touch()",
        ])],
    )
    task = service.create(request)

    result = service.run(task.task_id, only_verify=True)

    assert result.status == "TAMPER_DETECTED"
    assert result.gates[1].status == "tamper"
    assert result.latest_proof is None
    assert len(service.worktrees.list()) == 1


def test_refuses_dirty_tree_even_if_git_index_ignores_the_change(verification_repo):
    service = TaskService(verification_repo)
    task = _local(service, """
import subprocess
from pathlib import Path
subprocess.run(['git', 'update-index', '--assume-unchanged', 'feature.py'], check=True)
Path('feature.py').write_text('def add(a, b): return 3')
""", max_attempts=1)

    result = service.run(task.task_id)

    assert result.status == "BLOCKED"
    assert result.gates[2].status == "passed"
    assert result.gates[3].status == "failed"
    path = Path(result.worktree_path)
    assert git(path, "status", "--porcelain") == ""
    assert service.proof(task.task_id).stale
    with pytest.raises(GitError, match="local changes"):
        service.cleanup(task.task_id)


def test_ignored_executor_modules_cannot_satisfy_a_pinned_check(verification_repo):
    service = TaskService(verification_repo)
    task = _local(
        service,
        "from pathlib import Path; Path('ignored_module.py').write_text('def value(): return 5')",
        asl_spec="using python; test ignored_module.value as value; given {} expect { value() == 5; }",
        max_attempts=1,
    )

    result = service.run(task.task_id)

    assert (Path(result.worktree_path) / "ignored_module.py").is_file()
    assert git(Path(result.worktree_path), "status", "--porcelain") == ""
    assert result.status == "BLOCKED"
    assert result.gates[2].status == "failed"
    assert result.latest_proof is None


def test_rework_delivers_exit_code_and_counterexample_to_local_adapter(verification_repo):
    service = TaskService(verification_repo)
    task = _local(service, """
import json
import os
from pathlib import Path
import subprocess
attempt = int(os.environ['SMARTWORKMATE_ATTEMPT'])
feedback = json.loads(os.environ['SMARTWORKMATE_COUNTEREXAMPLE'])
if attempt == 1:
    assert feedback is None
    answer = 4
else:
    assert feedback['attempt'] == 1
    assert feedback['exit_code'] == 1
    assert '4 == 5' in feedback['checks'][0]['detail']
    assert 'verification first attempt' in feedback['stdout']
    answer = 5
Path('feature.py').write_text(f'def add(a, b): return {answer}\\n')
subprocess.run(['git', 'commit', '-am', 'candidate'], check=True)
""", suite_checks=[SuiteCheck(command=[
        sys.executable, "-c", "print('verification first attempt')",
    ])])

    result = service.run(task.task_id)

    assert result.status == "PASSED"
    assert [attempt.status for attempt in result.attempts_history] == ["FAILED", "PASSED"]
    assert result.attempts_history[0].exit_code == 1


def test_pytest_regex_exit_and_file_hash_checks(verification_repo):
    service = TaskService(verification_repo)
    spec = TaskCreate(
        title="Declared suite", backend="local", freeze_fin=True,
        suite_checks=[
            SuiteCheck(kind="pytest", path="tests/test_feature.py"),
            SuiteCheck(
                kind="exit_code", expected_exit_code=7,
                command=[sys.executable, "-c", "raise SystemExit(7)"],
            ),
            SuiteCheck(
                kind="regex", regex=r"^结果$", stream="stdout",
                command=[sys.executable, "-c", "print('结果')"],
            ),
            SuiteCheck(kind="file_sha256", path="sample.bin", sha256=hashlib.sha256(b"\x00\xff\n").hexdigest()),
        ],
    )
    record = service.create(spec)
    result = service.run(record.task_id, only_verify=True)

    assert result.status == "PASSED", result.last_error
    assert [check.kind for check in result.latest_proof.checks] == [
        "pytest", "exit_code", "regex", "file_sha256",
    ]
    assert result.latest_proof.checks[1].exit_code == 7
    assert "结果" in result.latest_proof.checks[2].stdout
    assert all(check.duration_ms >= 0 for check in result.latest_proof.checks)


def test_pytest_skips_do_not_count_as_passes(verification_repo):
    root = verification_repo
    (root / "tests" / "test_feature.py").write_text(
        "import pytest\n\ndef test_pass(): pass\n\ndef test_unchecked(): pytest.skip('not exercised')\n",
        encoding="utf-8",
    )
    git(root, "commit", "-am", "Test suite with a skipped acceptance case")
    service = TaskService(root)
    task = service.create(TaskCreate(
        title="Skipped case guard", backend="local", freeze_fin=True,
        suite_checks=[SuiteCheck(kind="pytest", path="tests/test_feature.py")],
    ))

    result = service.run(task.task_id, only_verify=True)

    assert result.status == "BLOCKED"
    assert "1 skipped case(s)" in result.last_error
    assert result.latest_proof is None


@pytest.mark.parametrize("runner", ["standalone", "asl", "suite"])
def test_pytest_preserves_unicode_failure_output(tmp_path, monkeypatch, runner):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    monkeypatch.setenv("PYTHONUTF8", "0")
    test_file = tmp_path / "test_unicode.py"
    test_file.write_text(
        "def test_failure():\n    assert 'déjà' == 'résultat'\n",
        encoding="utf-8",
    )

    if runner == "standalone":
        result = run_pytest(test_file, workdir=tmp_path)
    else:
        result = _pytest(
            tmp_path, [str(test_file)], tmp_path / "junit.xml", 30, isolation=runner == "asl",
        )

    assert result.exit_code == 1
    assert "assert 'déjà' == 'résultat'" in result.stdout


def test_proof_is_stale_after_dirty_head_drift_and_artifact_edit(verification_repo):
    service = TaskService(verification_repo)
    task = service.demo()
    path = Path(task.worktree_path)
    proof = service.proof(task.task_id)
    assert not proof.stale
    assert not proof.proof.stale
    assert not service.list()[0].stale

    dirty = path / "untracked.txt"
    dirty.touch()
    state = service.proof(task.task_id)
    assert state.stale and state.proof.stale
    assert "dirty" in state.stale_reason
    assert service.list()[0].stale
    dirty.unlink()
    assert not service.proof(task.task_id).stale
    assert not service.list()[0].stale

    git(path, "commit", "--allow-empty", "-m", "Different commit")
    state = service.proof(task.task_id)
    assert state.stale and "HEAD changed" in state.stale_reason
    assert service.list()[0].stale

    lvf, = service.store.proofs.glob("*/*/verdict.lvf")
    lvf.write_text("fake passed", encoding="utf-8")
    state = service.proof(task.task_id)
    assert state.stale and state.proof is None and state.lvf is None
    assert "integrity" in state.stale_reason
    assert service.list()[0].stale


def test_attempt_limit_and_explicit_freeze(verification_repo):
    service = TaskService(verification_repo)
    task = service.create(TaskCreate(title="Bounded demo", demo_scenario="fail_rework_pass", max_attempts=1))
    with pytest.raises(TaskConflict, match="Freeze acceptance"):
        service.run(task.task_id)
    assert service.freeze(task.task_id).status == "FROZEN"

    blocked = service.run(task.task_id)

    assert blocked.status == "BLOCKED"
    assert len(blocked.attempts_history) == 1
    assert blocked.gates[2].status == "failed"
    assert not blocked.latest_proof


def test_prune_only_inactive_task_and_preserves_branch(verification_repo):
    service = TaskService(verification_repo)
    first = service.demo()
    second = service.create(TaskCreate(title="Keep active", asl_spec=ASL, freeze_fin=True))
    manager = GitWorktreeManager(verification_repo)
    second_tree = manager.create(second.task_id, git(verification_repo, "rev-parse", "HEAD"))
    shutil.rmtree(first.worktree_path)

    assert service.prune() == [first.task_id]

    assert not manager.get(first.task_id)
    assert manager.get(second.task_id) == second_tree
    assert git(verification_repo, "rev-parse", first.worktree_branch)


def test_recovers_interrupted_run_without_claiming_a_proof(verification_repo):
    first = TaskService(verification_repo)
    task = first.create(TaskCreate(title="Interrupted", asl_spec=ASL, freeze_fin=True))
    with first.store.locked(task.task_id):
        record = first.store.read(task.task_id)
        record.status = "VERIFYING"
        record.gates[2].status = "running"
        first.store.save(record)
        assert TaskService(verification_repo).get(task.task_id).status == "VERIFYING"

    cold = TaskService(verification_repo)
    recovered = cold.get(task.task_id)

    assert recovered.status == "BLOCKED"
    assert recovered.gates[2].status == "failed"
    assert recovered.latest_proof is None
    assert cold.store.events_after(0)[-1][1]["type"] == "run.blocked"
    assert cold.run(task.task_id).status == "PASSED"


def test_codex_candidate_is_committed_only_after_protected_path_validation(verification_repo, monkeypatch):
    from smartworkmate.backends import BackendRegistry, BackendResult, CodexBackend
    from smartworkmate.worktree.process import CommandResult

    codex = CodexBackend()
    service = TaskService(verification_repo, BackendRegistry([codex]))
    initial_sha = git(verification_repo, "rev-parse", "HEAD")

    def candidate(request):
        root = request.worktree.path
        if request.worktree.task_id == "bad":
            (root / "tests" / "test_feature.py").write_text("assert True", encoding="utf-8")
        else:
            (root / "feature.py").write_text("def add(a, b): return 5", encoding="utf-8")
        return BackendResult(CommandResult(0, "", ""), stage_candidate=True)

    monkeypatch.setattr(codex, "execute", candidate)
    for name, status in [("good", "PASSED"), ("bad", "TAMPER_DETECTED")]:
        task = service.create(TaskCreate(
            task_id=name, title=name, backend="codex", asl_spec=ASL, freeze_fin=True,
        ))
        result = service.run(task.task_id)
        assert result.status == status
        head = git(Path(result.worktree_path), "rev-parse", "HEAD")
        if name == "good":
            assert result.latest_proof.head_sha == head != initial_sha
        else:
            assert head == initial_sha
