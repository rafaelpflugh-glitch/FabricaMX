"""Motor 3D Massinha Alto RPM (EN-US / PT-BR) — 100% Original, Custo R$ 0,00.

Gera vídeos 3D estilo Claymation / Zack D. Films / 3D Explainer no Remotion + Three.js:
- Foco em nichos de maior RPM em dólar (Money & Wealth Psychology, Weird Human Body Science,
  Dark Psychology, Crazy Survival/History).
- Duração calibrada para 61–68 segundos (funciona em YouTube Shorts E TikTok Creator Rewards >1 min)
  ou 16:9 widescreen para YouTube!
- Zero limite de cota de gerador de imagens: toda a cena 3D (bonequinho de massinha piscando,
  falando em sincronia com a narração, cenários, moedas, gráficos 3D, coração, cérebro, relógio)
  é renderizada por código no PC!
"""

from __future__ import annotations

import random
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import BASE_DIR, OUTPUT_DIR, slugify
from src.llm_client import generate_text_llm
from src.remotion_bridge import (
    REMOTION_PUBLIC_JOBS,
    render_remotion_composition,
    stage_asset_for_remotion,
    stage_sfx_for_job,
)
from src.scraper import NewsArticle
from src.scriptwriter import ScriptPackage, _clean_script_text, _parse_json_response
from src.video_engine import _generate_cinematic_bed, _pick_random_asset, save_post_metadata_txt
from src.voice_studio import synthesize_beat_synced_audio

LogCallback = Callable[[str], None]

CLAY3D_NICHES: dict[str, dict[str, Any]] = {
    "money_psychology": {
        "label": "💰 Money & Wealth Psychology (Maior RPM $)",
        "channel_name": "ClayWealth",
        "channel_handle": "@claywealth",
        "accent": "#4ADE80",
        "default_bg": "dark_money",
        "topics": [
            "Why 90% of people stay broke even with a good salary (the lifestyle creep trap)",
            "How credit card companies legally trick your brain into spending 18% more",
            "Why saving money in a regular bank account actually makes you poorer every year",
            "The 50/30/20 trap vs how wealthy people automate their first paycheck dollar",
            "Why one $6 daily habit quietly costs you $47,000 over 15 years",
            "How rich people use debt to buy assets while everyone else uses debt for liabilities",
        ],
    },
    "human_body": {
        "label": "🧠 Weird Human Body & Science (Zack D. Style)",
        "channel_name": "ClayScience",
        "channel_handle": "@clayscience",
        "accent": "#22D3EE",
        "default_bg": "medical_mint",
        "topics": [
            "What actually happens to your brain and body if you wake up at 3 AM every night",
            "What happens inside your body if you stop drinking water for 72 hours",
            "Why your brain deletes 90% of your dreams within 5 minutes of waking up",
            "What happens to your heart when you drink two energy drinks back to back",
            "Why scrolling your phone in bed tricks your brain into thinking it is noon",
        ],
    },
    "dark_psychology": {
        "label": "👁️ Dark Psychology & Social Hacks (Alta Retenção)",
        "channel_name": "ClayMind",
        "channel_handle": "@claymind",
        "accent": "#E879F9",
        "default_bg": "deep_violet",
        "topics": [
            "Why staying silent for 4 seconds makes people reveal the truth",
            "The Benjamin Franklin Effect: why asking someone for a small favor makes them like you",
            "3 subtle body language signs someone is secretly lying to you",
            "Why mirroring someone's posture builds instant subconscious trust",
            "The Spotlight Effect: why nobody is actually judging you as much as you think",
        ],
    },
    "crazy_survival": {
        "label": "🔥 What Happens If / Survival (Viral Global)",
        "channel_name": "ClayFacts",
        "channel_handle": "@clayfacts",
        "accent": "#FACC15",
        "default_bg": "danger_crimson",
        "topics": [
            "What actually happens to your body if you fall into a volcano",
            "Why you should never drink seawater even if you are stranded on a raft",
            "What happens if an airplane door opens at 35,000 feet",
            "How a single tiny math mistake cost NASA 125 million dollars in 1999",
        ],
    },
}

