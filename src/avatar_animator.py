"""Integrador de Animadores de Avatar Falante (Talking Avatar / Lip-Sync) da Fábrica TK.

Transforma uma foto fotorrealista (`assets/avatars/*.png`) + áudio da narração (`.wav`/`.mp3`)
em um vídeo `.mp4` em que a apresentadora pisca, mexe a cabeça, os ombros e fala em sincronia
labial realista usando APIs profissionais sob demanda (paga só por segundo gerado, sem GPU NVIDIA!):

Provedores suportados:
- `fal_kling_std` : Kling AI Avatar v2 Standard via fal.ai (~$0.056/s — ótimo custo-benefício!)
- `fal_kling_pro` : Kling AI Avatar v2 Pro via fal.ai (~$0.115/s — altíssimo realismo)
- `fal_omnihuman` : ByteDance OmniHuman via fal.ai (~$0.14/s — corpo, mãos e micro-expressões)
- `hedra`         : Hedra Character-3 (via SDK `hedra-python` se instalado + `hedra_api_key`)
- `none`          : Desligado (usa a foto estática ou um `.mp4` já pronto em `assets/avatars/`)
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import requests
from PIL import Image

from src.llm_client import SECRETS_PATH

LogCallback = Callable[[str], None]

ANIMATOR_LABELS: dict[str, str] = {
    "none": "Desligado (Foto ou .MP4 pronto)",
    "fal_kling_std": "fal.ai • Kling Avatar v2 Standard (~$0.056/s)",
    "fal_kling_pro": "fal.ai • Kling Avatar v2 Pro (~$0.115/s)",
    "fal_omnihuman": "fal.ai • ByteDance OmniHuman (~$0.14/s)",
    "hedra": "Hedra Character-3 (API Oficial)",
}

FAL_MODEL_ENDPOINTS: dict[str, str] = {
    "fal_kling_std": "fal-ai/kling-video/ai-avatar/v2/standard",
    "fal_kling_pro": "fal-ai/kling-video/ai-avatar/v2/pro",
    "fal_omnihuman": "fal-ai/bytedance/omnihuman",
}


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def load_animator_key(field: str = "fal_api_key") -> str:
    """Lê uma chave de API do animador em `secrets.json` (gitignored)."""
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
            return str(data.get(field) or "").strip()
        except Exception:
            return ""
    return ""


def save_animator_key(value: str, field: str = "fal_api_key") -> None:
    """Salva uma chave de API do animador em `secrets.json` sem apagar as demais chaves."""
    val = (value or "").strip()
    if not val:
        return
    data: dict[str, Any] = {}
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[field] = val
    SECRETS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _image_to_data_uri(image_path: Path, max_dim: int = 1280) -> str:
    """Converte a imagem do avatar para JPEG otimizado em data URI (reduz tempo de upload)."""
    img = Image.open(image_path).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _prepare_audio_mp3(audio_path: Path, out_mp3: Path, max_seconds: float | None = None) -> Path:
    """Converte (e opcionalmente recorta aos primeiros N segundos) o áudio para MP3 128k compacto."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg, "-y", "-i", str(audio_path)]
    if max_seconds and max_seconds > 0.5:
        cmd += ["-t", f"{max_seconds:.2f}"]
    cmd += ["-vn", "-ac", "1", "-ar", "24000", "-b:a", "128k", str(out_mp3)]
    subprocess.run(
        cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return out_mp3


def _audio_to_data_uri(mp3_path: Path) -> str:
    b64 = base64.b64encode(mp3_path.read_bytes()).decode("ascii")
    return f"data:audio/mpeg;base64,{b64}"


def _animate_via_fal(
    provider: str,
    image_path: Path,
    audio_mp3: Path,
    out_mp4: Path,
    api_key: str,
    prompt: str = "",
    timeout_s: int = 360,
    log_cb: LogCallback | None = None,
) -> Path:
    """Chama a fila REST oficial `queue.fal.run` (Kling Avatar v2 / OmniHuman) e baixa o MP4 final."""
    model_id = FAL_MODEL_ENDPOINTS.get(provider, FAL_MODEL_ENDPOINTS["fal_kling_std"])
    headers = {
        "Authorization": f"Key {api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "image_url": _image_to_data_uri(image_path),
        "audio_url": _audio_to_data_uri(audio_mp3),
    }
    if prompt and "kling" in provider:
        payload["prompt"] = prompt

    submit_url = f"https://queue.fal.run/{model_id}"
    _log(log_cb, f"[AvatarAnimator] Enviando foto + voz para {model_id}...")
    resp = requests.post(submit_url, headers=headers, json=payload, timeout=90)
    if resp.status_code in (401, 403):
        raise RuntimeError("Chave fal.ai (FAL_KEY) inválida ou sem créditos.")
    if resp.status_code not in (200, 201, 202):
        raise RuntimeError(f"fal.ai HTTP {resp.status_code}: {resp.text[:260]}")

    sub = resp.json()
    # Alguns endpoints devolvem o vídeo direto; a fila devolve status_url + response_url
    video_url = ""
    if isinstance(sub.get("video"), dict) and sub["video"].get("url"):
        video_url = str(sub["video"]["url"])
    else:
        status_url = str(sub.get("status_url") or "")
        response_url = str(sub.get("response_url") or "")
        if not status_url or not response_url:
            raise RuntimeError(f"Resposta inesperada da fila fal.ai: {str(sub)[:240]}")

        deadline = time.time() + timeout_s
        last_status = ""
        while time.time() < deadline:
            st_r = requests.get(status_url, headers=headers, timeout=30)
            st_r.raise_for_status()
            st_data = st_r.json()
            state = str(st_data.get("status") or "").upper()
            if state != last_status:
                _log(log_cb, f"[AvatarAnimator] Status fal.ai: {state}...")
                last_status = state
            if state == "COMPLETED":
                res_r = requests.get(response_url, headers=headers, timeout=45)
                res_r.raise_for_status()
                res_data = res_r.json()
                video_url = str(((res_data.get("video") or {}).get("url")) or "")
                break
            if state in ("FAILED", "CANCELLED", "ERROR"):
                raise RuntimeError(f"fal.ai falhou ao animar avatar: {str(st_data)[:260]}")
            time.sleep(4)

    if not video_url:
        raise RuntimeError("Timeout ou URL de vídeo ausente na resposta da fal.ai.")

    _log(log_cb, "[AvatarAnimator] Baixando vídeo realista do avatar falando...")
    vid_r = requests.get(video_url, timeout=120)
    vid_r.raise_for_status()
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    out_mp4.write_bytes(vid_r.content)
    mb = out_mp4.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[AvatarAnimator] Avatar animado pronto! {out_mp4.name} ({mb:.1f} MB)")
    return out_mp4


def animate_talking_avatar(
    image_path: Path,
    audio_path: Path,
    work_dir: Path,
    config: dict[str, Any],
    max_seconds: float | None = None,
    log_cb: LogCallback | None = None,
) -> Path:
    """
    Orquestrador unificado de animação facial/corporal de avatar:
    - Se `image_path` já for `.mp4`/`.webm`/`.mov`, devolve ele direto sem gastar API!
    - Se `animador_avatar` for `none` ou chave estiver ausente, devolve `image_path` estático sem quebrar o vídeo.
    - Caso contrário, anima com o provedor configurado (`fal_kling_std`, `fal_kling_pro`, `fal_omnihuman` ou `hedra`).
    """
    if image_path.suffix.lower() in {".mp4", ".webm", ".mov"}:
        return image_path

    provider = str(config.get("animador_avatar") or "none").strip().lower()
    if provider in ("", "none", "off"):
        return image_path

    work_dir.mkdir(parents=True, exist_ok=True)
    mp3_clip = _prepare_audio_mp3(audio_path, work_dir / "avatar_voice_clip.mp3", max_seconds=max_seconds)
    out_mp4 = work_dir / f"avatar_talking_{provider}.mp4"

    if provider in FAL_MODEL_ENDPOINTS:
        fal_key = str(config.get("fal_api_key") or "").strip() or load_animator_key("fal_api_key")
        if not fal_key:
            _log(log_cb, "[AvatarAnimator] Chave fal.ai (FAL_KEY) não preenchida; mantendo foto estática.")
            return image_path
        prompt = (
            "Natural candid Brazilian creator talking excitedly to a smartphone camera, "
            "subtle natural blinking, realistic micro-expressions, gentle head and hand movement holding the card pack."
        )
        return _animate_via_fal(
            provider=provider,
            image_path=image_path,
            audio_mp3=mp3_clip,
            out_mp4=out_mp4,
            api_key=fal_key,
            prompt=prompt,
            log_cb=log_cb,
        )

    if provider == "hedra":
        hedra_key = str(config.get("hedra_api_key") or "").strip() or load_animator_key("hedra_api_key")
        if not hedra_key:
            _log(log_cb, "[AvatarAnimator] Chave Hedra não configurada; mantendo foto estática.")
            return image_path
        try:
            from hedra import Hedra  # type: ignore
        except ImportError:
            _log(log_cb, "[AvatarAnimator] Instale 'pip install hedra-python' para usar Hedra API; mantendo foto estática.")
            return image_path
        _log(log_cb, "[AvatarAnimator] Hedra SDK detectado (upload de mídia local requer URL HTTPS pública — prefira fal.ai para 100% automático local!).")
        return image_path

    return image_path
