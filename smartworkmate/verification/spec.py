from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path

from smartworkmate.acceptance_spec import compile_to_ir, generate_pytest_module, parse_spec
from smartworkmate.acceptance_spec.ir import IRSpec
from smartworkmate.acceptance_spec.lexer import LexError
from smartworkmate.acceptance_spec.parser import ParseError
from smartworkmate.acceptance_spec.semantic import SemanticValidationError
from smartworkmate.worktree import git_bytes

from .models import DEFAULT_PROTECTED_PATHS, SuiteCheck, TaskCreate, repo_path


class TamperDetected(ValueError):
    pass


def canonical(value) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def file_digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def asl_body(source: str) -> str:
    normalized = source.replace("\r\n", "\n").replace("\r", "\n").rstrip()
    if normalized.split("\n")[-1] == "--FIN--":
        return normalized[:-len("--FIN--")].rstrip()
    return normalized


def spec_digest(title: str, source: str, checks: list[SuiteCheck]) -> str:
    return digest({
        "title": title.strip(),
        "asl_spec": asl_body(source),
        "suite_checks": [check.model_dump(mode="json") for check in checks],
    })


def compile_asl(source: str) -> tuple[IRSpec, str]:
    ir = compile_to_ir(parse_spec(source))
    if not ir.statements:
        raise ValueError("ASL requires at least one expect assertion")
    generated = generate_pytest_module(ir)
    compile(generated, "test_asl_generated.py", "exec")
    return ir, generated


def lint_asl(title: str, source: str, checks: list[SuiteCheck]) -> dict:
    body = asl_body(source)
    result = {
        "valid": False,
        "errors": [],
        "assertions_count": 0,
        "compiled_tests_preview": "",
        "spec_sha256": spec_digest(title, body, checks),
        "human_checks": [_human_suite_check(check) for check in checks],
        "fin_normalized_preview": f"{body}\n--FIN--" if body else "--FIN--",
    }
    if not body and checks:
        result["valid"] = True
        return result
    try:
        ir, generated = compile_asl(body)
        result.update(
            valid=True,
            assertions_count=sum(
                len(statement.value_checks) + len(statement.perf_checks)
                for statement in ir.statements
            ),
            compiled_tests_preview=generated,
            human_checks=[*_human_asl_checks(ir), *result["human_checks"]],
        )
    except SemanticValidationError as exc:
        result["errors"] = [
            {"line": error.line, "column": error.column, "message": error.message}
            for error in exc.errors
        ]
    except (ValueError, SyntaxError, RecursionError, KeyError) as exc:
        match = re.search(r" at (\d+):(\d+)$", str(exc)) if isinstance(exc, (LexError, ParseError)) else None
        line, column = (int(value) for value in match.groups()) if match else (1, 1)
        result["errors"] = [{"line": line, "column": column, "message": str(exc)}]
    return result


_COMPARISONS = {
    "==": "等于", "!=": "不等于", "<": "小于", ">": "大于",
    "<=": "小于或等于", ">=": "大于或等于",
}


def _human_asl_checks(ir: IRSpec) -> list[str]:
    descriptions = []
    for statement in ir.statements:
        for check in statement.value_checks:
            left = check.left_code
            output = f"{left} 的输出" if "(" in left else f"{left} "
            descriptions.append(f"检查 {output}是否{_COMPARISONS[check.op]} {check.right_code}")
        for check in statement.perf_checks:
            target = statement.bound_call_code or "这项操作"
            label = "第 95 百分位耗时" if check.metric == "p95_ms" else "平均耗时"
            descriptions.append(
                f"检查 {target} 执行 {check.sample_count} 次的{label}是否"
                f"{_COMPARISONS[check.op]} {check.threshold:g} 毫秒"
            )
    return descriptions


def _human_suite_check(check: SuiteCheck) -> str:
    if check.kind == "file_sha256":
        return f"检查文件 {check.path} 的内容是否和约定的 SHA-256 一致"
    if check.kind == "pytest":
        selection = check.path or " ".join(check.args) or "仓库中的测试"
        description = f"检查 {selection} 能否全部通过"
    else:
        command = " ".join(check.command or [])
        description = f"检查命令（{command}）的退出码是否为 {check.expected_exit_code}"
    if check.regex is not None:
        stream_name = {"stdout": "标准输出", "stderr": "错误输出", "combined": "输出"}[check.stream]
        description += f"，并确认{stream_name}匹配 {check.regex}"
    return description


def protected_paths(task: TaskCreate) -> list[str]:
    # A declared SHA check describes the expected output and may intentionally
    # target a file the agent must create. Pytest source paths are test inputs.
    paths = set(DEFAULT_PROTECTED_PATHS).union(task.protected_paths)
    for check in task.suite_checks:
        if check.kind != "pytest":
            continue
        if check.path:
            paths.add(check.path)
        # pytest accepts Python paths and node selectors in its argument list.
        for argument in check.args:
            selected = argument.split("::", 1)[0]
            if not selected.startswith("-") and selected.endswith(".py"):
                paths.add(repo_path(selected))
    return sorted(paths)


def committed_protected_digest(root: Path, sha: str, paths: list[str]) -> str:
    manifest = git_bytes(root, "--literal-pathspecs", "ls-tree", "-r", "-z",
                         "--full-tree", sha, "--", *paths)
    return digest({"paths": paths, "git_manifest_sha256": hashlib.sha256(manifest).hexdigest()})


def filesystem_protected_digest(root: Path, paths: list[str]) -> str:
    manifest: dict[str, tuple[str, ...]] = {}

    def visit(path: Path) -> None:
        relative = path.relative_to(root).as_posix()
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return
        if path.resolve() != path or path.is_symlink():
            raise TamperDetected(f"Protected path is a symlink or junction: {relative}")
        if stat.S_ISDIR(mode):
            manifest[relative] = ("directory",)
            for child in path.iterdir():
                visit(child)
        elif stat.S_ISREG(mode):
            manifest[relative] = (
                "file", str(bool(mode & stat.S_IXUSR)), file_digest(path),
            )
        else:
            raise TamperDetected(f"Protected path is not a regular file or directory: {relative}")

    for name in paths:
        selected = root / name
        # An ancestor link can redirect a protected path before its own lstat.
        if selected.resolve().is_relative_to(root) and selected.resolve() == selected:
            visit(selected)
        else:
            raise TamperDetected(f"Protected path traverses a symbolic link: {name}")
    return digest({"paths": paths, "files": manifest})
