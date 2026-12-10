from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from smartworkmate.kimaki.tools import _resolve_kimaki_executable
from smartworkmate.worktree.process import CommandResult, excerpt, run_command

from .base import BackendResult, CliBackend, ExecutionRequest, executable, failure


def _json(result: CommandResult):
    if result.error or result.exit_code != 0:
        raise ValueError(result.error or excerpt(result.stderr or result.stdout))
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("The integration did not return valid JSON") from exc


def _object(result: CommandResult) -> dict:
    value = _json(result)
    if not isinstance(value, dict):
        raise ValueError("The integration did not return a JSON object")
    return value


class MulticaBackend(CliBackend):
    name = "multica"
    install = "Install Multica or point MULTICA_CLI_PATH at its CLI executable."
    capabilities = ("execute", "issue_dispatch", "result_receipt", "rework")
    version_args = ("version",)

    def discover(self) -> str | None:
        return executable("multica", "MULTICA_CLI_PATH")

    def check_configuration(self) -> str:
        if not os.getenv("SWM_MULTICA_ASSIGNEE_ID"):
            return "Set SWM_MULTICA_ASSIGNEE_ID to an agent with access to the task checkout."
        return ""

    def execute(self, request: ExecutionRequest) -> BackendResult:
        path = self.discover()
        if not path:
            return failure(self.install)
        if configuration := self.check_configuration():
            return failure(configuration)
        title = f"SWM {request.worktree.task_id} {request.run_id} attempt {request.attempt}"
        request.record("multica_issue", "")
        request.record("multica_title", title)
        request.record("remote_pending", f"Multica dispatch {title!r} is awaiting reconciliation.")
        cwd = request.worktree.path.parent
        with TemporaryDirectory(prefix="swm-multica-", dir=cwd) as temp:
            description = Path(temp) / "issue.md"
            description.write_text(request.prompt(), encoding="utf-8")
            args = [
                "issue", "create", "--title", title, "--description-file", str(description),
                "--status", "backlog", "--assignee-id", os.environ["SWM_MULTICA_ASSIGNEE_ID"],
                "--output", "json",
            ]
            if project := os.getenv("SWM_MULTICA_PROJECT_ID"):
                args.extend(["--project", project])
            try:
                issue = _object(self._run(path, cwd, *args))
                issue_id = issue["id"]
                if not isinstance(issue_id, str) or not issue_id:
                    raise ValueError("Created issue ID is missing")
                request.record("multica_issue", issue_id)
                _json(self._run(path, cwd, "issue", "status", issue_id, "todo", "--output", "json"))
            except (ValueError, KeyError) as exc:
                return failure(f"Multica dispatch outcome is unknown. {exc}")
        until = time.monotonic() + self.timeout_seconds
        while time.monotonic() < until:
            try:
                status = self._run_status(path, cwd, issue_id)
            except ValueError as exc:
                return failure(f"Cannot reconcile Multica issue {issue_id}: {exc}")
            if status in {"completed", "failed", "cancelled", "canceled", "interrupted"}:
                request.record("remote_pending", "")
                if status == "completed":
                    return BackendResult(CommandResult(0, f"Multica issue {issue_id} completed.", ""))
                return failure(f"Multica issue {issue_id} ended with {status}.", retryable=True)
            time.sleep(min(2.0, max(0, until - time.monotonic())))
        return failure(f"Multica issue {issue_id} is still in flight. Reconcile it before retrying.")

    @staticmethod
    def _run(path: str, cwd: Path, *args: str) -> CommandResult:
        return run_command([path, *args], cwd=cwd, timeout=15, multica=True)

    def _run_status(self, path: str, cwd: Path, issue_id: str) -> str | None:
        rows = _json(self._run(path, cwd, "issue", "runs", issue_id, "--output", "json"))
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Unexpected Multica issue runs response")
        if not rows:
            return None
        assignee = os.environ.get("SWM_MULTICA_ASSIGNEE_ID")
        if assignee and rows[0].get("agent_id") != assignee:
            raise ValueError("The active Multica run belongs to a different agent")
        return rows[0].get("status")

    def reconcile(self, request: ExecutionRequest) -> str | None:
        pending = super().reconcile(request)
        if not pending:
            return None
        path, issue_id = self.discover(), request.state.get("multica_issue")
        if not path:
            return pending
        cwd = request.worktree.path.parent
        try:
            if not issue_id:
                title = request.state.get("multica_title")
                if not title:
                    return pending
                args = ["issue", "search", title, "--include-closed", "--limit", "20", "--output", "json"]
                if project := os.getenv("SWM_MULTICA_PROJECT_ID"):
                    args.extend(["--project", project])
                matches = _object(self._run(path, cwd, *args))
                rows = matches.get("issues", [])
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    return pending
                exact = [
                    row for row in rows
                    if row.get("title") == title
                    and row.get("assignee_id") == os.getenv("SWM_MULTICA_ASSIGNEE_ID")
                    and isinstance(row.get("id"), str)
                ]
                if len(exact) != 1:
                    return pending
                issue_id = exact[0]["id"]
                request.record("multica_issue", issue_id)
            status = self._run_status(path, cwd, issue_id)
        except ValueError as exc:
            return f"{pending} {exc}"
        if status in {"completed", "failed", "cancelled", "canceled", "interrupted"}:
            request.record("remote_pending", "")
            return None
        return pending

    def report(self, request: ExecutionRequest, status: str, message: str) -> str | None:
        path, issue_id = self.discover(), request.state.get("multica_issue")
        if not path or not issue_id or request.state.get("remote_pending"):
            return None
        marker = f"receipt:{issue_id}"
        if request.state.get(marker):
            return None
        request.record(marker, "attempted")
        cwd = request.worktree.path.parent
        with TemporaryDirectory(prefix="swm-receipt-", dir=cwd) as temp:
            comment = Path(temp) / "result.md"
            comment.write_text(
                f"SmartWorkmate verification for attempt {request.attempt} returned "
                f"`{status}`.\n\n{excerpt(message, 1000)}\n", encoding="utf-8",
            )
            result = self._run(
                path, cwd, "issue", "comment", "add", issue_id,
                "--content-file", str(comment), "--output", "table",
            )
            if result.error or result.exit_code != 0:
                return f"Multica receipt outcome is unknown for issue {issue_id}."
        request.record(marker, "delivered")
        return None


