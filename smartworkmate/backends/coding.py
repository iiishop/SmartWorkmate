from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

from smartworkmate.opencode.tools import _resolve_opencode_executable
from smartworkmate.worktree.process import CommandResult, excerpt, run_command

from .base import BackendResult, CliBackend, ExecutionRequest, executable, failure


def _json_events(result: CommandResult) -> CommandResult:
    if result.error or result.exit_code != 0:
        return result
    events = []
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    errors = [event for event in events if event.get("type") in {"error", "turn.failed"}]
    if errors:
        return replace(result, error=excerpt(json.dumps(errors[-1], ensure_ascii=False)))
    if not events and not result.output_limited:
        return replace(result, error="The coding CLI did not emit JSON execution events")
    return result


class OpenCodeBackend(CliBackend):
    name = "opencode"
    install = "Install the OpenCode CLI or set OPENCODE_EXECUTABLE to an installed launcher."
    capabilities = ("execute", "json", "rework")

    def _launcher(self) -> list[str] | None:
        parts = _resolve_opencode_executable()
        if parts[1:3] == ["-y", "opencode"]:
            # Discovery does not install software or start a network download.
            return None
        resolved = shutil.which(parts[0]) or (
            str(Path(parts[0]).resolve()) if Path(parts[0]).is_file() else None
        )
        return [resolved, *parts[1:]] if resolved else None

    def discover(self) -> str | None:
        launcher = self._launcher()
        return launcher[0] if launcher else None

    def execute(self, request: ExecutionRequest) -> BackendResult:
        launcher = self._launcher()
        if not launcher:
            return failure(self.install)
        result = run_command(
            [*launcher, "run", "--dir", str(request.worktree.path), "--format", "json",
             "--", request.prompt()],
            cwd=request.worktree.path, timeout=self.timeout_seconds,
        )
        return BackendResult(_json_events(result), retryable=result.error is None)


class CodexBackend(CliBackend):
    name = "codex"
    install = "Install the Codex CLI and sign in before dispatching tasks."
    capabilities = ("execute", "json", "rework", "draft")

    def discover(self) -> str | None:
        return executable("codex", "SWM_CODEX_EXECUTABLE")

    def execute(self, request: ExecutionRequest) -> BackendResult:
        path = self.discover()
        if not path:
            return failure(self.install)
        result = run_command(
            [path, "exec", "--json", "--sandbox", "workspace-write",
             "--cd", str(request.worktree.path), "-"],
            cwd=request.worktree.path, timeout=self.timeout_seconds, input_text=request.prompt(commit=False),
        )
        return BackendResult(_json_events(result), retryable=result.error is None, stage_candidate=True)

    def draft(self, prompt: str, cwd: Path) -> str | None:
        path = self.discover()
        if not path:
            return None
        result = run_command(
            [path, "exec", "--json", "--sandbox", "read-only", "--cd", str(cwd), "-"],
            cwd=cwd, timeout=30, input_text=prompt,
        )
        if result.exit_code != 0 or result.error:
            return None
        for line in reversed(result.stdout.splitlines()):
            try:
                event = json.loads(line)
                item = event.get("item", {})
                if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                    return item.get("text")
            except (json.JSONDecodeError, AttributeError):
                continue
        return None
