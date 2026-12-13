"""Ponte Python -> Remotion Studio (60fps) da Fábrica TK.

Permite renderizar qualquer uma das 3 composições profissionais do Remotion:
- `ViralShortPro` (GTA VI por capítulo, análises musicais com callouts, cortes com legendas spring)
- `TcgPackOpening` (Abertura de Booster Magic/Pokémon com flip 3D, brilho holo e saldo ao vivo)
- `ViralQuizFast` (Quizzes relâmpago de 10-18s estilo @Pokepampz)
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import BASE_DIR
from src.voice_studio import generate_sfx_pack

REMOTION_DIR = BASE_DIR / "remotion_studio"
REMOTION_PUBLIC_JOBS = REMOTION_DIR / "public" / "jobs"

LogCallback = Callable[[str], None]


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def stage_asset_for_remotion(src_path: Path, job_dir: Path, target_name: str | None = None) -> str:
    """Copia um arquivo local para `remotion_studio/public/jobs/<job_id>/` e retorna o caminho relativo para `staticFile()`."""
    job_dir.mkdir(parents=True, exist_ok=True)
    fname = target_name or src_path.name
    dst = job_dir / fname
    shutil.copy2(src_path, dst)
    rel = dst.relative_to(REMOTION_DIR / "public").as_posix()
    return rel


def render_remotion_composition(
    composition_id: str,
    props: dict[str, Any],
    output_mp4: Path,
    job_id: str | None = None,
    cleanup_job: bool = True,
    log_cb: LogCallback | None = None,
) -> Path:
    """Invoca o Remotion CLI em 1080x1920@60fps passando `props` via arquivo JSON."""
    if not (REMOTION_DIR / "node_modules").exists():
        raise RuntimeError(
            f"Dependências do Remotion não instaladas em {REMOTION_DIR}. Execute 'npm install' dentro de remotion_studio."
        )

    jid = job_id or f"job_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    job_public_dir = REMOTION_PUBLIC_JOBS / jid
    job_public_dir.mkdir(parents=True, exist_ok=True)
    props_file = job_public_dir / "render_props.json"
    props_file.write_text(json.dumps(props, ensure_ascii=False, indent=2), encoding="utf-8")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    npx_bin = shutil.which("npx.cmd") or shutil.which("npx") or "npx"

    cmd = [
        npx_bin,
        "remotion",
        "render",
        "src/index.ts",
        composition_id,
        str(output_mp4.resolve()),
        f"--props={props_file.resolve()}",
        "--codec=h264",
        "--crf=18",
        "--pixel-format=yuv420p",
    ]
    _log(log_cb, f"[Remotion] Renderizando '{composition_id}' (60fps) -> {output_mp4.name}...")

    proc = subprocess.run(
        cmd,
        cwd=str(REMOTION_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=420,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    if cleanup_job:
        shutil.rmtree(job_public_dir, ignore_errors=True)

    if proc.returncode != 0 or not output_mp4.exists():
        err_tail = (proc.stderr or proc.stdout or "")[-900:]
        raise RuntimeError(f"Falha no render Remotion ({composition_id}):\n{err_tail}")

    mb = output_mp4.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[Remotion] Vídeo 60fps concluído! {output_mp4.name} ({mb:.1f} MB)")
    return output_mp4


def stage_sfx_for_job(job_public_dir: Path) -> dict[str, str]:
    """Gera e prepara os 3 SFX (`whoosh`, `ding`, `jackpot`) dentro do job atual do Remotion."""
    sfx_local = generate_sfx_pack(BASE_DIR / "assets" / "sfx")
    return {
        key: stage_asset_for_remotion(path, job_public_dir, target_name=path.name)
        for key, path in sfx_local.items()
    }
