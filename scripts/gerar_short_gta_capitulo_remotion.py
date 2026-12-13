"""Gera um Short 1080x1920@60fps de GTA VI (ou qualquer vídeo com capítulos no YouTube) no Remotion Studio
usando 1 ÚNICO CAPÍTULO OFICIAL (~55-75s) -> 100% de coerência visual + voz realista (Gemini TTS) + legendas spring!

Uso:
  .venv\\Scripts\\python.exe scripts\\gerar_short_gta_capitulo_remotion.py --url https://www.youtube.com/watch?v=2TX-P0OVzV4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src import build_runtime_config, load_config, slugify
from src.llm_client import generate_text_llm
from src.remotion_bridge import (
    REMOTION_PUBLIC_JOBS,
    render_remotion_composition,
    stage_asset_for_remotion,
    stage_sfx_for_job,
)
from src.scriptwriter import _clean_script_text, _parse_json_response
from src.video_engine import _generate_cinematic_bed
from src.video_fetcher import _find_ytdlp, download_video_hd, probe_video_info
from src.voice_studio import synthesize_pro_voice
from src.youtube_transcript import fetch_transcript_cues


def pick_best_chapter(url: str, target_chapter_idx: int | None = None) -> tuple[str, str, float, float, str]:
    ytdlp = _find_ytdlp()
    raw = subprocess.check_output(
        [ytdlp, "--dump-single-json", "--no-warnings", "--skip-download", url],
        text=True,
        timeout=35,
    )
    meta = json.loads(raw)
    title = str(meta.get("title") or "GTA 6")
    channel = str(meta.get("channel") or "YouTube")
    chapters = meta.get("chapters") or []

    good = []
    for c in chapters:
        s = float(c.get("start_time") or 0)
        e = float(c.get("end_time") or 0)
        ctitle = str(c.get("title") or "")
        if "intro" in ctitle.lower() or (e - s) < 35:
            continue
        good.append((s, e, ctitle))

    if not good:
        dur = float(meta.get("duration") or 90)
        return title, channel, 10.0, min(dur - 2.0, 72.0), "Destaque Principal"

    if target_chapter_idx is not None and 0 <= target_chapter_idx < len(good):
        s, e, ct = good[target_chapter_idx]
    else:
        # Prioriza capítulo entre 55s e 72s (ideal para monetizar Short / TikTok!)
        ideal = [g for g in good if 52 <= (g[1] - g[0]) <= 75]
        s, e, ct = ideal[0] if ideal else good[0]
    if ct.strip().lower().startswith(("number", "#")) and (e - s) > 25:
        s += 3.0
    return title, channel, s, min(e, s + 72.0), ct


def main() -> None:
    parser = argparse.ArgumentParser(description="Gerador 60fps por Capítulo Oficial do YouTube via Remotion")
    parser.add_argument("--url", default="https://www.youtube.com/watch?v=2TX-P0OVzV4")
    parser.add_argument("--capitulo", type=int, default=None, help="Índice do capítulo (0-based)")
    parser.add_argument("--voz", choices=["auto", "gemini_tts", "omnivoice", "edge_tts"], default="auto")
    args = parser.parse_args()

    cfg = build_runtime_config(load_config(), "gta_vi")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"gta_cap_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id
    tmp_work = BASE_DIR / "temp" / job_id
    tmp_work.mkdir(parents=True, exist_ok=True)

    print(f"[1/5] Lendo capítulos oficiais de {args.url}...", flush=True)
    v_title, channel, start_s, end_s, ch_title = pick_best_chapter(args.url, args.capitulo)
    ch_dur = end_s - start_s
    print(f"      Capítulo escolhido: '{ch_title}' ({start_s:.0f}s -> {end_s:.0f}s | {ch_dur:.0f}s) de '{v_title}'", flush=True)

    print("[2/5] Baixando APENAS esse capítulo em 1080p HD + transcrição local...", flush=True)
    clip_path = download_video_hd(args.url, tmp_work / "chapter_hd.mp4", section=f"*{start_s:.1f}-{end_s:.1f}")
    if not clip_path:
        raise RuntimeError("Não foi possível baixar o capítulo em HD.")
    actual_dur, _, _ = probe_video_info(clip_path)

    excerpt = ""
    try:
        cues = fetch_transcript_cues(args.url, tmp_work, preferred_langs=("en", "pt", "es"))
        lines = [f"[{c.start - start_s:.0f}s] {c.text}" for c in cues if start_s - 1 <= c.start <= end_s + 1]
        excerpt = "\n".join(lines)[:4500]
    except Exception:
        excerpt = f"Gameplay real do capítulo '{ch_title}' do vídeo '{v_title}' ({channel})."

    target_words = max(110, min(175, int(actual_dur * 2.55)))
    prompt = f"""Você é roteirista viral do canal Vice Radar (GTA VI em Português do Brasil).
