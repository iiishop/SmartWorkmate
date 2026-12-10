"""Git-managed, task-specific checkouts."""

from .manager import GitError, GitWorktreeManager, Worktree, git, git_bytes, task_key

__all__ = ["GitError", "GitWorktreeManager", "Worktree", "git", "git_bytes", "task_key"]
