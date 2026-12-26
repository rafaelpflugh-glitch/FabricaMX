"""Controle discreto do celular Android via scrcpy + adb (Windows).

Recursos:
- Localiza automaticamente `scrcpy.exe` e `adb.exe` via PATH ou pasta de instalação do WinGet.
- Abre/encerra o espelhamento em janela normal do Windows (`--no-audio`, sem `--always-on-top`),
  evitando processos órfãos ao fechar o `app.py`.
- Envia o `.mp4` selecionado para `/sdcard/Download/` via `adb push` e dispara o
  `MEDIA_SCANNER_SCAN_FILE` para o vídeo aparecer imediatamente na Galeria e no TikTok.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _find_winget_binary(exe_name: str) -> Path | None:
    """Procura `scrcpy.exe` / `adb.exe` nos diretórios padrão do WinGet no Windows."""
    local_app = os.environ.get("LOCALAPPDATA") or ""
    candidates_roots: list[Path] = []
    if local_app:
        candidates_roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Links")
        candidates_roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Packages")
    for root in candidates_roots:
        if not root.exists():
            continue
        direct = root / exe_name
        if direct.is_file():
            return direct
        try:
            for pkg_dir in sorted(root.glob("Genymobile.scrcpy*"), reverse=True):
                for hit in pkg_dir.rglob(exe_name):
                    if hit.is_file():
                        return hit
        except Exception:
            continue
    return None


def find_scrcpy_and_adb() -> tuple[Path | None, Path | None]:
    """Resolve automaticamente os executáveis `scrcpy` e `adb` (PATH ou instalação WinGet)."""
    sc_which = shutil.which("scrcpy")
    adb_which = shutil.which("adb")
    sc_path = Path(sc_which) if sc_which else _find_winget_binary("scrcpy.exe")
    adb_path = Path(adb_which) if adb_which else _find_winget_binary("adb.exe")

    # Se achou um deles na pasta do scrcpy, o outro costuma estar na mesma pasta!
    if sc_path and not adb_path:
        sibling = sc_path.parent / "adb.exe"
        if sibling.is_file():
            adb_path = sibling
    elif adb_path and not sc_path:
        sibling = adb_path.parent / "scrcpy.exe"
        if sibling.is_file():
            sc_path = sibling
    return sc_path, adb_path


def list_adb_devices(adb_path: Path | None = None) -> tuple[list[str], list[str], str]:
    """
    Lista dispositivos conectados ao `adb`.
    Retorna `(authorized_serials, unauthorized_serials, error_msg)`.
    """
    adb = adb_path or find_scrcpy_and_adb()[1]
    if adb is None or not adb.is_file():
        return [], [], "adb não encontrado. Instale o scrcpy via WinGet (Genymobile.scrcpy)."
    try:
        proc = subprocess.run(
            [str(adb), "devices"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return [], [], "Tempo esgotado ao consultar o adb. Reconecte o cabo USB e tente novamente."
    except Exception as exc:
        return [], [], f"Falha ao executar adb: {exc}"

    authorized: list[str] = []
    unauthorized: list[str] = []
    for raw_line in (proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line or line.lower().startswith("list of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            serial, state = parts[0], parts[1].lower()
            if state == "device":
                authorized.append(serial)
            elif state == "unauthorized":
                unauthorized.append(serial)

    if not authorized:
        if unauthorized:
            return (
                [],
                unauthorized,
                "Celular aguardando autorização: aceite 'Permitir depuração USB' na tela do aparelho.",
            )
        return (
            [],
            [],
            "Nenhum celular conectado. Plugue via USB ou ative Depuração por Wi-Fi na mesma rede.",
        )
    return authorized, unauthorized, ""


_IPV4_PORT_RE = re.compile(r"\b((?:\d{1,3}\.){3}\d{1,3}:\d{2,5})\b")


def _pick_preferred_serial(authorized: list[str], preferred: str = "") -> str:
    """Escolhe um único serial ativo de forma determinística (evitando ambiguidade Wi-Fi + mDNS)."""
    if preferred and preferred in authorized:
        return preferred
    # Prefere conexão direta USB ou IP:porta antes de entradas mDNS longas quando ambos coexistirem
    for s in authorized:
        if "_adb-tls-connect" not in s:
            return s
    return authorized[0]


def _ensure_connected_serial(adb_path: Path | None = None) -> tuple[str | None, str]:
    """
    Garante um dispositivo Android ativo e retorna `(serial, error_msg)`:
    1. Consulta `adb devices` atrás de um dispositivo com status `device`.
    2. Se não houver nenhum autorizado, consulta `adb mdns services` procurando `_adb-tls-connect`,
       executa `adb connect <ip:port>` e valida novamente em `adb devices`.
    3. Retorna o `serial` ativo para passar `-s <serial>` ao `scrcpy` e ao `adb`.
    """
    adb = adb_path or find_scrcpy_and_adb()[1]
    if adb is None or not adb.is_file():
        return None, "adb não encontrado. Instale o scrcpy via WinGet (Genymobile.scrcpy)."

    auth, unauth, err = list_adb_devices(adb)
    if auth:
        return _pick_preferred_serial(auth), ""
    if unauth:
        return None, err

    # Fallback automático via Wi-Fi / mDNS (`_adb-tls-connect`)
    try:
        mdns_proc = subprocess.run(
            [str(adb), "mdns", "services"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        return None, err

    endpoints: list[str] = []
    for raw_line in (mdns_proc.stdout or "").splitlines():
        line = raw_line.strip()
        if not line or "_adb-tls-connect" not in line:
            continue
        m_ep = _IPV4_PORT_RE.search(line)
        if m_ep:
            ep = m_ep.group(1)
            if ep not in endpoints:
                endpoints.append(ep)
        else:
            parts = line.split()
            if parts and ":" in parts[-1] and parts[-1] not in endpoints:
                endpoints.append(parts[-1])

    connected_ep = ""
    for ep in endpoints:
        try:
            subprocess.run(
                [str(adb), "connect", ep],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=_CREATE_NO_WINDOW,
            )
            connected_ep = ep
        except Exception:
            continue
        auth2, _unauth2, _err2 = list_adb_devices(adb)
        if auth2:
            return _pick_preferred_serial(auth2, preferred=connected_ep), ""

    auth_final, _unauth_final, err_final = list_adb_devices(adb)
    if auth_final:
        return _pick_preferred_serial(auth_final, preferred=connected_ep), ""
    return None, err_final or err


def _kill_process_cleanly(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
        return
    except Exception:
        pass
    try:
        if os.name == "nt" and proc.pid:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            proc.kill()
    except Exception:
        pass


class PhoneMirrorManager:
    """Gerencia o processo `scrcpy` em modo janela normal (mudo, sem always-on-top) sem deixar órfãos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[Any] | None = None

    def is_running(self) -> bool:
        with self._lock:
            if self._proc is None:
                return False
            if self._proc.poll() is not None:
                self._proc = None
                return False
            return True

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        _kill_process_cleanly(proc)

    def toggle(
        self,
        window_title: str = "Celular - Fabrica TK",
        max_size: int = 1024,
    ) -> tuple[bool, str, bool]:
        """
        Alterna o espelhamento:
        - Se já estiver aberto -> encerra de forma limpa e retorna `(True, msg, False)`.
        - Se fechado -> valida dispositivo no `adb` e abre `scrcpy --no-audio --max-size 1024 --window-title ...`.
        """
        if self.is_running():
            self.stop()
            return True, "Espelhamento do celular encerrado.", False

        sc_path, adb_path = find_scrcpy_and_adb()
        if sc_path is None or not sc_path.is_file():
            return False, "scrcpy não encontrado. Instale via: winget install Genymobile.scrcpy", False

        serial, err = _ensure_connected_serial(adb_path)
        if not serial:
            return False, err, False

        cmd = [
            str(sc_path),
            "-s",
            serial,
            "--no-audio",
            "--mouse=uhid",
            "--keyboard=uhid",
            "--max-size",
            str(int(max_size)),
            "--window-title",
            window_title,
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
            )
        except Exception as exc:
            return False, f"Não foi possível iniciar o scrcpy: {exc}", False

        # Aguarda brevemente para capturar falha imediata de conexão/USB
        time.sleep(0.35)
        if proc.poll() is not None:
            err_txt = ""
            try:
                if proc.stderr:
                    err_txt = " ".join((proc.stderr.read() or "").split())[:160]
            except Exception:
                pass
            return (
                False,
                f"scrcpy encerrou ao iniciar ({err_txt or 'verifique Depuração USB no aparelho'}).",
                False,
            )

        with self._lock:
            self._proc = proc
        return True, "Celular espelhado (mudo · feche no X ou clique novamente em Celular).", True