class OrcaBackend(CliBackend):
    name = "orca"
    install = "Install Orca Desktop and register its CLI (orca-ide on Linux)."
    capabilities = ("execute", "orchestration", "export_workflow_mapping", "rework")

    def discover(self) -> str | None:
        if os.getenv("SWM_ORCA_EXECUTABLE"):
            return executable("orca", "SWM_ORCA_EXECUTABLE")
        return executable("orca-ide") or (
            executable("orca") if os.name == "nt" or sys.platform == "darwin" else None
        )

    def check_configuration(self) -> str:
        if not os.getenv("SWM_ORCA_SESSION_ID"):
            return "Set SWM_ORCA_SESSION_ID to a local Orca chat agent in the task worktree."
        return ""

    def execute(self, request: ExecutionRequest) -> BackendResult:
        path = self.discover()
        if not path:
            return failure(self.install)
        if configuration := self.check_configuration():
            return failure(configuration)
        root = request.worktree.path
        session = os.environ["SWM_ORCA_SESSION_ID"]
        selector = session if ":" in session else f"orca_session_id:{session}"
        try:
            listing = _json(run_command(
                [path, "agent", "list", "--worktree", f"path:{root}", "--json"],
                cwd=root, timeout=15,
            ))
            if not _listed_session(listing, session.split(":", 1)[-1]):
                return failure(f"The Orca chat session is not registered in {root}.")
        except ValueError as exc:
            return failure(str(exc))
        request.record("orca_request", "")
        request.record("remote_pending", f"Orca chat session {selector} is awaiting reconciliation.")
        try:
            sent = _object(run_command(
                [path, "agent", "send", selector, request.prompt(), "--json"], cwd=root, timeout=20,
            ))
            nested = sent.get("result", sent)
            request_id = nested.get("requestId") or nested.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                raise ValueError("Orca did not return an accepted request ID")
            request.record("orca_request", request_id)
            answer = self._wait(path, root, request_id, int(self.timeout_seconds))
        except (ValueError, AttributeError) as exc:
            return failure(str(exc))
        outcome = (answer.get("outcome") or answer.get("status"))
        if answer.get("done") is True or outcome == "success":
            request.record("remote_pending", "")
        if outcome != "success":
            return failure(f"Orca request {request_id} returned {outcome}.",
                           retryable=not request.state.get("remote_pending"))
        return BackendResult(CommandResult(0, json.dumps(answer, ensure_ascii=False), ""))

    @staticmethod
    def _wait(path: str, root: Path, request_id: str, timeout: int) -> dict:
        answer = _object(run_command(
            [path, "agent", "wait", request_id, "--timeout", str(timeout), "--json"],
            cwd=root, timeout=timeout + 5,
        ))
        nested = answer.get("result", answer)
        if not isinstance(nested, dict):
            raise ValueError("Unexpected Orca request status")
        return nested

    def reconcile(self, request: ExecutionRequest) -> str | None:
        pending = super().reconcile(request)
        path, request_id = self.discover(), request.state.get("orca_request")
        if pending and path and request_id:
            try:
                status = self._wait(path, request.worktree.path, request_id, 1)
            except ValueError:
                return pending
            if status.get("done") is True or status.get("outcome") == "success":
                request.record("remote_pending", "")
                return None
        return pending

    @staticmethod
    def export_workflow_mapping(workflow: dict, squads: list[dict]) -> dict:
        """Map project workflow states and workgroup roles onto Orca agent selectors."""
        return {
            "version": 1,
            "workflow": workflow,
            "squads": [
                {
                    "name": squad["name"],
                    "agents": [
                        {"role": member["role"], "agent": member.get("agent", "default")}
                        for member in squad.get("members", [])
                    ],
                }
                for squad in squads
            ],
            "execution": {"backend": "orca", "worktree_selector": "path:<task-worktree>"},
        }


