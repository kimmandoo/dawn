"""Job-scoped local SpoofDPI proxies on macOS and Linux."""
from __future__ import annotations

import atexit
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterator


class BypassError(RuntimeError):
    pass


_LOG_LIMIT = 8192
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_registry_lock = threading.Lock()
_children: set[_Child] = set()
_shutting_down = False
_port_lock = threading.Lock()
_ports: set[int] = set()


def bypass_supported() -> bool:
    """Whether this platform supports the managed local proxy."""
    return sys.platform in {"darwin", "linux"}


def find_bypass_engine() -> str | None:
    """Find an installed SpoofDPI without downloading or modifying anything."""
    if not bypass_supported():
        return None
    candidates: list[Path] = []
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        candidates.append(Path(bundled) / "spoofdpi")
    candidates.append(Path(__file__).resolve().parents[1] / "vendor" / "spoofdpi" / "spoofdpi")
    on_path = shutil.which("spoofdpi")
    if on_path:
        candidates.append(Path(on_path))
    candidates.extend(Path(base) / "spoofdpi" for base in ("/opt/homebrew/bin", "/usr/local/bin"))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate.resolve())
    return None


def _check_cancel(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise BypassError("DPI 우회 연결 준비가 취소되었습니다.")
    if _shutting_down:
        raise BypassError("Dawn이 종료 중이므로 DPI 우회를 시작할 수 없습니다.")


class _Child:
    """Drain output continuously, retaining only a bounded diagnostic tail."""

    def __init__(self, command: list[str], name: str):
        self.name = name
        self._log = bytearray()
        self._log_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            cwd=str(Path(command[0]).parent),
            start_new_session=True,
        )
        # Daemon status allows atexit to run; stop() still joins this owned thread.
        try:
            self._reader = threading.Thread(
                target=self._drain, name=f"Dawn-{name}-{self.process.pid}", daemon=True,
            )
            self._reader.start()
        except BaseException:
            self._terminate()
            self.process.stdout.close()
            raise

    def _drain(self) -> None:
        try:
            while chunk := self.process.stdout.read(4096):
                with self._log_lock:
                    self._log.extend(chunk)
                    del self._log[:-_LOG_LIMIT]
        except OSError as exc:
            with self._log_lock:
                self._log.extend(f"\n로그 읽기 실패: {exc}".encode("utf-8"))
                del self._log[:-_LOG_LIMIT]

    def diagnostics(self) -> str:
        with self._log_lock:
            text = self._log.decode("utf-8", errors="replace")
        text = _ANSI.sub("", text)
        return "".join(char for char in text if char.isprintable() or char in "\n\t").strip()

    def error(self, message: str) -> BypassError:
        detail = self.diagnostics()
        return BypassError(f"{self.name}: {message}" + (f"\n{detail}" if detail else ""))

    def _terminate(self) -> None:
        if self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        # SpoofDPI can invoke short-lived route-discovery helpers. Do not leave
        # descendants holding the output pipe open after their parent exits.
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait()

    def stop(self) -> None:
        with self._stop_lock:
            if self._stopped:
                return
            self._terminate()
            self._reader.join()
            self.process.stdout.close()
            self._stopped = True
            with _registry_lock:
                _children.discard(self)


def _spawn(command: list[str], name: str, cancel: threading.Event) -> _Child:
    with _registry_lock:
        _check_cancel(cancel)
        try:
            child = _Child(command, name)
        except (OSError, RuntimeError) as exc:
            raise BypassError(
                f"{name} 실행 실패: {exc}\n"
                "운영체제/CPU에 맞는 배포 파일과 실행 권한을 확인하고 Dawn을 다시 설치해 주세요."
            ) from exc
        _children.add(child)
    try:
        _check_cancel(cancel)
    except BaseException:
        child.stop()
        raise
    return child


