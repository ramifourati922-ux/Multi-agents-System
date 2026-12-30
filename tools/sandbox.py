"""Run the analyst's Python without network, files, processes or secrets.

Layers: (1) a syntax check with allow-listed imports and no way to reach Python internals,
(2) a separate process with an empty environment and temporary folder, (3) an audit hook in that
process that refuses files, sockets and processes, (4) a time and a memory limit.
"""

import ast
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import psutil
from pydantic import BaseModel

ALLOWED_IMPORTS = {"math", "statistics", "numpy"}
FORBIDDEN_NAMES = {
    "open", "exec", "eval", "compile", "input", "breakpoint", "getattr", "setattr", "delattr",
    "globals", "locals", "vars", "dir", "type", "object", "super", "memoryview", "help", "exit",
    "quit", "classmethod", "staticmethod", "property",
}  # fmt: skip
# numpy functions that read or write files, or reach native code.
FORBIDDEN_ATTRIBUTES = {
    "load", "save", "savez", "savez_compressed", "loadtxt", "savetxt", "genfromtxt", "fromfile",
    "tofile", "memmap", "ctypeslib", "ctypes", "f2py", "testing", "lib", "core", "dump", "dumps",
    "DataSource", "fromregex", "format", "format_map",
}  # fmt: skip
# Units and calendar constants. Any other number must be a note or a declared assumption.
FREE_CONSTANTS = {0, 1, 2, 4, 7, 12, 24, 30, 52, 60, 100, 365, 1000, 1e6, 1e9}
CHILD = Path(__file__).with_name("sandbox_child.py")
MAX_OUTPUT = 10_000


class SandboxError(RuntimeError):
    """The code was refused, failed, or exceeded a limit. The message goes back to the analyst."""


class SandboxResult(BaseModel):
    result: Any
    stdout: str = ""


def check_code(code: str, strict_constants: bool = True) -> None:
    """Refuse code before running it."""
    if len(code) > 4000:
        raise SandboxError("Code too long")
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise SandboxError(f"Syntax error: {exc}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in ALLOWED_IMPORTS:
                    raise SandboxError(f"Import not allowed: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.module not in ALLOWED_IMPORTS or node.level:
                raise SandboxError(f"Import not allowed: {node.module}")
            if any(a.name in FORBIDDEN_ATTRIBUTES or a.name == "*" for a in node.names):
                raise SandboxError("Import not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in FORBIDDEN_ATTRIBUTES:
                raise SandboxError(f"Attribute not allowed: {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in FORBIDDEN_NAMES:
                raise SandboxError(f"Name not allowed: {node.id}")
        elif isinstance(node, ast.ClassDef | ast.AsyncFunctionDef | ast.Global | ast.Nonlocal):
            raise SandboxError(f"Statement not allowed: {type(node).__name__}")
        elif strict_constants and isinstance(node, ast.Constant):
            value = node.value
            if (
                isinstance(value, int | float)
                and not isinstance(value, bool)
                and value not in FREE_CONSTANTS
            ):
                raise SandboxError(
                    f"The number {value} is written in the code. Use notes['ID'], or declare it "
                    "in `assumptions` with a reason and use assumptions['name']"
                )


def run_python(
    code: str,
    variables: dict[str, Any] | None = None,
    *,
    timeout_s: float = 10.0,
    memory_mb: int = 512,
    strict_constants: bool = True,
) -> SandboxResult:
    """Run `code` and return its `result` variable, which must be JSON-serialisable."""
    check_code(code, strict_constants)
    return _run_checked(code, variables or {}, timeout_s, memory_mb)


def _run_checked(
    code: str, variables: dict[str, Any], timeout_s: float, memory_mb: int
) -> SandboxResult:
    """The process part, separate so that tests can attack it without the syntax check."""
    # No API keys: the child inherits nothing but what Windows needs to start a process.
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    env |= {"PYTHONIOENCODING": "utf-8", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    payload = json.dumps({"code": code, "variables": variables})
    with tempfile.TemporaryDirectory(prefix="sandbox-", ignore_cleanup_errors=True) as folder:
        output = Path(folder) / "output.json"
        env |= {"TEMP": folder, "TMP": folder, "TMPDIR": folder}
        with output.open("wb") as sink:
            process = subprocess.Popen(
                [sys.executable, "-I", "-B", str(CHILD)],
                stdin=subprocess.PIPE,
                stdout=sink,
                stderr=subprocess.DEVNULL,
                cwd=folder,
                env=env,
            )
        try:
            assert process.stdin
            process.stdin.write(payload.encode())
            process.stdin.close()
            _watch(process, timeout_s, memory_mb)
        finally:
            _kill(process)
        raw = output.read_bytes()[: MAX_OUTPUT * 4].decode("utf-8", "replace")
    try:
        reply = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SandboxError("The code crashed or printed too much") from exc
    if reply.get("error"):
        raise SandboxError(reply["error"][:500])
    return SandboxResult(result=reply["result"], stdout=reply["stdout"][:MAX_OUTPUT])


def _watch(process: subprocess.Popen[bytes], timeout_s: float, memory_mb: int) -> None:
    deadline = time.monotonic() + timeout_s
    try:
        watched = psutil.Process(process.pid)
    except psutil.NoSuchProcess:
        return
    while process.poll() is None:
        if time.monotonic() > deadline:
            raise SandboxError(f"Stopped after {timeout_s:.0f} s")
        try:
            tree = [watched, *watched.children(recursive=True)]  # a venv starts a launcher first
            used = sum(p.memory_info().rss for p in tree)
        except psutil.Error:
            used = 0
        if used > memory_mb * 1024 * 1024:
            raise SandboxError(f"Stopped: more than {memory_mb} MB of memory")
        time.sleep(0.02)


def _kill(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        try:
            for child in psutil.Process(process.pid).children(recursive=True):
                child.kill()
        except psutil.Error:
            pass
        process.kill()
    process.wait()