VALID_MOODS = {"happy", "shocked", "sad", "angry", "thinking", "rich", "danger"}
VALID_SCENES = {
    "solo_explainer",
    "two_characters",
    "money_rain",
    "chart_moon",
    "chart_crash",
    "brain_scan",
    "clock_rush",
    "spotlight_fact",
}
VALID_PROPS = {
    "coin",
    "money_stack",
    "brain",
    "heart",
    "phone",
    "clock",
    "warning",
    "lightbulb",
    "rocket",
    "shield",
    "credit_card",
}
VALID_BGS = {"warm_studio", "dark_money", "medical_mint", "danger_crimson", "deep_violet"}
CLAY_COLORS = ["#FF6B6B", "#4ECDC4", "#FFD93D", "#A78BFA", "#60A5FA", "#FB923C", "#34D399"]


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def run_remotion_clay3d_pipeline(
    config: dict[str, Any],
    work_dir: Path,
    topic_override: str = "",
    niche_key: str = "money_psychology",
    language: str = "en-US",
    aspect_ratio: str = "9:16",
    progress_cb: Callable[[float, str], None] | None = None,
    log_cb: LogCallback | None = None,
) -> tuple[Path, Path, NewsArticle, ScriptPackage]:
    """
    Gera 1 vídeo completo 3D Massinha (61–68s, ideal para Alto RPM EUA no YouTube Shorts + TikTok >1m):
    1. IA escreve roteiro de altíssima retenção dividido em 7–8 cenas visuais 3D.
    2. VoiceStudio gera narração humana nativa (EN-US ou PT-BR) grátis via Gemini Flash TTS.
    3. Alinha cada cena 3D exatamente aos timestamps reais da fala (boca do bonequinho sincronizada!).
    4. Renderiza em 3D real (Three.js + Remotion com aceleração ANGLE GPU) -> MP4 + TXT pronto!
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    paths_dict = config.get("paths") or {}
    output_dir = Path(paths_dict["output_dir"]) if paths_dict.get("output_dir") else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    meta = CLAY3D_NICHES.get(niche_key, CLAY3D_NICHES["money_psychology"])
    chosen_topic = (topic_override or "").strip() or random.choice(meta["topics"])
    is_en = language.lower().startswith("en")
    lang_label = "American English (natural, punchy US creator tone)" if is_en else "Português do Brasil (natural e envolvente)"

    _log(log_cb, f"[Clay3D] Criando roteiro + direção de 8 cenas 3D ({'EN-US Alto RPM' if is_en else 'PT-BR'}): {chosen_topic[:68]}...")

    prompt = f"""You are an elite viral 3D Claymation scriptwriter and director (like Zack D. Films + top US finance/psychology Shorts).
Write a high-retention 62 to 66 second script in {lang_label} about:
"{chosen_topic}"

CRITICAL RULES FOR HIGH RPM & >1 MINUTE RETENTION:
1. Total length MUST be between 155 and 180 words (so narration lasts 61–67 seconds — qualifying for TikTok Creator Rewards >1 min AND YouTube Shorts!).
2. Start with a brutal 3-second curiosity hook (NO "Hey guys", NO "Welcome back").
3. Break the narration into EXACTLY 8 visual beats ("scenes") in chronological order. Each scene has its own spoken `narration` (18–25 words), a punchy 2–4 word `headline`, an optional eye-catching `statNumber` (like "$47,000", "90%", "72 HRS", or "" if none), and 3D Claymation stage directions.
4. End with a quick debate question that sparks comments.

Allowed values:
- mood: "happy" | "shocked" | "sad" | "angry" | "thinking" | "rich" | "danger"
- sceneType: "solo_explainer" | "two_characters" | "money_rain" | "chart_moon" | "chart_crash" | "brain_scan" | "clock_rush" | "spotlight_fact"
- prop: "coin" | "money_stack" | "brain" | "heart" | "phone" | "clock" | "warning" | "lightbulb" | "rocket" | "shield" | "credit_card"
- bgTheme: "warm_studio" | "dark_money" | "medical_mint" | "danger_crimson" | "deep_violet"

