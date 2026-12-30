"""Runs inside the sandbox process. See sandbox.py. Imports nothing from the project."""

import builtins
import contextlib
import io
import json
import math
import os
import statistics
import sys

import numpy

SAFE_BUILTINS = (
    "abs all any bool dict divmod enumerate filter float frozenset int isinstance len list map max "
    "min pow print range repr reversed round set slice sorted str sum tuple zip ArithmeticError "
    "Exception IndexError KeyError TypeError ValueError ZeroDivisionError True False None"
).split()
MODULES = {"math": math, "statistics": statistics, "numpy": numpy}
FOLDER = os.path.realpath(os.getcwd())
BLOCKED = (
    "socket.", "subprocess.", "os.", "ctypes.", "winreg.", "shutil.", "_winapi.", "urllib.",
    "http.", "ftplib.", "smtplib.", "mmap.", "sqlite3.", "webbrowser.", "import", "pty.",
    "signal.", "marshal.", "pickle.", "tempfile.", "glob.", "pathlib.",
)  # fmt: skip


def audit(event: str, args: tuple) -> None:
    if event == "open":
        path = args[0]
        if isinstance(path, str | bytes | os.PathLike):
            full = os.path.realpath(os.fsdecode(path))
            if os.path.commonpath([FOLDER, full]) == FOLDER:
                return
        raise PermissionError("Files are not available in the sandbox")
    if event.startswith(BLOCKED):
        raise PermissionError(f"Not available in the sandbox: {event}")


def allowed_import(name: str, *args: object, **kwargs: object) -> object:
    if name not in MODULES:
        raise ImportError(f"Import not allowed: {name}")
    return MODULES[name]


def plain(value: object) -> object:
    if isinstance(value, numpy.ndarray):
        return value.tolist()
    if isinstance(value, numpy.generic):
        return value.item()
    raise TypeError(f"`result` holds a {type(value).__name__}, which is not plain data")


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    safe = {n: getattr(builtins, n) for n in SAFE_BUILTINS if hasattr(builtins, n)}
    scope = {
        "__builtins__": {**safe, "__import__": allowed_import},
        **MODULES,
        "np": numpy,
        **request["variables"],
    }
    printed = io.StringIO()
    reply: dict[str, object] = {"error": "", "result": None, "stdout": ""}
    program = compile(request["code"], "<analysis>", "exec")
    json.dumps(numpy.float64(1.0), default=plain)  # load what the reply needs before the lock
    real = sys.stdout
    sys.addaudithook(audit)  # cannot be removed for the life of the process
    try:
        with contextlib.redirect_stdout(printed):
            exec(program, scope)
        if "result" not in scope:
            raise ValueError("The code must assign `result`")
        reply["result"] = json.loads(json.dumps(scope["result"], default=plain, allow_nan=False))
    except BaseException as exc:
        reply["error"] = f"{type(exc).__name__}: {exc}"
    reply["stdout"] = printed.getvalue()[:10_000]
    real.write(json.dumps(reply))
    real.flush()


main()
