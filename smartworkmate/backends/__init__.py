"""Execution adapters and runtime discovery for SmartWorkmate."""

from __future__ import annotations

from pathlib import Path

from .base import (
    BackendResult, ExecutionBackend, ExecutionRequest, executable, tool_probe, utc_now,
)
from .coding import CodexBackend, OpenCodeBackend
from .local import LocalCommandBackend, ScriptedDemoBackend
from .remote import KimakiBackend, MulticaBackend, OrcaBackend

__all__ = [
    "BackendRegistry", "BackendResult", "ExecutionBackend", "ExecutionRequest",
    "CodexBackend", "KimakiBackend", "LocalCommandBackend", "MulticaBackend",
    "OpenCodeBackend", "OrcaBackend", "ScriptedDemoBackend", "doctor",
]


class BackendRegistry:
    def __init__(self, backends: list[ExecutionBackend] | None = None):
        if backends is None:
            backends = [
                MulticaBackend(), OpenCodeBackend(), CodexBackend(), OrcaBackend(),
                KimakiBackend(), ScriptedDemoBackend(), LocalCommandBackend(),
            ]
        self._backends = {backend.name: backend for backend in backends}

    def get(self, name: str) -> ExecutionBackend:
        canonical = {"scripted_demo": "demo", "local_command": "local"}.get(name, name)
        try:
            return self._backends[canonical]
        except KeyError as exc:
            raise ValueError(f"Unknown execution backend: {name}") from exc

    def doctor(self, cwd: Path) -> dict:
        tools = [
            tool_probe("git", executable("git"), cwd, install="Install Git (2.31 or newer)."),
            tool_probe("uv", executable("uv"), cwd, install="Install uv."),
            *(backend.doctor(cwd) for backend in self._backends.values()),
        ]
        return {"checked_at": utc_now(), "tools": tools}


def doctor(cwd: Path | None = None) -> dict:
    return BackendRegistry().doctor(cwd or Path.cwd())
