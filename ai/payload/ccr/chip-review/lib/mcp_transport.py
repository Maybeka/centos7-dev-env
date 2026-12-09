"""Bounded stdio MCP transport; independent of model and MCP SDK packages."""
from __future__ import annotations

import json
import math
import os
import queue
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


class TransportError(RuntimeError):
    def __init__(self, message: str, *, transport: dict[str, Any] | None = None):
        super().__init__(message)
        # Structured diagnostics only: never include the inherited environment,
        # request arguments, or credentials in failure accounting.
        self.transport = transport or {}


class MCPConnection:
    """One isolated server session, with deadlines and bounded pipe readers."""
    def __init__(self, server: str | list[str], cwd: Path, version: str, startup_timeout: float = 30,
                 request_timeout: float = 120, total_timeout: float = 180, env: dict[str, str] | None = None):
        for value in (startup_timeout, request_timeout, total_timeout):
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise TransportError("MCP timeout 必须是有限正数")
        self.started = time.monotonic()
        self.deadline = self.started + total_timeout
        self.startup_timeout, self.request_timeout = startup_timeout, request_timeout
        self.total_timeout = total_timeout
        self.queue: queue.Queue[Any] = queue.Queue(maxsize=64)
        self.stop = threading.Event()
        self.stderr = bytearray()
        self.stderr_lock = threading.Lock()
        self.next_id = 0
        self.closed = False
        self.readers = []
        self.phase = "spawn"
        self.process = subprocess.Popen([server] if isinstance(server, str) else server, cwd=cwd, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env=env,
                                        start_new_session=(os.name == "posix"))
        self.spawn_seconds = time.monotonic() - self.started
        try:
            self.readers = [threading.Thread(target=self._stdout, daemon=True),
                            threading.Thread(target=self._stderr, daemon=True)]
            for thread in self.readers:
                thread.start()
            self.phase = "initialize"
            initialized = self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "chip-review", "version": version}}, startup_timeout)
            if initialized.get("protocolVersion") not in {"2024-11-05", "2025-03-26", "2025-06-18"} or not isinstance(initialized.get("capabilities"), dict) or not isinstance(initialized.get("serverInfo"), dict):
                raise TransportError("MCP 初始化响应不完整或协议版本不支持")
            self.phase = "initialized_notification"
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, self.deadline)
            self.phase = "ready"
        except BaseException as exc:
            self.close()
            if not isinstance(exc,Exception):
                # Constructor cancellation occurs before __enter__/__exit__.
                # Recycle our own independent group, then preserve cancellation
                # rather than treating it as retryable tool/technical failure.
                raise
            raise TransportError(f"{exc}\nMCP stderr（最多 64 KiB）: {self.stderr_text()}",
                                 transport=self.failure_diagnostics()) from exc

    def failure_diagnostics(self) -> dict[str, Any]:
        return {"status": "failed", "phase": self.phase,
                "server_pid": self.process.pid,
                "server_exit_code": self.process.poll(),
                "spawn_seconds": self.spawn_seconds,
                "elapsed_seconds": time.monotonic() - self.started,
                "cleanup_completed": self.closed and self.process.poll() is not None,
                "stderr_tail": self.stderr_text()}

    def _enqueue(self, item: Any) -> None:
        while not self.stop.is_set():
            try:
                self.queue.put(item, timeout=.05)
                return
            except queue.Full:
                continue

    def _stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            while not self.stop.is_set():
                line = self.process.stdout.readline(4 * 1024 * 1024 + 1)
                if not line:
                    self._enqueue(TransportError("MCP stdout 已关闭"))
                    return
                if len(line) > 4 * 1024 * 1024:
                    self._enqueue(TransportError("MCP 单条响应超过 4 MiB 限制"))
                    return
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeDecodeError) as exc:
                    self._enqueue(TransportError(f"MCP 返回无效 JSON: {exc}"))
                    return
                self._enqueue(message)
        except (OSError, ValueError) as exc:
            self._enqueue(TransportError(f"MCP stdout 读取失败: {exc}"))

    def _stderr(self) -> None:
        assert self.process.stderr is not None
        try:
            # close() terminates/reaps the owned process group before joining
            # readers. Drain to EOF even if shutdown was requested before this
            # reader first ran; otherwise already-written failure logs vanish.
            while True:
                chunk = os.read(self.process.stderr.fileno(), 4096)
                if not chunk:
                    return
                with self.stderr_lock:
                    self.stderr.extend(chunk)
                    if len(self.stderr) > 65536:
                        del self.stderr[:-65536]
        except (OSError, ValueError):
            return

    def stderr_text(self) -> str:
        with self.stderr_lock:
            return self.stderr.decode("utf-8", errors="replace")

    def _send(self, message: dict[str, Any], deadline: float) -> None:
        raw = (json.dumps(message, ensure_ascii=False) + "\n").encode()
        if len(raw) > 1024 * 1024:
            raise TransportError("MCP 请求超过 1 MiB 限制")
        done: queue.Queue[Any] = queue.Queue(maxsize=1)
        def write() -> None:
            try:
                assert self.process.stdin is not None
                self.process.stdin.write(raw)
                self.process.stdin.flush()
                done.put(None)
            except (OSError, ValueError) as exc:
                done.put(exc)
        threading.Thread(target=write, daemon=True).start()
        try:
            error = done.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty as exc:
            raise TransportError("MCP 写入请求超时") from exc
        if error is not None:
            raise TransportError(f"MCP stdin 写入失败: {error}")

    def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        deadline = min(self.deadline, time.monotonic() + timeout)
        self.next_id += 1
        request_id = self.next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}, deadline)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"MCP {method} 超时（单次或总耗时上限）")
            try:
                message = self.queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise TransportError(f"MCP {method} 超时（单次或总耗时上限）") from exc
            if isinstance(message, Exception):
                raise message
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise TransportError("MCP 响应不是合法 JSON-RPC 对象")
            if "id" not in message and "method" in message:
                continue  # Server notification, not a tool response.
            if message.get("id") != request_id:
                raise TransportError("MCP 响应 ID 不匹配")
            if "error" in message:
                raise TransportError(f"MCP {method} 返回错误: {message['error']}")
            result = message.get("result")
            if not isinstance(result, dict):
                raise TransportError("MCP 响应缺少对象类型 result")
            if result.get("isError"):
                raise TransportError(f"MCP tool 执行失败: {result.get('content', [])}")
            return result

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            self.phase = "tools/call"
            value = self._request("tools/call", {"name": tool, "arguments": arguments}, self.request_timeout)
            value["_ccr_transport"] = {"status": "success", "elapsed_seconds": round(time.monotonic() - self.started, 6),
                                       "startup_timeout": self.startup_timeout, "request_timeout": self.request_timeout,
                                       "total_timeout": self.total_timeout, "stderr_tail": self.stderr_text()}
            return value
        except TransportError as exc:
            self.close()
            raise TransportError(f"{exc}\nMCP stderr（最多 64 KiB）: {self.stderr_text()}",
                                 transport=self.failure_diagnostics()) from exc

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        # Kill the whole isolated POSIX group, including descendants that hold pipes.
        if os.name == "posix":
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            if self.process.poll() is None:
                self.process.terminate()
        try:
            self.process.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=.5)
        if os.name == "posix":
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for thread in self.readers:
            if thread.ident is not None:
                thread.join(timeout=.2)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()

    def __enter__(self) -> MCPConnection:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
