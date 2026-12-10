from __future__ import annotations

import hashlib
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


class GitError(ValueError):
    pass


# A calling shell or a test should never redirect Git to another checkout.
def git_environment() -> dict[str, str]:
    return {
        name: value for name, value in os.environ.items()
        if not name.startswith("GIT_")
        and name not in {"MULTICA_TOKEN", "MULTICA_TASK_CONFIG_ROOT"}
    }


def git_bytes(
    root: Path, *args: str, index: Path | None = None, discard_hooks: bool = False,
) -> bytes:
    env = git_environment()
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    command = ["git", "-C", str(root), "-c", "core.fsmonitor=false", "-c", "core.quotePath=false"]
    if index is not None:
        command.extend(("-c", "core.sparseCheckout=false", "-c", "core.ignoreStat=false"))
    if discard_hooks:
        command.extend(("-c", f"core.hooksPath={os.devnull}"))
    try:
        result = subprocess.run(
            [*command, *args], capture_output=True, env=env, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"Git could not run {args[0]}: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="backslashreplace").strip()
        raise GitError(detail or f"git {args[0]} exited with {result.returncode}")
    return result.stdout


def git(root: Path, *args: str, **kwargs) -> str:
    return git_bytes(root, *args, **kwargs).decode("utf-8", errors="backslashreplace").rstrip("\n")


def task_key(task_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", task_id):
        raise ValueError("task_id must be 1–64 letters, digits, underscores or hyphens")
    return hashlib.sha256(task_id.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class Worktree:
    task_id: str
    path: Path
    branch: str
    head_sha: str
    active: bool

    def to_dict(self) -> dict:
        result = asdict(self)
        result["path"] = str(self.path)
        return result


class GitWorktreeManager:
    def __init__(self, repo_root: Path | str):
        root = Path(repo_root).expanduser().resolve(strict=True)
        self.repo_root = Path(git(root, "rev-parse", "--show-toplevel")).resolve()
        self.common_dir = Path(git(
            self.repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir",
        )).resolve()
        self.state_dir = self.common_dir / "smartworkmate"
        self.worktrees_dir = self.state_dir / "worktrees"
        if self.repo_root.is_relative_to(self.worktrees_dir):
            raise GitError("Select the parent repository of the task worktree")

    def project(self) -> dict:
        return {
            "repo_root": str(self.repo_root),
            "branch": self.branch(self.repo_root),
            "head_sha": self.head(self.repo_root),
            "clean": self.clean(self.repo_root),
        }

    def path_for(self, task_id: str) -> Path:
        return self.worktrees_dir / f"task-{task_id}-{task_key(task_id)[:12]}"

    def branch_for(self, task_id: str) -> str:
        return f"smartworkmate/{self.path_for(task_id).name}"

    def get(self, task_id: str) -> Worktree | None:
        path = self.path_for(task_id)
        entries = self._registered()
        return self._get_registered(task_id, path, entries.get(path))

    def create(self, task_id: str, base_sha: str) -> Worktree:
        path = self.path_for(task_id)
        branch = self.branch_for(task_id)
        self.worktrees_dir.mkdir(parents=True, exist_ok=True)
        if self.worktrees_dir.resolve() != self.worktrees_dir:
            raise GitError("The task worktree directory must stay inside repository metadata")
        existing = self.get(task_id)
        if existing and existing.active:
            return existing
        if existing:
            self.cleanup(task_id)
        if path.exists() or path.is_symlink():
            raise GitError(f"An unmanaged path already exists at {path}")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_sha):
            raise GitError("A full baseline commit SHA is required")
        branches = git(self.repo_root, "branch", "--list", branch)
        if branches:
            # Cleanup preserves commits on task branches. Reopen the same branch.
            git(self.repo_root, "worktree", "add", "--", str(path), branch, discard_hooks=True)
        else:
            git(self.repo_root, "worktree", "add", "-b", branch, "--",
                str(path), base_sha, discard_hooks=True)
        worktree = self.get(task_id)
        if worktree is None or not worktree.active:
            raise GitError("Git did not register the task worktree")
        return worktree

    @contextmanager
    def baseline_checkout(self, sha: str, *, disposable: bool = False):
        with TemporaryDirectory(prefix="swm-baseline-") as temp:
            path = Path(temp).resolve() / "checkout"
            git(self.repo_root, "worktree", "add", "--detach", "--", str(path), sha,
                discard_hooks=True)
            try:
                yield path
            finally:
                flags = ["--force"] if disposable else []
                git(self.repo_root, "worktree", "remove", *flags, "--", str(path))

    def cleanup(self, task_id: str) -> bool:
        worktree = self.get(task_id)
        if worktree is None:
            return False
        if worktree.active and not self.clean(worktree.path, independent_index=True):
            raise GitError("The worktree has local changes. Commit or remove them before cleanup.")
        # Git also refuses locked trees, ignored files and unmanaged submodule data.
        git(self.repo_root, "worktree", "remove", "--", str(worktree.path))
        return True

    def list(self) -> list[Worktree]:
        result = []
        for path, fields in self._registered().items():
            if path.parent != self.worktrees_dir or not path.name.startswith("task-"):
                continue
            task_id, _, _ = path.name[5:].rpartition("-")
            try:
                if self.path_for(task_id) != path:
                    continue
                result.append(self._get_registered(task_id, path, fields))
            except ValueError:
                # A moved or unmanaged worktree must never be claimed for cleanup.
                continue
        return sorted(result, key=lambda tree: tree.task_id)

    @staticmethod
    def head(path: Path) -> str:
        return git(path, "rev-parse", "--verify", "HEAD^{commit}")

    @staticmethod
    def branch(path: Path) -> str:
        return git(path, "rev-parse", "--abbrev-ref", "HEAD")

    def clean(self, path: Path, *, independent_index: bool = False) -> bool:
        args = ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
        if git_bytes(path, *args):
            return False
        if not independent_index:
            return True
        # A fresh index does not inherit assume-unchanged/skip-worktree flags
        # or cached stat data from the executor's index.
        with TemporaryDirectory(prefix="swm-index-") as temp:
            index = Path(temp) / "index"
            git(path, "read-tree", self.head(path), index=index)
            return not git_bytes(path, *args, index=index)

    def commit_candidate(self, worktree: Worktree, attempt: int) -> None:
        if self.clean(worktree.path):
            return
        git(worktree.path, "add", "--all")
        git(worktree.path, "commit", "-m",
            f"SmartWorkmate {worktree.task_id} attempt {attempt}", discard_hooks=True)

    def diff_summary(self, path: Path, base_sha: str) -> str:
        committed = git(path, "diff", "--stat", "--no-ext-diff", base_sha, "HEAD", "--")
        staged_and_unstaged = git(path, "status", "--short", "--untracked-files=all")
        return "\n".join(filter(None, (committed, staged_and_unstaged)))[:8000]

    def assert_base(self, worktree: Worktree, base_sha: str) -> None:
        git(worktree.path, "merge-base", "--is-ancestor", base_sha, "HEAD")

    def _registered(self) -> dict[Path, dict[str, str]]:
        fields = git_bytes(self.repo_root, "worktree", "list", "--porcelain", "-z")
        result = {}
        for block in fields.split(b"\0\0"):
            data = {}
            for line in block.split(b"\0"):
                if line:
                    field, _, value = line.partition(b" ")
                    data[field.decode("ascii")] = os.fsdecode(value)
            if "worktree" in data:
                result[Path(data["worktree"])] = data
        return result

    def _get_registered(
        self, task_id: str, path: Path, fields: dict[str, str] | None,
    ) -> Worktree | None:
        if fields is None:
            return None
        branch = self.branch_for(task_id)
        if fields.get("branch") != f"refs/heads/{branch}" or path.resolve() != path:
            raise GitError("The registered worktree no longer matches the task")
        active = path.is_dir() and "prunable" not in fields
        if active:
            actual_root = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
            git_dir = Path(git(path, "rev-parse", "--absolute-git-dir")).resolve()
            if actual_root != path or git_dir.parent != self.common_dir / "worktrees":
                raise GitError("The registered worktree points to another repository")
        return Worktree(task_id, path, branch, fields["HEAD"], active)
