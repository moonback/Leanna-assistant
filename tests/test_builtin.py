import asyncio

import pytest

import memory
from tools import builtin


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(builtin, "WORKSPACE", (tmp_path / "ws").resolve())
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "test.db")


def call(name, **args):
    return asyncio.run(builtin.dispatch(name, args))


def test_write_then_read():
    assert "result" in call("write_file", path="a/b.txt", content="bonjour")
    assert call("read_file", path="a/b.txt") == {"result": "bonjour"}
    assert "b.txt" in call("list_files")["result"]


@pytest.mark.parametrize("path", [r"..\..\evil.txt", "../evil.txt", r"C:\Windows\evil.txt", "D:evil.txt", "/evil.txt"])
def test_path_escape_is_refused(path):
    out = call("write_file", path=path, content="x")
    assert out["error"].startswith("PermissionError")


def test_errors_are_returned_not_raised():
    assert call("read_file", path="absent.txt")["error"].startswith("FileNotFoundError")
    assert call("inconnu") == {"error": "outil inconnu : inconnu"}
    assert "error" in call("write_file")  # arguments manquants


def test_long_output_is_truncated():
    call("write_file", path="big.txt", content="x" * 10_000)
    out = call("read_file", path="big.txt")["result"]
    assert len(out) < 4100 and out.endswith("[tronqué]")


def test_remember_and_recall():
    call("remember", text="Mayss aime le café noir")
    call("remember", text="Le projet s'appelle Leanna")
    assert call("recall", query="café") == {"result": "['Mayss aime le café noir']"}
    assert "Leanna" in call("recall")["result"]


def test_run_python_hides_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret-test")
    out = asyncio.run(builtin.run_python("import os; print(os.environ.get('GEMINI_API_KEY'))"))
    assert out.startswith("code retour 0") and "secret-test" not in out


def test_run_python_not_declared_by_default():
    assert "run_python" not in {d.name for d in builtin.declarations()}
