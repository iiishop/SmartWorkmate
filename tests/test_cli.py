from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from smartworkmate.acceptance_spec.cli import (
    _derive_output_base_name,
    _derive_task_id,
    _resolve_source_paths,
)


def test_cli_resolves_positional_task_path() -> None:
    kind, path = _resolve_source_paths(
        positional_task_md=Path("docs/tasks/TSK-2026-001.md"),
        task_md=None,
        asl_file=None,
    )
    assert kind == "task_md"
    assert path.name == "TSK-2026-001.md"


def test_cli_rejects_multiple_sources() -> None:
    with pytest.raises(ValueError):
        _resolve_source_paths(
            positional_task_md=Path("docs/tasks/TSK-2026-001.md"),
            task_md=None,
            asl_file=Path("spec.asl"),
        )


def test_cli_derives_output_base_name_from_task_file() -> None:
    task_path = Path("docs/tasks/TSK-2026-777-demo.md")
    assert (
        _derive_output_base_name(source_kind="task_md", source_path=task_path)
        == "TSK-2026-777-demo"
    )
    assert (
        _derive_task_id(source_kind="task_md", source_path=task_path)
        == "TSK-2026-777-demo"
    )


def test_acceptance_cli_writes_utf8_to_redirected_output(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    task = tmp_path / "验收任务.md"
    source = (
        "## 交付验收\r\n\r\n```asl\r\nusing python;\r\n"
        "test math.sqrt as sqrt;\r\ngiven {}\r\nexpect { sqrt(4) == 2; }\r\n```\r\n"
    )
    task.write_bytes(source.encode("utf-8"))
    output = tmp_path / "验收 结果"
    result = subprocess.run(
        [sys.executable, "-m", "smartworkmate.acceptance_spec.cli", str(task),
         "--output-dir", str(output)],
        cwd=tmp_path, capture_output=True, timeout=30, check=False,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    stdout = result.stdout.decode("utf-8")
    verdict = output / "验收任务.lvf"
    assert "验收任务" in stdout
    assert f"saved_lvf={verdict}" in stdout
    assert "status=pass" in stdout
    assert "status=pass" in verdict.read_text(encoding="utf-8")
