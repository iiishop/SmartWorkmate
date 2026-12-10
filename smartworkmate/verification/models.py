from __future__ import annotations

import re
import shlex
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from smartworkmate.worktree import task_key


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def repo_path(value: str) -> str:
    raw = value.strip().replace("\\", "/")
    path = PurePosixPath(raw)
    if (
        not path.parts or path.is_absolute()
        or any(part.casefold() in {"..", ".git"} for part in path.parts)
        or any(char in raw for char in "\0\r\n:")
    ):
        raise ValueError(f"Expected a repository-relative file or directory: {value!r}")
    return path.as_posix()


class SuiteCheck(RequestModel):
    kind: Literal["command", "pytest", "exit_code", "regex", "file_sha256"] = Field(
        default="command", validation_alias=AliasChoices("kind", "type"),
    )
    key: str = Field(default="", validation_alias=AliasChoices("key", "id"))
    title: str = Field(default="", validation_alias=AliasChoices("title", "name", "label"))
    command: list[str] | str | None = Field(
        default=None, validation_alias=AliasChoices("command", "argv"),
    )
    args: list[str] = Field(default_factory=list)
    expected_exit_code: int = Field(
        default=0, validation_alias=AliasChoices("expected_exit_code", "exit_code"),
    )
    regex: str | None = Field(default=None, validation_alias=AliasChoices("regex", "pattern"))
    stream: Literal["stdout", "stderr", "combined"] = "combined"
    path: str | None = None
    sha256: str | None = Field(
        default=None, validation_alias=AliasChoices("sha256", "expected_sha256"),
    )
    timeout_seconds: float = Field(default=120, gt=0, le=1800)

    @model_validator(mode="after")
    def valid_check(self):
        if isinstance(self.command, str):
            # JSON argv is also accepted so paths with whitespace are unambiguous.
            self.command = shlex.split(self.command)
        if self.kind in {"command", "exit_code", "regex"} and not self.command:
            raise ValueError(f"{self.kind} checks need a command")
        if self.command is not None and any("\0" in arg for arg in self.command):
            raise ValueError("Command arguments cannot contain NUL")
        if self.kind == "pytest" and self.expected_exit_code != 0:
            raise ValueError("A pytest check must require a successful test run")
        if self.kind == "regex" and self.regex is None:
            raise ValueError("Regex checks need a pattern")
        if self.regex is not None:
            try:
                re.compile(self.regex)
            except re.error as exc:
                raise ValueError(f"Invalid regex: {exc}") from exc
        if self.path is not None:
            self.path = repo_path(self.path)
        if self.kind == "file_sha256" and (
            not self.path or not re.fullmatch(r"[0-9a-fA-F]{64}", self.sha256 or "")
        ):
            raise ValueError("File SHA-256 checks need a path and a 64-digit SHA-256")
        if self.sha256:
            self.sha256 = self.sha256.lower()
        return self


class SuiteSpec(RequestModel):
    checks: list[SuiteCheck] = Field(default_factory=list, max_length=100)


DemoScenario = Literal["fail_rework_pass", "tamper_detect", "pass_immediately"]
AttemptLimit = Annotated[int, Field(ge=1, le=20)]
Title = Annotated[str, Field(min_length=1, max_length=300)]
AslSource = Annotated[str, Field(max_length=100_000)]
ProtectedPaths = Annotated[list[str], Field(max_length=200)]
Status = Literal[
    "DRAFT", "FROZEN", "RUNNING", "VERIFYING", "REWORK", "PASSED",
    "TAMPER_DETECTED", "BLOCKED",
]
GateStatus = Literal["pending", "running", "passed", "failed", "tamper"]
ACTIVE_STATES = {"RUNNING", "VERIFYING", "REWORK"}
DEFAULT_PROTECTED_PATHS = (
    ".gitattributes", "AGENTS.md", "contracts", "docs/acceptances", "tests",
    "conftest.py", "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml",
    "setup.cfg", "tox.ini", "pyproject.toml", "uv.lock",
)


