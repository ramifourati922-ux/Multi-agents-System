import pytest

from tools.sandbox import SandboxError, _run_checked, check_code, run_python


def test_computes_with_notes_and_assumptions():
    code = "import numpy as np\nresult = float(np.sum([notes['Q1N1'] * assumptions['share']]))"
    variables = {"notes": {"Q1N1": 200.0}, "assumptions": {"share": 0.25}}
    assert run_python(code, variables).result == 50


@pytest.mark.parametrize(
    "code",
    [
        "import os\nresult = 1",
        "import socket\nresult = 1",
        "from numpy import load\nresult = 1",
        "result = open('x').read()",
        "result = eval('1')",
        "result = ().__class__",
        "result = getattr(1, 'real')",
        "result = __import__('os')",
        "import numpy as np\nresult = np.load('x')",
        "result = '{0.__class__}'.format(1)",
        "class A: pass\nresult = 1",
        "result = (",
    ],
)
def test_refused_before_running(code):
    with pytest.raises(SandboxError):
        check_code(code)


def test_undeclared_number_is_refused():
    with pytest.raises(SandboxError, match="assumptions"):
        check_code("result = notes['Q1N1'] * 0.37")
    check_code("result = notes['Q1N1'] * 100 / 12")


@pytest.mark.parametrize(
    "attack",
    [
        "math.__loader__; result = statistics.sys.modules['os'].listdir('.')",
        "result = numpy.fromfile('C:/Windows/win.ini', dtype='u1').tolist()",
        "result = statistics.sys.modules['io'].open('/etc/passwd').read()",
        "numpy.savetxt('../escaped.txt', [1.0]); result = 1",
        "sys = statistics.sys; import_ = sys.modules['importlib']; "
        "s = import_.import_module('socket'); s.create_connection(('1.1.1.1', 53), 2); result = 1",
        "statistics.sys.modules['os'].system('echo hi'); result = 1",
        "sp = statistics.sys.modules['importlib'].import_module('subprocess'); "
        "sp.run(['whoami']); result = 1",
    ],
)
def test_process_blocks_what_the_syntax_check_would_miss(attack):
    """Skips the first layer on purpose, to prove that the second one works alone."""
    with pytest.raises(SandboxError, match=r"sandbox|Error"):
        _run_checked(attack, {}, 10, 512)


def test_no_secrets_in_the_environment(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-value")
    code = "result = dict(statistics.sys.modules['os'].environ)"
    assert "GEMINI_API_KEY" not in _run_checked(code, {}, 10, 512).result


def test_time_limit():
    with pytest.raises(SandboxError, match="Stopped after"):
        run_python("while True:\n    pass", timeout_s=1.5)


def test_memory_limit():
    code = "x = []\nwhile True:\n    x.append(bytes_ * 100)\nresult = 1"
    with pytest.raises(SandboxError, match="memory"):
        run_python(code, {"bytes_": "x" * 100_000}, memory_mb=200)


@pytest.mark.parametrize("code", ["x = 1", "result = 1 / 0", "result = float('nan')"])
def test_errors_are_reported(code):
    with pytest.raises(SandboxError):
        run_python(code)