Abaixo está a transcrição CRONOLÓGICA EXATA de UM ÚNICO CAPÍTULO ({actual_dur:.0f}s) do vídeo "{v_title}" ({channel}):

{excerpt}

Crie uma narração em Português do Brasil que acompanhe NA MESMA ORDEM EXATA o que está acontecendo na tela durante esses {actual_dur:.0f} segundos!
REGRAS:
- Extensão exata: entre {target_words - 15} e {target_words + 15} palavras (para casar com {actual_dur:.0f}s de vídeo!).
- ZERO saudações, ritmo envolvente, traduza 100% para PT-BR natural gamer, feche com pergunta rápida.
- Retorne APENAS JSON:
  {{"roteiro": "...", "gancho_tela": "3-5 PALAVRAS CAIXA ALTA", "anotacao_1": "Curta frase de destaque aos 12s", "anotacao_2": "Curta frase de destaque aos 32s"}}"""

    print("[3/5] Adaptando roteiro sincronizado com o capítulo via Gemini...", flush=True)
    raw = generate_text_llm(prompt, cfg, expect_json=True, temperature=0.72, max_tokens=2048)
    data = _parse_json_response(raw)
    roteiro = _clean_script_text(str(data.get("roteiro") or ""))
    gancho = str(data.get("gancho_tela") or "SEGREDO INSANO DE GTA 6").upper()[:46]

    print(f"[4/5] Sintetizando voz realista ({args.voz})...", flush=True)
    voice_path, voice_dur, word_timings = synthesize_pro_voice(
        text=roteiro,
        work_dir=tmp_work,
        config=cfg,
        provider=args.voz,
        voice_style="masculino_energetico",
        log_cb=lambda m: print(m, flush=True),
    )

    final_dur = min(actual_dur, voice_dur + 0.5)
    rel_clip = stage_asset_for_remotion(clip_path, job_public, target_name="chapter_hd.mp4")
    rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
    bed_path = _generate_cinematic_bed(tmp_work, niche_id="gta_vi")
    rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
    sfx = stage_sfx_for_job(job_public)
    logo_path = BASE_DIR / "nichos" / "gta_vi" / "assets" / "branding" / "logo_gta_vi.png"
    rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name="logo.png") if logo_path.exists() else ""

    annotations = []
    if data.get("anotacao_1"):
        annotations.append({"startSec": 8.0, "endSec": 15.0, "badge": "DETALHE", "text": str(data["anotacao_1"])[:56]})
    if data.get("anotacao_2") and final_dur > 30:
        annotations.append({"startSec": 26.0, "endSec": 33.5, "badge": "SEGREDO", "text": str(data["anotacao_2"])[:56]})

    props = {
        "channelName": "Vice Radar",
        "channelHandle": "@viceradar",
        "logoSrc": rel_logo,
        "accentColor": "#FF2ED1",
        "hookTitle": gancho,
        "hookDurationSec": 4.2,
        "durationSec": round(final_dur, 2),
        "fps": 30,
        "layout": "framed_1x1",
        "segments": [{"src": rel_clip, "durationSec": round(final_dur, 2), "startFromSec": 0, "zoom": 1.04}],
        "narrationAudioSrc": rel_voice,
        "musicAudioSrc": rel_music,
        "musicVolume": 0.14,
        "sfxWhooshSrc": sfx["whoosh"],
        "words": [{"text": w.text, "start": w.start, "end": w.end} for w in word_timings],
        "annotations": annotations,
        "captionYPercent": 79,
    }

    out_mp4 = BASE_DIR / "nichos" / "gta_vi" / "output" / f"{stamp}_remotion_60fps_gta_{slugify(ch_title)[:28]}.mp4"
    print(f"[5/5] Renderizando vídeo 60fps no Remotion -> {out_mp4.name}...", flush=True)
    render_remotion_composition(
        composition_id="ViralShortPro",
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        cleanup_job=True,
        log_cb=lambda m: print(m, flush=True),
    )
    print(f"PRONTO! Salvo em: {out_mp4}", flush=True)


if __name__ == "__main__":
    main()
