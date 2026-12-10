from __future__ import annotations

import json
from pathlib import Path

from smartworkmate.backends import (
    BackendRegistry, CodexBackend, ExecutionRequest, KimakiBackend, MulticaBackend,
    OpenCodeBackend, OrcaBackend,
)
from smartworkmate.backends import coding, remote
from smartworkmate.verification.models import TaskCreate
from smartworkmate.worktree import Worktree
from smartworkmate.worktree.process import CommandResult


def _request(root: Path):
    state = {}
    return ExecutionRequest(
        task=TaskCreate(title="Example"),
        worktree=Worktree("example", root, "smartworkmate/example", "a" * 40, True),
        run_id="b" * 32, attempt=1, counterexamples=[], state=state, record=state.__setitem__,
    )


def test_opencode_and_codex_use_worktree_timeout_and_json(tmp_path, monkeypatch):
    calls = []

    def perform(command, **options):
        calls.append((command, options))
        return CommandResult(0, '{"type":"text"}\n', "")

    monkeypatch.setattr(coding, "run_command", perform)
    opencode = OpenCodeBackend()
    codex = CodexBackend()
    monkeypatch.setattr(opencode, "_launcher", lambda: ["opencode"])
    monkeypatch.setattr(codex, "discover", lambda: "codex")
    request = _request(tmp_path)
    assert not opencode.execute(request).command.error
    codex_result = codex.execute(request)
    assert not codex_result.command.error and codex_result.stage_candidate
    assert calls[0][0][:6] == ["opencode", "run", "--dir", str(tmp_path), "--format", "json"]
    assert calls[1][0][:5] == ["codex", "exec", "--json", "--sandbox", "workspace-write"]
    assert calls[1][0][-3:] == ["--cd", str(tmp_path), "-"]
    assert "frozen tests" in calls[1][1]["input_text"]
    assert "for SmartWorkmate to commit" in calls[1][1]["input_text"]
    assert all(options["cwd"] == tmp_path and options["timeout"] > 0 for _, options in calls)


def test_multica_receipt_uses_issue_id_and_persists_dispatch(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    request = _request(workspace)
    adapter = MulticaBackend()
    monkeypatch.setattr(adapter, "discover", lambda: "configured-multica")
    monkeypatch.setenv("SWM_MULTICA_ASSIGNEE_ID", "agent-id")
    calls = []

    def perform(command, **options):
        calls.append(command)
        assert options["cwd"] == tmp_path and options["multica"]
        if command[1:3] == ["issue", "create"]:
            path = Path(command[command.index("--description-file") + 1])
            assert "frozen tests" in path.read_text(encoding="utf-8")
            return CommandResult(0, '{"id":"issue-id"}', "")
        if command[1:3] == ["issue", "runs"]:
            return CommandResult(0, '[{"agent_id":"agent-id","status":"completed"}]', "")
        if command[1:4] == ["issue", "comment", "add"]:
            path = Path(command[command.index("--content-file") + 1])
            assert "PASSED" in path.read_text(encoding="utf-8")
            return CommandResult(0, "", "")
        return CommandResult(0, '{"status":"todo"}', "")

    monkeypatch.setattr(remote, "run_command", perform)
    assert adapter.execute(request).command.exit_code == 0
    assert calls[1][1:5] == ["issue", "status", "issue-id", "todo"]
    assert request.state["multica_issue"] == "issue-id" and not request.state["remote_pending"]
    assert adapter.report(request, "PASSED", "Checks passed") is None
    assert adapter.report(request, "PASSED", "Checks passed") is None
    assert sum(call[1:4] == ["issue", "comment", "add"] for call in calls) == 1


def test_multica_unknown_create_reconciles_existing_id_without_redispatch(tmp_path, monkeypatch):
    workspace = tmp_path / "worktree"
    workspace.mkdir()
    request = _request(workspace)
    adapter = MulticaBackend()
    monkeypatch.setenv("SWM_MULTICA_ASSIGNEE_ID", "agent-id")
    monkeypatch.setattr(adapter, "discover", lambda: "multica")
    calls = []

    def perform(command, **options):
        calls.append(command[2])
        if command[2] == "create":
            return CommandResult(None, "", "", "network timeout")
        if command[2] == "search":
            return CommandResult(0, json.dumps({
                "issues": [{
                    "title": request.state["multica_title"], "assignee_id": "agent-id",
                    "id": "found-id",
                }],
            }), "")
        return CommandResult(0, '[{"agent_id":"agent-id","status":"completed"}]', "")

    monkeypatch.setattr(remote, "run_command", perform)
    assert not adapter.execute(request).retryable
    assert request.state["remote_pending"]
    assert adapter.reconcile(request) is None
    assert request.state["multica_issue"] == "found-id"
    assert calls == ["create", "search", "runs"]


def test_orca_waits_for_accepted_request_in_the_selected_worktree(tmp_path, monkeypatch):
    adapter = OrcaBackend()
    request = _request(tmp_path)
    monkeypatch.setattr(adapter, "discover", lambda: "orca-ide")
    monkeypatch.setenv("SWM_ORCA_SESSION_ID", "local-session")
    calls = []

    def perform(command, **options):
        calls.append(command)
        assert options["cwd"] == tmp_path
        responses = {
            "list": [{"orcaSessionId": "local-session"}],
            "send": {"requestId": "message-id"},
            "wait": {"done": True, "outcome": "success"},
        }
        return CommandResult(0, json.dumps(responses[command[2]]), "")

    monkeypatch.setattr(remote, "run_command", perform)
    assert adapter.execute(request).command.exit_code == 0
    assert calls[0][3:5] == ["--worktree", f"path:{tmp_path}"]
    assert calls[1][3] == "orca_session_id:local-session"
    assert calls[2][3] == "message-id"
    assert not request.state["remote_pending"]
    mapping = adapter.export_workflow_mapping(
        {"start": "todo"}, [{"name": "delivery", "members": [{"role": "coder", "agent": "codex"}]}],
    )
    assert mapping["execution"]["backend"] == "orca"
    assert mapping["squads"][0]["agents"][0]["agent"] == "codex"


def test_kimaki_uses_local_worktree_and_does_not_retry_an_unknown_send(tmp_path, monkeypatch):
    adapter = KimakiBackend()
    request = _request(tmp_path)
    monkeypatch.setattr(adapter, "_launcher", lambda: ["kimaki"])
    monkeypatch.setenv("SWM_KIMAKI_CHANNEL_ID", "123")
    calls = []

    def perform(command, **options):
        calls.append(command)
        assert options["cwd"] == tmp_path
        return CommandResult(None, "", "", "bot timeout")

    monkeypatch.setattr(remote, "run_command", perform)
    assert not adapter.execute(request).retryable
    assert calls[0][1:4] == ["send", "--channel", "123"]
    assert calls[0][calls[0].index("--cwd") + 1] == str(tmp_path)
    assert calls[0][-1] == "--wait"
    assert adapter.reconcile(request)


def test_missing_optional_runtimes_have_doctor_guidance(tmp_path, monkeypatch):
    orca, kimaki = OrcaBackend(), KimakiBackend()
    monkeypatch.setattr(orca, "discover", lambda: None)
    monkeypatch.setattr(kimaki, "discover", lambda: None)
    probes = BackendRegistry([orca, kimaki]).doctor(tmp_path)
    for result in probes["tools"][-2:]:
        assert result["status"] == "missing"
        assert not result["available"] and result["executable"] is None
        assert result["guidance"]
