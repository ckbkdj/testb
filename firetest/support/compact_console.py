from __future__ import annotations

import io
import os
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path


_TRUTHY = {"1", "true", "yes", "y", "on"}
_DEBUG_LOG_LOCK = threading.RLock()
_THREAD_CAPTURE_STATE = threading.local()
_ALLOWED_CONSOLE_PATTERNS = (
    re.compile(r"^\[[^\]]+\]\s+✅login_session 已获取$"),
    re.compile(r"^\[[^\]]+\]\s+❌login_session 未获取:.+$"),
    re.compile(r"^\[[^\]]+\]\s+✅注册成功$"),
    re.compile(r"^\[[^\]]+\]\s+❌注册失败:.+$"),
    re.compile(r"^\[[^\]]+\]\s+✅Oauth token 获取成功$"),
    re.compile(r"^\[[^\]]+\]\s+❌Oauth token 获取失败:.+$"),
    re.compile(r"^\[[^\]]+\]\s+✅CPA 上传成功$"),
    re.compile(r"^\[[^\]]+\]\s+❌CPA 上传失败:.+$"),
    re.compile(r"^\[email\] 当前 Email 池内数量：\d+$"),
    re.compile(r"^\[account\] 已成功：\d+\s+已失败：\d+$"),
    re.compile(r"^\[调度\] 当前 Email 池内数量 >0, 启动消费者。$"),
    re.compile(r"^\[调度\] 当前生产者已退出(?:（原因: .+）)?$"),
    re.compile(r"^\[调度\] Email 池已空，消费者已退出(?:（原因: .+）)?$"),
    re.compile(r"^\[调度\] Firefox Relay .+$"),
    re.compile(r"^\[调度\] Duck .+$"),
    re.compile(r"^\[调度\] 已达到目标成功数：\d+，停止继续生产。$"),
    re.compile(r"^\[调度\] 已达到最大尝试次数：\d+$"),
)


def compact_logs_enabled() -> bool:
    raw = str(os.getenv("COMPACT_LOGS", "") or "").strip().lower()
    if raw:
        return raw in _TRUTHY
    return bool(str(os.getenv("GITHUB_ACTIONS", "")).strip() or str(os.getenv("CI", "")).strip())


def append_debug_log(text: str) -> None:
    path = str(os.getenv("DEBUG_LOG_FILE", "") or "").strip()
    payload = str(text or "")
    if not path or not payload:
        return
    debug_path = Path(path)
    debug_path.parent.mkdir(parents=True, exist_ok=True)
    with _DEBUG_LOG_LOCK:
        with debug_path.open("a", encoding="utf-8") as handle:
            handle.write(payload)
            if not payload.endswith("\n"):
                handle.write("\n")


def _is_allowed_console_line(text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return False
    return any(pattern.match(normalized) for pattern in _ALLOWED_CONSOLE_PATTERNS)


def _thread_capture_stack() -> list[io.StringIO]:
    stack = getattr(_THREAD_CAPTURE_STATE, "stack", None)
    if stack is None:
        stack = []
        _THREAD_CAPTURE_STATE.stack = stack
    return stack


def current_thread_capture_buffer() -> io.StringIO | None:
    stack = getattr(_THREAD_CAPTURE_STATE, "stack", None)
    if not stack:
        return None
    return stack[-1]


@contextmanager
def capture_current_thread_output(buffer: io.StringIO | None = None):
    capture_buffer = buffer or io.StringIO()
    stack = _thread_capture_stack()
    stack.append(capture_buffer)
    try:
        yield capture_buffer
    finally:
        if stack and stack[-1] is capture_buffer:
            stack.pop()
        else:
            try:
                stack.remove(capture_buffer)
            except ValueError:
                pass


def compact_console_contract_active() -> bool:
    return isinstance(sys.stdout, _ContractConsoleStream) or isinstance(sys.stderr, _ContractConsoleStream)


class _ContractConsoleStream(io.TextIOBase):
    def __init__(self, target):
        self._target = target
        self._buffers: dict[int, str] = {}
        self._lock = threading.RLock()

    def writable(self):
        return True

    def isatty(self):
        probe = getattr(self._target, "isatty", None)
        if callable(probe):
            return probe()
        return False

    def fileno(self):
        probe = getattr(self._target, "fileno", None)
        if callable(probe):
            return probe()
        raise OSError("fileno")

    def write(self, data):
        text = str(data or "")
        if not text:
            return 0
        capture_buffer = current_thread_capture_buffer()
        if capture_buffer is not None:
            capture_buffer.write(text)
            return len(text)
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        thread_id = threading.get_ident()
        with self._lock:
            buffer = self._buffers.get(thread_id, "") + normalized
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                self._emit(line, newline=True)
            if buffer:
                self._buffers[thread_id] = buffer
            else:
                self._buffers.pop(thread_id, None)
        return len(text)

    def flush(self):
        with self._lock:
            self._flush_thread_buffer(threading.get_ident())
            probe = getattr(self._target, "flush", None)
            if callable(probe):
                probe()

    def flush_all(self):
        with self._lock:
            for thread_id in list(self._buffers):
                self._flush_thread_buffer(thread_id)
            probe = getattr(self._target, "flush", None)
            if callable(probe):
                probe()

    def _flush_thread_buffer(self, thread_id: int) -> None:
        pending = self._buffers.pop(thread_id, "")
        if pending:
            self._emit(pending, newline=False)

    def _emit(self, line: str, *, newline: bool) -> None:
        normalized = str(line or "").strip()
        if not normalized:
            return
        if _is_allowed_console_line(normalized):
            self._target.write(normalized)
            if newline:
                self._target.write("\n")
            return
        append_debug_log(normalized)


@contextmanager
def compact_console_contract():
    if not compact_logs_enabled():
        yield
        return

    original_stdout = sys.stdout
    original_stderr = sys.stderr
    filtered_stdout = _ContractConsoleStream(original_stdout)
    filtered_stderr = _ContractConsoleStream(original_stderr)
    sys.stdout = filtered_stdout
    sys.stderr = filtered_stderr
    try:
        yield
    finally:
        try:
            filtered_stdout.flush_all()
            filtered_stderr.flush_all()
        finally:
            sys.stdout = original_stdout
            sys.stderr = original_stderr
