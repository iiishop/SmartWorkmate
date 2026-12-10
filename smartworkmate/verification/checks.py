from __future__ import annotations

import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from smartworkmate.acceptance_spec.pytest_runner import PytestRunResult
from smartworkmate.acceptance_spec.reporting import build_statement_plans, build_verdict_from_pytest
from smartworkmate.worktree.process import CommandResult, excerpt, run_command

from .models import Check, SuiteCheck, TaskCreate
from .spec import asl_body, compile_asl, file_digest

# Load the verifier's installed pytest before putting the candidate on sys.path.
_PYTEST_ENTRY = (
    "import sys, pytest; root = sys.argv.pop(1); "
    "sys.path[:0] = [root, root + '/src']; raise SystemExit(pytest.main(sys.argv[1:]))"
)


def execute_checks(
    task: TaskCreate, root: Path, task_id: str, run_id: str,
) -> Iterator[Check]:
    if body := asl_body(task.asl_spec):
        yield _run_asl(body, root, task_id, run_id)
    for index, step in enumerate(task.suite_checks, start=1):
        yield _run_step(step, index, root)


def _pytest(
    root: Path, args: list[str], junit: Path, timeout: float, *, isolation: bool = False,
) -> CommandResult:
    # Isolated mode ignores PYTHONUTF8, so select UTF-8 at interpreter startup.
    command = [sys.executable, "-I", "-B", "-X", "utf8", "-c", _PYTEST_ENTRY, str(root)]
    if isolation:
        command.extend(["-c", os.devnull, "--noconftest", "--rootdir", str(junit.parent)])
    # Remove ambient flags that can select fewer tests or change exit semantics.
    env = {"PYTEST_ADDOPTS": "", "PYTEST_PLUGINS": ""}
    if isolation:
        env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    return run_command(
        [*command, *args, "-q", "-p", "no:cacheprovider", "--junitxml", str(junit)],
        cwd=root, timeout=timeout, extra_env=env,
    )


def _junit_error(junit: Path) -> str | None:
    try:
        report = ET.parse(junit).getroot()
    except (ET.ParseError, OSError):
        return "pytest did not produce a valid JUnit report"
    cases = list(report.iter("testcase"))
    if not cases:
        return "pytest recorded no executed test cases"
    skipped = sum(case.find("skipped") is not None for case in cases)
    bad = sum(case.find("failure") is not None or case.find("error") is not None for case in cases)
    if bad or skipped:
        return f"pytest recorded {bad} failure(s) or error(s) and {skipped} skipped case(s)"
    return None


def _check(
    key: str, title: str, kind: str, started: float, failure: str | None,
    detail: str, process: CommandResult | None = None,
) -> Check:
    return Check(
        key=key, title=title, kind=kind, status="failed" if failure else "passed",
        detail=excerpt(failure or detail), duration_ms=round((time.monotonic() - started) * 1000),
        exit_code=process.exit_code if process else None,
        stdout=excerpt(process.stdout) if process else "",
        stderr=excerpt(process.stderr) if process else "",
    )


def _run_asl(source: str, root: Path, task_id: str, run_id: str) -> Check:
    started = time.monotonic()
    with TemporaryDirectory(prefix="swm-asl-") as temp:
        temp_root = Path(temp).resolve()
        ir, code = compile_asl(source)
        generated = temp_root / "test_asl_generated.py"
        generated.write_text(code, encoding="utf-8")
        junit = temp_root / "asl.xml"
        process = _pytest(root, [str(generated)], junit, 300, isolation=True)
        failure = process.error or _junit_error(junit)
        if process.exit_code != 0 and failure is None:
            failure = f"ASL pytest exited with {process.exit_code}"
        detail = f"{len(ir.statements)} ASL statement(s) passed"
        if junit.is_file():
            try:
                verdict = build_verdict_from_pytest(
                    task_id=task_id, run_id=run_id, spec_id="ASL",
                    statement_count=len(ir.statements),
                    run_result=PytestRunResult(
                        process.exit_code if process.exit_code is not None else -1,
                        process.stdout, process.stderr, [], junit,
                    ),
                    statement_plans=build_statement_plans(ir),
                )
            except ET.ParseError:
                failure = failure or "Invalid ASL JUnit report"
            else:
                detail = verdict.summary
                if verdict.status != "pass":
                    statements = [
                        f"statement {statement.statement_index}: {statement.detail}"
                        for spec in verdict.spec_results for statement in spec.statement_results
                        if statement.status != "pass"
                    ]
                    failure = "\n".join(statements) or failure or "ASL failed"
        return _check("asl", "ASL assertions", "asl", started, failure, detail, process)


def _run_step(step: SuiteCheck, index: int, root: Path) -> Check:
    started = time.monotonic()
    key = f"suite.{index}.{step.key}" if step.key else f"suite.{index}"
    title = step.title or f"Suite check {index} ({step.kind})"
    process = None
    failure = None
    detail = "Check passed"
    if step.kind == "file_sha256":
        assert step.path is not None
        path = root / step.path
        try:
            if path.resolve(strict=True) != path or not path.is_file():
                raise OSError("expected a regular file inside the worktree")
            actual = file_digest(path)
            detail = f"{step.path}: SHA-256 {actual}"
            if actual != step.sha256:
                failure = f"{detail}. Expected {step.sha256}"
        except (OSError, RuntimeError) as exc:
            failure = f"Cannot hash {step.path}: {exc}"
    elif step.kind == "pytest":
        with TemporaryDirectory(prefix="swm-suite-") as temp:
            junit = Path(temp).resolve() / "suite.xml"
            args = [*step.args, *([step.path] if step.path else [])]
            process = _pytest(root, args, junit, step.timeout_seconds)
            failure = process.error or _junit_error(junit)
    else:
        assert isinstance(step.command, list)
        process = run_command([*step.command, *step.args], cwd=root, timeout=step.timeout_seconds)
        failure = process.error
    if process is not None and failure is None:
        if process.exit_code != step.expected_exit_code:
            failure = f"Expected exit code {step.expected_exit_code}, got {process.exit_code}"
        elif step.regex is not None:
            if process.output_limited:
                failure = "Command output exceeded the limit for a complete regex check"
            else:
                streams = {
                    "stdout": process.stdout, "stderr": process.stderr,
                    "combined": f"{process.stdout}\n{process.stderr}",
                }
                if re.search(step.regex, streams[step.stream]) is None:
                    failure = f"Regex {step.regex!r} did not match {step.stream}"
        detail = f"Exit code {process.exit_code}"
    return _check(key, title, step.kind, started, failure, detail, process)
