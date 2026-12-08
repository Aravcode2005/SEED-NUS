"""Shared black-box harness for the live IF/GO scripts (rehearsal.py, fuzz_errors.py).

Written against the team contract, not against the current code: it starts
`python -m ifgo.web` as a subprocess on a free port with a throwaway database,
and talks to it only over HTTP (MCP Streamable HTTP at /mcp, REST at /api).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

REPO = Path(__file__).resolve().parent.parent
PUBLIC_HOST = "ifgo.example.com"

TTY = sys.stdout.isatty()
B, DIM, G, Y, R, C, X = (("\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[31m", "\033[36m", "\033[0m")
                         if TTY else ("",) * 7)

CRASH_MARKERS = ("Traceback (most recent call last)", "Internal Server Error", 'File "/')


class HarnessError(Exception):
    """The harness itself could not run (server did not start, tool missing, ...)."""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- the server
class LiveServer:
    """`python -m ifgo.web --port N --quiet` with its own temp database."""

    def __init__(self, allowed_hosts: str | None = PUBLIC_HOST, scenario: str = "empty",
                 repo: Path | None = None):
        self.repo = Path(repo or os.environ.get("IFGO_REPO") or REPO)
        self.allowed_hosts = allowed_hosts
        self.scenario = scenario
        self.port = free_port()
        self.tmp = tempfile.TemporaryDirectory(prefix="ifgo-live-")
        self.db = Path(self.tmp.name) / "ifgo.db"
        self.log_path = Path(self.tmp.name) / "server.log"
        self.proc: subprocess.Popen | None = None
        self.notes: list[str] = []

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _spawn(self, quiet: bool) -> None:
        env = {k: v for k, v in os.environ.items() if k not in ("IFGO_ALLOWED_HOSTS", "PORT")}
        env.update(IFGO_DB=str(self.db), IFGO_SCENARIO=self.scenario, PYTHONUNBUFFERED="1")
        if self.allowed_hosts is not None:
            env["IFGO_ALLOWED_HOSTS"] = self.allowed_hosts
        cmd = [sys.executable, "-m", "ifgo.web", "--port", str(self.port)] + (["--quiet"] if quiet else [])
        self._log = open(self.log_path, "w")
        self.proc = subprocess.Popen(cmd, cwd=self.repo, env=env, stdout=self._log, stderr=subprocess.STDOUT)

    def start(self, timeout: float = 25.0) -> "LiveServer":
        self._spawn(quiet=True)
        if not self._wait(timeout):
            log = self.log()
            if "unrecognized arguments: --quiet" in log:
                self.notes.append("ifgo.web does not accept --quiet (contract says it should); retried without it")
                self._spawn(quiet=False)
                if self._wait(timeout):
                    return self
                log = self.log()
            code = self.proc.poll() if self.proc else None
            self.stop()
            raise HarnessError(f"server did not start on port {self.port} (exit code {code}). Log tail:\n"
                               + "\n".join(log.splitlines()[-25:]))
        return self

    def _wait(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                return False
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                return True
            time.sleep(0.1)
        return False

    def log(self) -> str:
        try:
            return self.log_path.read_text(errors="replace")
        except OSError:
            return ""

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        with contextlib.suppress(Exception):
            self._log.close()

    def cleanup(self) -> None:
        self.stop()
        with contextlib.suppress(Exception):
            self.tmp.cleanup()

    def __enter__(self) -> "LiveServer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.cleanup()


# ------------------------------------------------------------------ the client
@contextlib.asynccontextmanager
async def mcp_client(server: LiveServer, host: str = PUBLIC_HOST):
    """Official MCP client over Streamable HTTP, sending `Host: <host>` on every request."""
    http = httpx2.AsyncClient(headers={"Host": host}, timeout=httpx2.Timeout(30.0, read=60.0))
    async with http:
        transport = streamable_http_client(f"{server.base}/mcp", http_client=http)
        async with Client(transport, read_timeout_seconds=30) as client:
            yield client


@dataclass
class Outcome:
    tool: str
    args: dict
    elapsed: float
    is_error: bool = False          # MCP isError
    data: Any = None                # parsed structured/JSON content
    text: str = ""                  # raw text content joined
    exc: str | None = None          # transport/protocol exception or timeout
    timed_out: bool = False

    @property
    def error_message(self) -> str | None:
        """The plain error the AI would see, or None if the call succeeded."""
        if self.exc:
            return self.exc
        if self.is_error:
            return self.text or "(isError with no text)"
        if isinstance(self.data, dict) and "error" in self.data:
            return str(self.data["error"])
        return None

    @property
    def blob(self) -> str:
        try:
            return json.dumps(self.data, default=str) if self.data is not None else self.text
        except Exception:
            return str(self.data)


def _parse(res) -> tuple[bool, Any, str]:
    is_error = bool(getattr(res, "is_error", False))
    text = "\n".join(getattr(c, "text", "") for c in (res.content or []))
    data = getattr(res, "structured_content", None)
    if data is None and text:
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return is_error, data, text


async def call(client: Client, tool: str, args: dict, timeout: float = 5.0) -> Outcome:
    t0 = time.perf_counter()
    try:
        res = await asyncio.wait_for(client.call_tool(tool, args), timeout)
    except asyncio.TimeoutError:
        return Outcome(tool, args, time.perf_counter() - t0, exc=f"no answer within {timeout:.1f}s", timed_out=True)
    except Exception as e:  # protocol error (e.g. unknown tool / invalid params raised as MCPError)
        return Outcome(tool, args, time.perf_counter() - t0, exc=f"{type(e).__name__}: {e}")
    is_error, data, text = _parse(res)
    return Outcome(tool, args, time.perf_counter() - t0, is_error, data, text)


def crash_marker(text: str) -> str | None:
    for m in CRASH_MARKERS:
        if m in text:
            return m
    return None


def short(obj: Any, n: int = 160) -> str:
    s = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= n else s[: n - 3] + "..."


def find(d: Any, *keys: str) -> Any:
    """First value for any of `keys`, searching dicts breadth-first."""
    queue = [d]
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, dict):
            for k in keys:
                if k in cur and cur[k] not in (None, ""):
                    return cur[k]
            queue.extend(v for v in cur.values() if isinstance(v, (dict, list)))
        elif isinstance(cur, list):
            queue.extend(v for v in cur if isinstance(v, (dict, list)))
    return None


def flatten_exc(e: BaseException) -> str:
    """Readable one-liner for (possibly nested) ExceptionGroups from anyio task groups."""
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(flatten_exc(x) for x in e.exceptions)
    return f"{type(e).__name__}: {e}"


def client_host(server: LiveServer) -> str:
    """Host header for MCP calls: the public host, or IFGO_TEST_HOST=local for 127.0.0.1:<port>."""
    h = os.environ.get("IFGO_TEST_HOST", PUBLIC_HOST)
    return f"127.0.0.1:{server.port}" if h == "local" else h


def diagnose(server: LiveServer, host: str) -> str:
    """Raw HTTP probe of /mcp, to explain an MCP connection failure in one line."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "ifgo-diagnose", "version": "0"}}}
    try:
        r = httpx2.post(f"{server.base}/mcp", json=body, timeout=5,
                        headers={"Host": host, "Accept": "application/json, text/event-stream"})
    except Exception as e:
        return f"raw POST /mcp failed: {flatten_exc(e)}"
    hint = ""
    if r.status_code in (403, 421):
        hint = f" -> the server refuses Host {host!r}; is IFGO_ALLOWED_HOSTS honoured?"
    return f"raw POST /mcp with Host {host!r}: HTTP {r.status_code} {short(r.text, 120)}{hint}"


def leaf(e: BaseException, *kinds: type) -> BaseException | None:
    """First exception of one of `kinds` inside (possibly nested) ExceptionGroups."""
    if isinstance(e, kinds):
        return e
    if isinstance(e, BaseExceptionGroup):
        for x in e.exceptions:
            if (found := leaf(x, *kinds)) is not None:
                return found
    if e.__cause__ is not None and e.__cause__ is not e:
        return leaf(e.__cause__, *kinds)
    return None
