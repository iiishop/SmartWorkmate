from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from smartworkmate.backends import CodexBackend
from smartworkmate.verification.models import (
    AslSource, AttemptLimit, RequestModel, SuiteCheck, Title, repo_path,
)
from smartworkmate.verification.service import TaskService
from smartworkmate.verification.spec import asl_body, lint_asl
from smartworkmate.worktree import git_bytes


class LintRequest(RequestModel):
    asl_spec: AslSource
    title: str | None = Field(default=None, max_length=300)
    suite_checks: list[SuiteCheck] | None = Field(default=None, max_length=100)


class LintError(BaseModel):
    line: int
    column: int
    message: str


class LintResponse(BaseModel):
    valid: bool
    errors: list[LintError]
    assertions_count: int
    compiled_tests_preview: str
    spec_sha256: str
    fin_normalized_preview: str
    human_checks: list[str]


class DraftRequest(RequestModel):
    goal: str = Field(min_length=1, max_length=10_000)
    backend: str | None = None
    repo_hint: str | None = Field(default=None, max_length=1000)


class DraftCandidate(RequestModel):
    title: Title
    description: str
    asl_spec: AslSource
    suite_checks: list[SuiteCheck] = Field(default_factory=list, max_length=100)
    protected_paths: list[str] = Field(default_factory=list, max_length=200)
    max_attempts: AttemptLimit = 2
    rationale: str


class DraftResponse(DraftCandidate):
    generated_by: str
    human_checks: list[str]


def _draft_result(candidate: DraftCandidate, generated_by: str) -> DraftResponse | None:
    lint = lint_asl(candidate.title, candidate.asl_spec, candidate.suite_checks)
    if not lint["valid"]:
        return None
    try:
        paths = sorted({repo_path(path) for path in candidate.protected_paths})
    except ValueError:
        return None
    return DraftResponse(
        **candidate.model_dump(exclude={"protected_paths", "asl_spec"}),
        asl_spec=asl_body(candidate.asl_spec), protected_paths=paths,
        generated_by=generated_by, human_checks=lint["human_checks"],
    )


def draft_from_goal(request: DraftRequest, service: TaskService) -> DraftResponse:
    goal = request.goal.strip()
    if not goal:
        raise ValueError("A natural-language goal is required")
    if request.backend:
        backend = service.registry.get(request.backend)
        if isinstance(backend, CodexBackend):
            generated = _agent_draft(request, backend, service.repo_root)
            if generated is not None:
                return generated
    return _template_draft(goal, service.repo_root)


def _agent_draft(
    request: DraftRequest, backend: CodexBackend, root: Path,
) -> DraftResponse | None:
    prompt = (
        "Propose a SmartWorkmate acceptance task using JSON only. Return title, description, "
        "asl_spec, suite_checks, protected_paths, max_attempts, rationale. Use Python ASL "
        "syntax: using python; test package.function as example; given {} "
        "expect { example(2) == 4; }. Use at least one concrete check of the requested "
        "behavior. Prefer ASL; suite checks may specify kind=pytest and a repository-relative "
        "path. Use read-only review.\n"
        f"Goal: {request.goal}\nRepository hint: {request.repo_hint or ''}"
    )
    text = backend.draft(prompt, root)
    if not isinstance(text, str):
        return None
    if match := re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text.strip(), flags=re.S):
        text = match[1]
    try:
        candidate = DraftCandidate.model_validate_json(text)
    except ValidationError:
        return None
    if any(
        check.kind not in {"pytest", "file_sha256"} or check.args or check.command
        for check in candidate.suite_checks
    ):
        return None
    return _draft_result(candidate, backend.name)


def _template_draft(goal: str, root: Path) -> DraftResponse:
    title = next(line.strip() for line in goal.splitlines() if line.strip())[:160]
    defaults = {"title": title, "description": goal, "max_attempts": 2}
    if match := re.search(r"```asl\s*\n(.*?)```", goal, flags=re.S | re.I):
        candidate = DraftCandidate(
            **defaults, asl_spec=match[1], rationale="采用目标中提供的 ASL 验收断言。",
        )
        if result := _draft_result(candidate, "template"):
            return result
    example = re.search(
        r"\b([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\(([^()\n;{}]{0,300})\)"
        r"\s*(==|!=|<=|>=|<|>)\s*([^`\n;{}]{1,300})",
        goal,
    )
    if example:
        target, arguments, operator, expected = example.groups()
        alias = target.rsplit(".", 1)[-1]
        acceptance = (
            f"using python;\ntest {target} as {alias};\ngiven {{}}\n"
            f"expect {{ {alias}({arguments}) {operator} {expected.strip()}; }}\n"
        )
        candidate = DraftCandidate(
            **defaults, asl_spec=acceptance, rationale="把目标中的函数示例转成可运行的检查。",
        )
        if result := _draft_result(candidate, "template"):
            return result

    files = {
        name.decode("utf-8", errors="backslashreplace")
        for name in git_bytes(root, "ls-tree", "-r", "-z", "--name-only", "HEAD").split(b"\0")
        if name
    }
    mentioned = [name for name in re.findall(r"`([^`\n]+)`", goal) if name in files]
    tests = [
        name for name in mentioned if Path(name).name.startswith("test_") and name.endswith(".py")
    ]
    if not tests and any(name.startswith("tests/test_") and name.endswith(".py") for name in files):
        tests = ["tests"]
    anchor = next(
        (name for name in [*mentioned, "pyproject.toml", "README.md", *sorted(files)] if name in files),
        None,
    )
    function, subject = ("isfile", anchor) if anchor else ("isdir", ".")
    acceptance = (
        f"using python;\ntest os.path.{function} as exists_in_checkout;\ngiven {{}}\n"
        f"expect {{ exists_in_checkout({json.dumps(subject, ensure_ascii=False)}) == true; }}\n"
    )
    candidate = DraftCandidate(
        **defaults, asl_spec=acceptance,
        suite_checks=[SuiteCheck(kind="pytest", path=test) for test in tests],
        protected_paths=tests,
        rationale="先检查工作树中的文件和相关测试。冻结前可补充能验证目标行为的断言。",
    )
    result = _draft_result(candidate, "template")
    if result is None:
        raise ValueError("Could not draft a valid acceptance specification for this target")
    return result
