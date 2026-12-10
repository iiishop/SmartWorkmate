from __future__ import annotations

from pathlib import Path

import pytest

from smartworkmate.worktree import git


@pytest.fixture
def verification_repo(tmp_path: Path) -> Path:
    root = (tmp_path / "repo").resolve()
    root.mkdir()
    git(root, "init", "--initial-branch=main")
    git(root, "config", "user.name", "SmartWorkmate Tests")
    git(root, "config", "user.email", "tests@smartworkmate.local")
    git(root, "config", "core.autocrlf", "false")
    git(root, "config", "commit.gpgSign", "false")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\nignored_module.py\n", encoding="utf-8")
    (root / "feature.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_feature.py").write_text(
        "from feature import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (root / "sample.bin").write_bytes(b"\x00\xff\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "Baseline")
    return root
