from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any, Sequence


class JobCancelledError(Exception):
    """Exceção controlada disparada quando o usuário clica em Parar."""


def _no_window_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    """Encerra imediatamente o processo e toda a sua árvore de filhos no Windows (com fallback POSIX)."""
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return

    pid = getattr(proc, "pid", None)
    if os.name == "nt" and pid:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(int(pid))],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
                creationflags=_no_window_flags(),
            )
        except Exception:
            pass

    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
    except Exception:
        pass

    try:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
    except Exception:
        pass


class CancellationToken:
    """Token thread-safe de cancelamento cooperativo + rastreio de subprocessos ativos."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._procs: set[subprocess.Popen[Any]] = set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def check(self, message: str = "Geração interrompida pelo usuário.") -> None:
        if self._event.is_set():
            raise JobCancelledError(message)

    def wait(self, timeout: float) -> bool:
        return self._event.wait(timeout)

    def register_process(self, proc: subprocess.Popen[Any]) -> None:
        should_kill = False
        with self._lock:
            if self._event.is_set():
                should_kill = True
            else:
                self._procs.add(proc)
        if should_kill:
            kill_process_tree(proc)
            raise JobCancelledError("Geração interrompida pelo usuário.")

    def unregister_process(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.discard(proc)

    def cancel(self) -> int:
        """Sinaliza cancelamento e encerra imediatamente todos os subprocessos registrados."""
        self._event.set()
        with self._lock:
            procs = list(self._procs)
            self._procs.clear()
        for p in procs:
            kill_process_tree(p)
        return len(procs)


def check_cancelled(cancel_token: CancellationToken | None) -> None:
    if cancel_token is not None:
        cancel_token.check()


def run_cancellable_subprocess(
    cmd: Sequence[str],
    *,
    cancel_token: CancellationToken | None = None,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
    capture_output: bool = False,
    stdout: Any = None,
    stderr: Any = None,
    text: bool = True,
    encoding: str = "utf-8",
    errors: str = "replace",
    check: bool = False,
) -> subprocess.CompletedProcess[Any]:
    """
    Substituto drop-in de `subprocess.run` com suporte imediato a `CancellationToken`.
    Quando `cancel_token.cancel()` é chamado, encerra a árvore inteira via `taskkill /F /T /PID`
    e levanta `JobCancelledError`.
    """
    check_cancelled(cancel_token)

    use_stdout = subprocess.PIPE if capture_output else stdout
    use_stderr = subprocess.PIPE if capture_output else stderr

    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdout": use_stdout,
        "stderr": use_stderr,
        "creationflags": _no_window_flags(),
    }
    if text and (use_stdout == subprocess.PIPE or use_stderr == subprocess.PIPE):
        popen_kwargs["text"] = True
        popen_kwargs["encoding"] = encoding
        popen_kwargs["errors"] = errors

    proc = subprocess.Popen(list(cmd), **popen_kwargs)
    if cancel_token is not None:
        cancel_token.register_process(proc)

    out_chunks: list[Any] = []
    err_chunks: list[Any] = []
    readers: list[threading.Thread] = []

    def _drain(stream: Any, target: list[Any]) -> None:
        try:
            data = stream.read()
            if data:
                target.append(data)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    if use_stdout == subprocess.PIPE and proc.stdout is not None:
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_out.start()
        readers.append(t_out)
    if use_stderr == subprocess.PIPE and proc.stderr is not None:
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        t_err.start()
        readers.append(t_err)

    deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
    timed_out = False
    cancelled = False

    try:
        while proc.poll() is None:
            if cancel_token is not None and cancel_token.is_cancelled:
                cancelled = True
                kill_process_tree(proc)
                break
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                kill_process_tree(proc)
                break
            if cancel_token is not None:
                cancel_token.wait(0.12)
            else:
                time.sleep(0.12)

        for t in readers:
            t.join(timeout=1.5)
        rc = proc.poll()
        if rc is None:
            kill_process_tree(proc)
            rc = proc.poll() if proc.poll() is not None else -1
    finally:
        if cancel_token is not None:
            cancel_token.unregister_process(proc)

    empty = "" if text else b""
    out_val = ("".join(out_chunks) if text else b"".join(out_chunks)) if capture_output else None
    err_val = ("".join(err_chunks) if text else b"".join(err_chunks)) if capture_output else None

    if cancelled or (cancel_token is not None and cancel_token.is_cancelled):
        raise JobCancelledError("Geração interrompida pelo usuário.")
    if timed_out:
        raise subprocess.TimeoutExpired(
            cmd=list(cmd),
            timeout=float(timeout or 0.0),
            output=out_val if out_val is not None else empty,
            stderr=err_val if err_val is not None else empty,
        )
    if check and rc != 0:
        raise subprocess.CalledProcessError(
            returncode=int(rc),
            cmd=list(cmd),
            output=out_val,
            stderr=err_val,
        )
    return subprocess.CompletedProcess(list(cmd), int(rc), out_val, err_val)
