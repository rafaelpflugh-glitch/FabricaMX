"""Integrador de Animadores de Avatar Falante (Talking Avatar / Lip-Sync) da Fábrica TK.

Transforma uma foto fotorrealista (`assets/avatars/*.png`) + áudio da narração (`.wav`/`.mp3`)
em um vídeo `.mp4` em que a apresentadora pisca, mexe a cabeça, os ombros e fala em sincronia
labial realista — COM OPÇÕES 100% GRÁTIS NA NUVEM (ZeroGPU HuggingFace, sem placa NVIDIA!).

Provedores suportados:
- `hf_free_auto`      : 100% GRÁTIS (ZeroGPU) — tenta FantasyTalking -> Kandinsky S2V -> EchoMimic!
- `hf_fantasytalking` : 100% GRÁTIS (ZeroGPU) — ACVLab FantasyTalking (rosto, cabeça e corpo)
- `hf_kandinsky`      : 100% GRÁTIS (ZeroGPU) — Kandinsky Speech-to-Video 1.0 (5s/10s)
- `hf_echomimic`      : 100% GRÁTIS (ZeroGPU) — AntGroup EchoMimic (fala natural)
- `fal_kling_std`     : Opcional pago sob demanda — Kling Avatar v2 Standard via fal.ai (~$0.056/s)
- `fal_kling_pro`     : Opcional pago sob demanda — Kling Avatar v2 Pro via fal.ai (~$0.115/s)
- `fal_omnihuman`     : Opcional pago sob demanda — ByteDance OmniHuman via fal.ai (~$0.14/s)
- `none`              : Desligado (usa foto estática ou `.mp4` pronto jogado em `assets/avatars/`)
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
    "none": "Padrão Grátis (Usa Foto ou .MP4 falante em assets/avatars)",
    "hf_kandinsky": "HuggingFace • Kandinsky S2V 1.0 (Requer HF PRO)",
    "hf_fantasytalking": "HuggingFace • FantasyTalking (Requer HF PRO)",
    "hf_echomimic": "HuggingFace • EchoMimic (Requer HF PRO)",
    "fal_kling_std": "fal.ai • Kling Avatar v2 Standard (~$0.056/s)",
    "fal_kling_pro": "fal.ai • Kling Avatar v2 Pro (~$0.115/s)",
    "fal_omnihuman": "fal.ai • ByteDance OmniHuman (~$0.14/s)",
}

FAL_MODEL_ENDPOINTS: dict[str, str] = {
    "fal_kling_std": "fal-ai/kling-video/ai-avatar/v2/standard",
    "fal_kling_pro": "fal-ai/kling-video/ai-avatar/v2/pro",
    "fal_omnihuman": "fal-ai/bytedance/omnihuman",
}


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def load_animator_key(field: str = "hf_token") -> str:
    """Lê uma chave/token do animador em `secrets.json` (gitignored)."""
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
            return str(data.get(field) or "").strip()
        except Exception:
            return ""
    return ""


def save_animator_key(value: str, field: str = "hf_token") -> None:
    """Salva uma chave/token do animador em `secrets.json` sem apagar as demais chaves."""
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


def _image_to_jpg(image_path: Path, out_jpg: Path, max_dim: int = 1024) -> Path:
    img = Image.open(image_path).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_jpg, format="JPEG", quality=92)
    return out_jpg


def _image_to_data_uri(image_path: Path, max_dim: int = 1280) -> str:
    img = Image.open(image_path).convert("RGB")
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _prepare_audio_wav_or_mp3(
    audio_path: Path,
    out_file: Path,
    max_seconds: float | None = None,
    as_wav: bool = True,
) -> Path:
    """Converte (e opcionalmente recorta aos primeiros N segundos) o áudio para WAV 16kHz ou MP3 128k."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg, "-y", "-i", str(audio_path)]
    if max_seconds and max_seconds > 0.5:
        cmd += ["-t", f"{max_seconds:.2f}"]
    if as_wav:
        cmd += ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out_file)]
    else:
        cmd += ["-vn", "-ac", "1", "-ar", "24000", "-b:a", "128k", str(out_file)]
    subprocess.run(
        cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return out_file


def _audio_to_data_uri(mp3_path: Path) -> str:
    b64 = base64.b64encode(mp3_path.read_bytes()).decode("ascii")
    return f"data:audio/mpeg;base64,{b64}"


def _extract_gradio_video_path(result: Any) -> str:
    """Extrai o caminho/URL do vídeo retornado por diferentes versões do Gradio."""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        return str(result.get("video") or result.get("path") or result.get("url") or "")
    if isinstance(result, (list, tuple)) and result:
        return _extract_gradio_video_path(result[0])
    return ""


def _copy_or_download_video(src_ref: str, out_mp4: Path) -> Path:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    if src_ref.startswith(("http://", "https://")):
        r = requests.get(src_ref, timeout=120)
        r.raise_for_status()
        out_mp4.write_bytes(r.content)
        return out_mp4
    src_p = Path(src_ref)
    if not src_p.exists():
        raise RuntimeError(f"Arquivo de vídeo retornado não encontrado: {src_ref}")
    shutil.copy2(src_p, out_mp4)
    return out_mp4


def _animate_via_hf_space(
    space_key: str,
    image_jpg: Path,
    audio_wav: Path,
    out_mp4: Path,
    hf_token: str = "",
    log_cb: LogCallback | None = None,
) -> Path:
    """Executa animação facial/corporal 100% GRÁTIS via HuggingFace Spaces (ZeroGPU A10G)."""
    try:
        from gradio_client import Client, handle_file  # type: ignore
    except ImportError as exc:
        raise RuntimeError("Pacote 'gradio_client' não instalado. Execute: pip install gradio_client") from exc

    token_arg = hf_token.strip() or None
    prompt = (
        "A candid young Brazilian woman talking naturally and enthusiastically to a smartphone camera in her room, "
        "natural blinking, subtle head movement and expressive facial reactions while holding a trading card booster pack."
    )

    if space_key == "hf_sadtalker":
        space_id = "John6666/SadTalker"
        _log(log_cb, f"[AvatarGrátis] Conectando no Space 100% gratuito '{space_id}' (modo full 9:16 + piscada)...")
        client = Client(space_id, token=token_arg, verbose=False)
        res = client.predict(
            source_image=handle_file(str(image_jpg)),
            driven_audio=handle_file(str(audio_wav)),
            preprocess="full",
            still_mode=False,
            use_enhancer=False,
            batch_size=1,
            size="256",
            pose_style=0,
            facerender="facevid2vid",
            exp_scale=1.1,
            use_ref_video=False,
            ref_video=None,
            ref_info="pose",
            use_idle_mode=False,
            length_of_audio=5,
            use_blink=True,
            api_name="/test",
        )
    elif space_key == "hf_fantasytalking":
        space_id = "acvlab/FantasyTalking"
        _log(log_cb, f"[AvatarGrátis] Conectando no Space gratuito '{space_id}' (ZeroGPU)...")
        client = Client(space_id, token=token_arg, verbose=False)
        res = client.predict(
            image_path=handle_file(str(image_jpg)),
            audio_path=handle_file(str(audio_wav)),
            prompt=prompt,
            prompt_cfg_scale=5.0,
            audio_cfg_scale=5.0,
            audio_weight=1.0,
            image_size=512,
            max_num_frames=81,
            inference_steps=20,
            seed=1247,
            api_name="/generate_video",
        )
    elif space_key == "hf_kandinsky":
        space_id = "kandinskylab/Kandinsky-S2V-1.0-Demo"
        _log(log_cb, f"[AvatarGrátis] Conectando no Space gratuito '{space_id}' (ZeroGPU)...")
        client = Client(space_id, token=token_arg, verbose=False)
        res = client.predict(
            image=handle_file(str(image_jpg)),
            audio=handle_file(str(audio_wav)),
            prompt=prompt,
            seed=5,
            seconds=5,
            api_name="/generate",
        )
    elif space_key == "hf_echomimic":
        space_id = "fffiloni/EchoMimic"
        _log(log_cb, f"[AvatarGrátis] Conectando no Space gratuito '{space_id}' (ZeroGPU)...")
        client = Client(space_id, token=token_arg, verbose=False)
        res = client.predict(
            uploaded_img=handle_file(str(image_jpg)),
            uploaded_audio=handle_file(str(audio_wav)),
            width=512,
            height=512,
            length=120,
            seed=420,
            facemask_dilation_ratio=0.1,
            facecrop_dilation_ratio=0.5,
            context_frames=12,
            context_overlap=3,
            cfg=2.5,
            steps=25,
            sample_rate=16000,
            fps=24,
            device="cuda",
            api_name="/generate_video",
        )
    else:
        raise RuntimeError(f"Space gratuito desconhecido: {space_key}")

    vid_ref = _extract_gradio_video_path(res)
    if not vid_ref:
        raise RuntimeError(f"Space {space_id} não retornou caminho de vídeo válido: {str(res)[:200]}")

    saved = _copy_or_download_video(vid_ref, out_mp4)
    mb = saved.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[AvatarGrátis] Avatar animado com sucesso via {space_id}! ({mb:.1f} MB)")
    return saved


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

    return _copy_or_download_video(video_url, out_mp4)


def animate_talking_avatar(
    image_path: Path,
    audio_path: Path,
    work_dir: Path,
    config: dict[str, Any],
    max_seconds: float | None = 4.5,
    log_cb: LogCallback | None = None,
) -> Path:
    """
    Orquestrador unificado de animação facial/corporal de avatar (priorizando 100% GRÁTIS!):
    - Se `image_path` já for `.mp4`/`.webm`/`.mov`, usa direto sem gastar nada.
    - Se `animador_avatar` for `hf_free_auto` / `hf_fantasytalking` / `hf_kandinsky` / `hf_echomimic`,
      roda 100% GRÁTIS nos Spaces ZeroGPU do HuggingFace com fallback automático entre eles!
    - Se `animador_avatar` for `fal_*`, usa `fal.ai` (opcional pago sob demanda).
    - Em caso de fila cheia ou offline, cai suavemente para a foto estática sem quebrar o vídeo.
    """
    if image_path.suffix.lower() in {".mp4", ".webm", ".mov"}:
        return image_path

    provider = str(config.get("animador_avatar") or "none").strip().lower()
    if provider in ("", "none", "off", "hf_free_auto", "hf_sadtalker"):
        return image_path

    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4 = work_dir / f"avatar_talking_{provider}.mp4"

    # 1) Provedores 100% GRÁTIS na nuvem (HuggingFace ZeroGPU Spaces)
    if provider.startswith("hf_"):
        img_jpg = _image_to_jpg(image_path, work_dir / "avatar_input.jpg", max_dim=1024)
        wav_clip = _prepare_audio_wav_or_mp3(
            audio_path, work_dir / "avatar_voice_clip.wav", max_seconds=max_seconds, as_wav=True
        )
        hf_token = str(config.get("hf_token") or "").strip() or load_animator_key("hf_token")
        order = (
            ["hf_kandinsky", "hf_sadtalker", "hf_fantasytalking", "hf_echomimic"]
            if (hf_token and provider == "hf_free_auto")
            else (
                ["hf_sadtalker", "hf_kandinsky", "hf_fantasytalking", "hf_echomimic"]
                if provider == "hf_free_auto"
                else [provider]
            )
        )
        last_err = ""
        for sp in order:
            try:
                return _animate_via_hf_space(
                    space_key=sp,
                    image_jpg=img_jpg,
                    audio_wav=wav_clip,
                    out_mp4=out_mp4,
                    hf_token=hf_token,
                    log_cb=log_cb,
                )
            except Exception as exc:
                last_err = str(exc)
                _log(log_cb, f"[AvatarGrátis] '{sp}' indisponível no momento ({last_err[:120]}); tentando próximo...")
        _log(log_cb, f"[AvatarGrátis] Spaces ZeroGPU ocupados agora ({last_err[:120]}); mantendo foto estática.")
        return image_path

    # 2) Provedores pagos opcionais via fal.ai (Kling Avatar v2 / OmniHuman)
    if provider in FAL_MODEL_ENDPOINTS:
        fal_key = str(config.get("fal_api_key") or "").strip() or load_animator_key("fal_api_key")
        if not fal_key:
            _log(log_cb, "[AvatarAnimator] Chave fal.ai não preenchida; mantendo foto estática.")
            return image_path
        mp3_clip = _prepare_audio_wav_or_mp3(
            audio_path, work_dir / "avatar_voice_clip.mp3", max_seconds=max_seconds, as_wav=False
        )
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

    return image_path
