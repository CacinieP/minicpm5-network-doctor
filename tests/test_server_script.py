"""Offline checks for the macOS/Linux llama-server wrapper.

The script is a shell entry point, so these tests cover the parts that do not need a model: its
argument handling, and the guards that stop it from starting a second model or signaling a PID it
does not own. Starting a real server stays out of the suite.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "minicpm-server.command"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not Path("/bin/bash").exists(),
    reason="the wrapper targets macOS/Linux shells",
)


def run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "MINICPM_PORT": "9",
    }
    merged.update(env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env=merged,
        check=False,
    )


def test_script_is_executable() -> None:
    assert SCRIPT.is_file()
    mode = SCRIPT.stat().st_mode
    assert mode & stat.S_IXUSR, "the .command file must be executable to be double-clickable"


def test_script_parses() -> None:
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr


def test_help_lists_every_command() -> None:
    result = run("--help")
    assert result.returncode == 0
    for command in ("start", "stop", "restart", "status", "log"):
        assert command in result.stdout
    assert "127.0.0.1:9/v1" in result.stdout


def test_unknown_command_is_a_usage_error() -> None:
    result = run("diagnose")
    assert result.returncode == 2
    assert "unknown command" in result.stderr
    assert "start" in result.stderr


def test_status_reports_down_and_fails_when_nothing_runs(tmp_path: Path) -> None:
    result = run("status", env={"MINICPM_PID_FILE": str(tmp_path / "none.pid")})
    assert result.returncode == 1
    assert "health:  down" in result.stdout
    assert "none recorded" in result.stdout


def test_start_refuses_a_missing_binary_without_spawning(tmp_path: Path) -> None:
    result = run(
        "start",
        env={
            "MINICPM_LLAMA_SERVER": str(tmp_path / "no-such-llama-server"),
            "MINICPM_MODEL_FILE": __file__,
            "MINICPM_PID_FILE": str(tmp_path / "server.pid"),
            "MINICPM_LOG": str(tmp_path / "server.log"),
        },
    )
    assert result.returncode == 1
    assert "llama-server not found" in result.stderr
    assert not (tmp_path / "server.pid").exists()


def test_start_refuses_a_missing_model_without_spawning(tmp_path: Path) -> None:
    result = run(
        "start",
        env={
            "MINICPM_LLAMA_SERVER": "/bin/echo",
            "MINICPM_MODEL_FILE": str(tmp_path / "absent.gguf"),
            "MINICPM_PID_FILE": str(tmp_path / "server.pid"),
            "MINICPM_LOG": str(tmp_path / "server.log"),
        },
    )
    assert result.returncode == 1
    assert "model file not found" in result.stderr
    assert not (tmp_path / "server.pid").exists()


def test_stop_never_signals_a_pid_it_does_not_own(tmp_path: Path) -> None:
    """A stale pid file may point at a recycled PID; stop must only look, never kill."""

    victim = subprocess.Popen(["sleep", "30"])
    try:
        pid_file = tmp_path / "server.pid"
        pid_file.write_text(f"{victim.pid}\n", encoding="utf-8")
        result = run("stop", env={"MINICPM_PID_FILE": str(pid_file)})
        assert victim.poll() is None, "stop killed a process that is not llama-server"
    finally:
        victim.kill()
        victim.wait()
    assert result.returncode == 0
    assert "not running" in result.stdout


HEALTHY_LISTENER = """
import http.server, socketserver, sys

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server naming
        self.send_response(200)
        self.send_header("content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass

socketserver.TCPServer.allow_reuse_address = True
with socketserver.TCPServer(("127.0.0.1", int(sys.argv[1])), Handler) as httpd:
    httpd.serve_forever()
"""


def start_listener(port: int) -> subprocess.Popen[str] | None:
    """A process that answers /health with 200, standing in for a hand-started server."""
    process = subprocess.Popen(
        [sys.executable, "-c", HEALTHY_LISTENER, str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(50):
        probe = subprocess.run(
            [
                "bash",
                "-c",
                f"curl -s -o /dev/null -m 1 -w '%{{http_code}}' http://127.0.0.1:{port}/health",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if probe.stdout.strip() == "200":
            return process
        if process.poll() is not None:
            return None
        time.sleep(0.1)
    process.kill()
    process.wait()
    return None


def test_unmanaged_listener_is_reported_and_never_killed(tmp_path: Path) -> None:
    """A server started by hand must be adopted, not killed, and must not be started twice."""

    listener = start_listener(8791)
    if listener is None:
        pytest.skip("port 8791 is unavailable on this machine")
    try:
        env = {
            "MINICPM_PORT": "8791",
            "MINICPM_PID_FILE": str(tmp_path / "absent.pid"),
            "MINICPM_LOG": str(tmp_path / "server.log"),
            "MINICPM_LLAMA_SERVER": "/bin/echo",
            "MINICPM_MODEL_FILE": __file__,
        }
        stop = run("stop", env=env)
        assert listener.poll() is None, "stop killed a server it did not start"
        assert stop.returncode == 1
        assert "not killing it" in stop.stderr

        start = run("start", env=env)
        assert start.returncode == 1
        assert "second model" in start.stderr
        assert not (tmp_path / "absent.pid").exists()
    finally:
        listener.kill()
        listener.wait()