class TaskCreate(RequestModel):
    task_id: str | None = None
    title: Title
    description: str = Field(default="", max_length=100_000)
    backend: str = "demo"
    asl_spec: AslSource = ""
    suite_checks: list[SuiteCheck] = Field(default_factory=list, max_length=100)
    protected_paths: ProtectedPaths = Field(default_factory=list)
    max_attempts: AttemptLimit = 2
    freeze_fin: bool = False
    demo_scenario: DemoScenario | None = None
    # The local adapter runs a task-owned command, distinct from the checks.
    command: list[str] | None = None

    @field_validator("task_id")
    @classmethod
    def valid_task_id(cls, value):
        if value is not None:
            task_key(value)
        return value

    @field_validator("protected_paths")
    @classmethod
    def valid_paths(cls, values):
        return sorted({repo_path(value) for value in values})


class TaskPatch(RequestModel):
    title: Title | None = None
    description: str | None = Field(default=None, max_length=100_000)
    backend: str | None = None
    asl_spec: AslSource | None = None
    suite_checks: list[SuiteCheck] | None = Field(default=None, max_length=100)
    protected_paths: ProtectedPaths | None = None
    max_attempts: AttemptLimit | None = None
    archived: bool | None = None

    @model_validator(mode="after")
    def reject_explicit_null(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Task fields cannot be cleared with null")
        return self


class Gate(BaseModel):
    key: str
    title: str
    status: GateStatus = "pending"
    detail: str = ""


def new_gates() -> list[Gate]:
    return [
        Gate(key="gate_1_fin_freeze", title="--FIN-- Spec Freeze"),
        Gate(key="gate_2_worktree_guard", title="Worktree & Protected Diff Guard"),
        Gate(key="gate_3_asl_suite", title="ASL + Suite Execution"),
        Gate(key="gate_4_head_clean_pin", title="HEAD SHA & Clean Tree Pin"),
        Gate(key="gate_5_proof_bundle", title="Signed .lvf Proof Bundle"),
    ]


class Check(BaseModel):
    key: str
    title: str
    kind: str
    status: Literal["passed", "failed"]
    detail: str
    duration_ms: int
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""


class Attempt(BaseModel):
    attempt: int
    status: Literal["PASSED", "FAILED", "TAMPER_DETECTED"]
    message: str
    exit_code: int | None = None
    checks: list[Check] = Field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    head_sha: str | None = None


class ProofBundle(BaseModel):
    task_id: str
    run_id: str
    attempt: int
    created_at: str
    spec_sha256: str
    protected_paths_sha256: str
    head_sha: str
    clean_tree: bool
    gates: list[Gate]
    checks: list[Check]
    step_timings_ms: dict[str, int]
    logs_excerpt: dict[str, str]
    diff_summary: str
    lvf_sha256: str
    bundle_sha256: str
    signature: str
    stale: bool = False


class ProofResponse(BaseModel):
    task_id: str
    proof: ProofBundle | None = None
    lvf: str | None = None
    stale: bool = False
    stale_reason: str | None = None
    diff_summary: str = ""
    stdout: str = ""
    stderr: str = ""


class TaskSummary(BaseModel):
    task_id: str
    title: str
    description: str
    backend: str
    status: Status
    fin_frozen: bool
    max_attempts: int
    archived: bool = False
    created_at: str
    updated_at: str
    attempt: int
    worktree_active: bool
    stale: bool = False


class TaskDetail(TaskSummary):
    asl_spec: str
    suite_checks: list[SuiteCheck]
    protected_paths: list[str]
    demo_scenario: DemoScenario | None = None
    spec_sha256: str | None = None
    protected_paths_sha256: str | None = None
    gates: list[Gate]
    latest_proof: ProofBundle | None = None
    latest_lvf: str | None = None
    attempts_history: list[Attempt]
    worktree_path: str | None = None
    worktree_branch: str | None = None
    last_error: str | None = None


class FrozenSpec(BaseModel):
    base_sha: str
    spec_sha256: str
    protected_paths_sha256: str
    definition_sha256: str
    filesystem_sha256: str
    signature: str


class TaskRecord(BaseModel):
    definition: TaskCreate
    task_id: str
    created_at: str
    updated_at: str
    status: Status = "DRAFT"
    archived: bool = False
    freeze: FrozenSpec | None = None
    gates: list[Gate] = Field(default_factory=new_gates)
    current_attempt: int = 0
    attempts_history: list[Attempt] = Field(default_factory=list)
    run_id: str | None = None
    proof_run_id: str | None = None
    last_error: str | None = None
    backend_state: dict[str, str] = Field(default_factory=dict)
