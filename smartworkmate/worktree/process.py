from __future__ import annotations

import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile

MAX_SCAN_BYTES = 4 * 1024 * 1024
MAX_EXCERPT = 4096


def excerpt(text: str, limit: int = MAX_EXCERPT) -> str:
    if len(text) <= limit:
        return text
    half = (limit - 18) // 2
    return f"{text[:half]}\n… (truncated) …\n{text[-half:]}"


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    error: str | None = None
    output_limited: bool = False


def run_command(
    command: list[str], *, cwd: Path, timeout: float, input_text: str | None = None,
    multica: bool = False, extra_env: dict[str, str] | None = None,
) -> CommandResult:
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    if not multica:
        for name in ("MULTICA_TOKEN", "MULTICA_TASK_CONFIG_ROOT"):
            env.pop(name, None)
    env.update({"PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})})
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        try:
            process = subprocess.Popen(
                command, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                start_new_session=(os.name == "posix"),
            )
        except (OSError, ValueError) as exc:
            return CommandResult(None, "", "", f"Could not start {command[0]}: {exc}")
        error = None
        try:
            process.communicate(input_text.encode("utf-8") if input_text is not None else None,
                                timeout=timeout)
        except subprocess.TimeoutExpired:
            error = f"Command exceeded its {timeout:g}s timeout"
            if os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
                process.kill()
        finally:
            if os.name == "posix":
                # A child process must not keep writing after its command has returned.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()
        output, output_limited = _read_output(stdout)
        errors, errors_limited = _read_output(stderr)
        return CommandResult(
            process.returncode, output, errors, error, output_limited or errors_limited,
        )


def _read_output(stream) -> tuple[str, bool]:
    size = stream.tell()
    stream.seek(0)
    if size <= MAX_SCAN_BYTES:
        return _decode(stream.read()), False
    prefix = _decode(stream.read(MAX_EXCERPT // 2))
    stream.seek(-MAX_EXCERPT // 2, os.SEEK_END)
    suffix = _decode(stream.read())
    return f"{prefix}\n… (truncated) …\n{suffix}", True


def _decode(output: bytes) -> str:
    return output.decode("utf-8", errors="backslashreplace").replace("\r\n", "\n").replace("\r", "\n")