def push_video_to_phone(
    mp4_path: Path | str | None,
    adb_path: Path | None = None,
) -> tuple[bool, str]:
    """
    Envia o `.mp4` para `/sdcard/Download/` via `adb push` e dispara o media scanner do Android
    para o vídeo aparecer imediatamente na Galeria e no seletor do TikTok.
    """
    if not mp4_path:
        return False, "Nenhum vídeo .mp4 selecionado no Passo 3."
    src = Path(mp4_path)
    if not src.is_file():
        return False, f"Arquivo .mp4 não encontrado: {src.name}"

    adb = adb_path or find_scrcpy_and_adb()[1]
    if adb is None or not adb.is_file():
        return False, "adb não encontrado. Instale o scrcpy via WinGet (Genymobile.scrcpy)."

    serial, err = _ensure_connected_serial(adb)
    if not serial:
        return False, err

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", src.name).strip("_") or "fabrica_tk_short.mp4"
    remote_path = f"/sdcard/Download/{safe_name}"

    try:
        push_res = subprocess.run(
            [str(adb), "-s", serial, "push", str(src), remote_path],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "Tempo esgotado ao enviar o vídeo para o celular."
    except Exception as exc:
        return False, f"Falha ao executar adb push: {exc}"

    if push_res.returncode != 0:
        detail = " ".join(((push_res.stderr or "") + " " + (push_res.stdout or "")).split())[:140]
        return False, f"Erro no adb push: {detail or 'verifique a conexão e o espaço no aparelho.'}"

    # Atualiza galeria/TikTok imediatamente via MEDIA_SCANNER_SCAN_FILE (best-effort)
    try:
        subprocess.run(
            [
                str(adb),
                "-s",
                serial,
                "shell",
                "am",
                "broadcast",
                "-a",
                "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d",
                f"file://{remote_path}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        pass

    mb = src.stat().st_size / (1024 * 1024)
    return True, f"Enviado para /sdcard/Download/{safe_name} ({mb:.1f} MB) — pronto na Galeria/TikTok."