Respond ONLY with valid JSON:
{{
  "title": "Catchy viral title (max 65 chars)",
  "hook_title": "3 TO 5 WORDS HOOK",
  "description": "1 short engaging caption without hashtags",
  "hashtags": ["#tag1", "#tag2", "#tag3", "#tag4", "#tag5", "#tag6"],
  "scenes": [
    {{
      "narration": "Exact spoken text for beat 1...",
      "headline": "2-4 WORD CALLOUT",
      "statNumber": "$47,000",
      "mood": "shocked",
      "sceneType": "money_rain",
      "prop": "money_stack",
      "clayColor": "#FF6B6B",
      "bgTheme": "{meta['default_bg']}"
    }}
  ]
}}"""

    raw = generate_text_llm(prompt=prompt, config=config, expect_json=True, temperature=0.75, max_tokens=4096, timeout=90)
    data = _parse_json_response(raw)

    raw_scenes = data.get("scenes") or []
    if not raw_scenes:
        raise RuntimeError("IA não retornou cenas 3D válidas para o vídeo de massinha.")

    cleaned_scenes: list[dict[str, Any]] = []
    full_parts: list[str] = []
    for idx, sc in enumerate(raw_scenes[:10]):
        narr = _clean_script_text(str(sc.get("narration") or ""))
        if not narr:
            continue
        full_parts.append(narr)
        mood = str(sc.get("mood") or "thinking").strip().lower()
        st = str(sc.get("sceneType") or "solo_explainer").strip().lower()
        prop = str(sc.get("prop") or "lightbulb").strip().lower()
        bg = str(sc.get("bgTheme") or meta["default_bg"]).strip().lower()
        color = str(sc.get("clayColor") or "").strip()
        if not color.startswith("#") or len(color) != 7:
            color = CLAY_COLORS[idx % len(CLAY_COLORS)]
        cleaned_scenes.append(
            {
                "narration": narr,
                "word_count": max(1, len(narr.split())),
                "headline": str(sc.get("headline") or "")[:32].upper(),
                "statNumber": str(sc.get("statNumber") or "")[:14],
                "mood": mood if mood in VALID_MOODS else "thinking",
                "sceneType": st if st in VALID_SCENES else "solo_explainer",
                "prop": prop if prop in VALID_PROPS else "lightbulb",
                "clayColor": color,
                "secondaryColor": CLAY_COLORS[(idx + 3) % len(CLAY_COLORS)],
                "bgTheme": bg if bg in VALID_BGS else meta["default_bg"],
            }
        )

    roteiro = " ".join(full_parts).strip()
    title = str(data.get("title") or chosen_topic[:60]).strip()
    gancho = str(data.get("hook_title") or cleaned_scenes[0]["headline"] or title[:32]).strip().upper()[:42]
    desc = str(data.get("description") or title).strip()
    hashtags = [
        (h if str(h).startswith("#") else f"#{h}")
        for h in (data.get("hashtags") or ["#MoneyPsychology", "#3DAnimation", "#Claymation", "#FinanceTips", "#Shorts"])
    ][:8]

    # Gera narração SINCRONIZADA CENA POR CENA (zero drift entre corte 3D, contador $ e legenda!)
    if progress_cb:
        progress_cb(0.20, "Gerando voz sincronizada cena por cena...")
    voice_cfg = dict(config)
    voice_cfg["idioma"] = "en-US" if is_en else "pt-BR"
    if is_en:
        voice_cfg["tts_voz"] = "en-US-AndrewNeural"
    voice_provider = str(config.get("provedor_voz") or "auto")
    voice_path, voice_dur, beat_spans, word_timings = synthesize_beat_synced_audio(
        beats=[s["narration"] for s in cleaned_scenes],
        work_dir=work_dir,
        config=voice_cfg,
        provider=voice_provider,
        voice_style="masculino_energetico",
        pause_sec=0.14,
        log_cb=log_cb,
    )

    # Aplica os timestamps REAIS medidos no FFmpeg em cada cena 3D (timing cravado no milissegundo!)
    final_dur = round(voice_dur + 0.65, 2)
    remotion_scenes: list[dict[str, Any]] = []
    for idx, sc in enumerate(cleaned_scenes):
        s_t = beat_spans[idx][0] if idx < len(beat_spans) else 0.0
        next_s = beat_spans[idx + 1][0] if idx + 1 < len(beat_spans) else final_dur
        remotion_scenes.append(
            {
                "startSec": round(s_t, 3),
                "endSec": round(next_s, 3),
                "headline": sc["headline"],
                "statNumber": sc["statNumber"],
                "mood": sc["mood"],
                "sceneType": sc["sceneType"],
                "prop": sc["prop"],
                "clayColor": sc["clayColor"],
                "secondaryColor": sc["secondaryColor"],
                "bgTheme": sc["bgTheme"],
            }
        )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"clay3d_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id

    rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
    bed_path = _generate_cinematic_bed(work_dir, niche_id="gta_vi")
    rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
    sfx = stage_sfx_for_job(job_public)

    brand_dir = Path(paths_dict["branding_dir"]) if paths_dict.get("branding_dir") else (BASE_DIR / "assets" / "branding")
    logo_path = _pick_random_asset([brand_dir], (".png", ".jpg", ".webp"))
    rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name=f"logo{logo_path.suffix}") if logo_path else ""

    props = {
        "channelName": meta["channel_name"],
        "channelHandle": meta["channel_handle"],
        "logoSrc": rel_logo,
        "accentColor": meta["accent"],
        "hookTitle": gancho,
        "durationSec": final_dur,
        "fps": 30,
        "aspectRatio": "16:9" if aspect_ratio == "16:9" else "9:16",
        "scenes": remotion_scenes,
        "words": [{"text": w.text, "start": w.start, "end": w.end} for w in word_timings],
        "narrationAudioSrc": rel_voice,
        "musicAudioSrc": rel_music,
        "musicVolume": 0.13,
        "sfxWhooshSrc": sfx["whoosh"],
        "sfxDingSrc": sfx["ding"],
    }

    lang_tag = "enUS" if is_en else "ptBR"
    base_name = f"{stamp}_clay3d_{lang_tag}_{slugify(title)[:28]}"
    mp4_out = output_dir / f"{base_name}.mp4"
    txt_out = output_dir / f"{base_name}.txt"

    _log(log_cb, f"[Clay3D] Renderizando 3D Massinha ({len(remotion_scenes)} cenas, {final_dur:.1f}s, {props['aspectRatio']})...")
    render_remotion_composition(
        composition_id="ClayExplainer3D",
        props=props,
        output_mp4=mp4_out,
        job_id=job_id,
        cleanup_job=True,
        extra_args=["--gl=angle"],
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    save_post_metadata_txt(
        txt_path=txt_out,
        title=title,
        source=f"Clay3D Alto RPM ({lang_tag} • {meta['channel_name']})",
        url=f"clay3d://{niche_key}/{slugify(title)[:36]}_{stamp}",
        gancho_tela=gancho,
        descricao_tiktok=desc,
        hashtags=hashtags,
        roteiro=roteiro,
    )

    article = NewsArticle(
        title=title,
        url=f"clay3d://{niche_key}/{slugify(title)[:36]}_{stamp}",
        source=f"Clay3D • {meta['channel_name']} ({lang_tag})",
        summary=desc,
        full_text=roteiro,
    )
    script = ScriptPackage(
        roteiro=roteiro,
        gancho_tela=gancho,
        descricao_tiktok=desc,
        hashtags=hashtags,
        word_count=len(roteiro.split()),
    )
    return mp4_out, txt_out, article, script