def _wait_ready(child: _Child, cancel: threading.Event, port: int) -> None:
    deadline = time.monotonic() + 15
    marker = f"server started on 127.0.0.1:{port};"
    while True:
        _check_cancel(cancel)
        if child.process.poll() is not None:
            child.stop()
            raise child.error("시작 중 종료되었습니다. 배포 파일과 네트워크/보안 설정을 확인해 주세요.")
        if time.monotonic() >= deadline:
            raise child.error("연결 준비 시간이 초과되었습니다. 인터넷 연결과 방화벽을 확인해 주세요.")
        log = child.diagnostics()
        version = re.search(r"\bversion=\"?(v?[^\s\";]+)", log)
        if version and version.group(1).removeprefix("v") != "1.5.5":
            raise child.error("SpoofDPI v1.5.5가 필요합니다. 동봉된 엔진을 다시 설치해 주세요.")
        if marker in log:
            if not version:
                raise child.error("엔진 버전을 확인할 수 없습니다. SpoofDPI v1.5.5를 다시 설치해 주세요.")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    pass
            except OSError:
                cancel.wait(0.05)
                continue
            _check_cancel(cancel)
            if child.process.poll() is None:
                return
        cancel.wait(0.05)


@contextmanager
def _reserved_port() -> Iterator[int]:
    # v1.5.5 reports the configured address, not the actual bound port, so :0
    # cannot be used directly. Keep in-flight Dawn jobs from choosing one port.
    try:
        with _port_lock, ExitStack() as sockets:
            while True:
                reservation = sockets.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
                if port not in _ports:
                    _ports.add(port)
                    break
    except OSError as exc:
        raise BypassError(f"SpoofDPI 로컬 포트를 준비하지 못했습니다: {exc}") from exc
    try:
        yield port
    finally:
        with _port_lock:
            _ports.discard(port)


def _check_spoofdpi_state() -> None:
    # Upstream resets hardcoded state files even with --clean and auto-config
    # disabled. Never touch another instance's state. This preflight cannot
    # protect against an external instance creating state during startup.
    names = ("spoofdpi.http.darwin.state", "spoofdpi.socks5.darwin.state",
             "spoofdpi.darwin.tun.state") if sys.platform == "darwin" else (
                 "spoofdpi.linux.tun.state",
             )
    for name in names:
        path = Path("/tmp") / name
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise BypassError(f"SpoofDPI 상태 파일을 확인할 수 없습니다: {path}\n{exc}") from exc
        raise BypassError(
            f"외부 SpoofDPI의 네트워크 상태 파일이 있습니다: {path}\n"
            "시스템 설정을 건드리지 않도록 시작을 중단했습니다. "
            "별도로 실행한 SpoofDPI를 정상 종료한 뒤 다시 시도해 주세요."
        )


@contextmanager
def bypass_connection(cancel: threading.Event) -> Iterator[str]:
    """Yield a ready job-local proxy; never silently downgrade to direct traffic."""
    _check_cancel(cancel)
    if not bypass_supported():
        raise BypassError("이 운영체제는 DPI 우회를 지원하지 않습니다. macOS 또는 Linux에서 사용해 주세요.")
    executable = find_bypass_engine()
    if executable is None:
        raise BypassError(
            "SpoofDPI를 찾을 수 없습니다. Dawn 배포 파일을 다시 설치해 주세요. "
            "개발 환경에서는 python scripts/fetch_bypass.py를 실행해 주세요."
        )
    _check_spoofdpi_state()
    with _reserved_port() as port:
        command = [
            executable, "--clean", "--no-tui", "--app-mode", "http",
            "--listen-addr", f"127.0.0.1:{port}",
            "--dns-mode", "https", "--dns-https-url", "https://1.1.1.1/dns-query",
            "--https-split-mode", "sni", "--log-level", "info",
            "--auto-configure-network=false",
        ]
        child = _spawn(command, "SpoofDPI", cancel)
        try:
            _wait_ready(child, cancel, port)
            yield f"http://127.0.0.1:{port}"
            _check_cancel(cancel)
            if child.process.poll() is not None:
                raise child.error("다운로드 중 엔진이 종료되었습니다. 네트워크/보안 설정을 확인해 주세요.")
        finally:
            child.stop()


def shutdown_bypass() -> None:
    """Permanently prevent new launches and stop only Dawn-owned processes."""
    global _shutting_down
    with _registry_lock:
        _shutting_down = True
        children = tuple(_children)
    for child in children:
        child.stop()


atexit.register(shutdown_bypass)