class KimakiBackend(CliBackend):
    name = "kimaki"
    install = "Install Kimaki and run its bot for a channel bound to the repository."
    capabilities = ("execute", "channel_thread", "rework")

    def _launcher(self) -> list[str] | None:
        try:
            command = _resolve_kimaki_executable()
        except ValueError:
            return None
        path = executable(command[0])
        return [path, *command[1:]] if path else None

    def discover(self) -> str | None:
        launcher = self._launcher()
        return launcher[0] if launcher else None

    def check_configuration(self) -> str:
        if not os.getenv("SWM_KIMAKI_CHANNEL_ID"):
            return "Set SWM_KIMAKI_CHANNEL_ID to a local bot channel mapped to this repository."
        return ""

    def execute(self, request: ExecutionRequest) -> BackendResult:
        launcher = self._launcher()
        if not launcher:
            return failure(self.install)
        if configuration := self.check_configuration():
            return failure(configuration)
        root = request.worktree.path
        channel = os.environ["SWM_KIMAKI_CHANNEL_ID"]
        request.record("remote_pending", f"Kimaki channel {channel} may have received the task.")
        result = run_command(
            [*launcher, "send", "--channel", channel,
             "--name", f"SWM {request.worktree.task_id} {request.run_id} attempt {request.attempt}",
             "--cwd", str(root), "--prompt", request.prompt(), "--wait"],
            cwd=root, timeout=self.timeout_seconds,
        )
        if result.error or result.exit_code != 0:
            return BackendResult(result, retryable=False)
        request.record("remote_pending", "")
        return BackendResult(result)


def _listed_session(value, session_id: str) -> bool:
    if isinstance(value, list):
        return any(_listed_session(item, session_id) for item in value)
    if isinstance(value, dict):
        identifier = value.get("id") or value.get("orcaSessionId") or value.get("sessionId")
        if isinstance(identifier, str) and identifier.removeprefix("orca_session_id:") == session_id:
            return True
        return any(
            _listed_session(value[key], session_id)
            for key in ("agents", "sessions", "result") if key in value
        )
    return False
