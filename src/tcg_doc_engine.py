"""TCG_Doc_Engine — Motor Cirúrgico de Mini-Documentários 16:9 EN-US (Pokémon & Magic) + Short 9:16 (45s).

Fluxo linear em 4 passos:
1. `step1_generate_script`: Gemini Flash gera roteiro investigativo JSON (8–11 min ou Piloto 60s),
   exatamente 3 prompts Google Flow/Veo 3 (`hook_veo_prompts`), lista `cards_to_fetch`,
   `scenes` estruturadas e `youtube_metadata` (3 títulos CTR, descrição com afiliados, prompt thumbnail).
2. `step2_fetch_assets`: baixa todas as cartas oficiais em HD via TCGdex (Pokémon) / Scryfall (Magic)
   e prepara a pasta `flow_clips/` (`hook_1.mp4`, `hook_2.mp4`, `hook_3.mp4`) com fallback elegante.
3. `step3_generate_narration`: gera áudio em blocos por cena (`Charon` ou `Puck` via Gemini Flash TTS),
   mede a duração real no milissegundo e salva `timeline.json`.
4. `step4_render_video` & `step4_export_short`: renderiza `TcgDoc16x9` (1920x1080) e, com 1 clique,
   exporta `TcgDocShort9x16` (1080x1920, 45s) derivado do mesmo roteiro com legendas cinéticas.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import BASE_DIR, slugify
from src.llm_client import generate_text_llm, load_gemini_api_key
from src.tcg_fetcher import fetch_card_by_name
from src.voice_studio import (
    generate_doc_sfx_pack,
    generate_doc_suspense_bed,
    synthesize_beat_synced_audio,
)

PROJECTS_ROOT = BASE_DIR / "projects"
REMOTION_DIR = BASE_DIR / "remotion_studio"
REMOTION_PUBLIC_JOBS = REMOTION_DIR / "public" / "jobs"

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float, str], None]

SUGGESTED_TOPICS = [
    "The $3.5 Million Fake Pokémon Box Scam That Fooled Logan Paul",
    "How The One Ring Became a $2,000,000 Magic: The Gathering Bounty",
    "The Secret 1998 Pikachu Illustrator Card That Broke the Collectibles Market",
    "How One Magic: The Gathering Reprint Crashed a $100 Million Collector Market",
    "The Dark Economy of Fake Graded Pokémon Slabs and Altered Cards",
    "Black Lotus Explained: Why a 1993 Piece of Cardboard Costs $3,000,000",
]

VALID_VISUAL_TYPES = {"veo_clip", "card_showcase", "price_chart", "timeline_event", "headline_quote"}
VALID_SFX = {"whoosh", "pop", "cash"}


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _parse_json_strict(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s == -1 or e == -1:
        raise RuntimeError(f"Resposta da IA não contém JSON válido: {cleaned[:240]}")
    return json.loads(cleaned[s : e + 1])


def list_projects() -> list[Path]:
    """Lista projetos existentes em `projects/` ordenados do mais recente ao mais antigo."""
    PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    dirs = [p for p in PROJECTS_ROOT.iterdir() if p.is_dir() and (p / "script.json").exists()]
    return sorted(dirs, key=lambda p: p.stat().st_mtime, reverse=True)


def create_project_dir(topic: str) -> Path:
    PROJECTS_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    pdir = PROJECTS_ROOT / f"{stamp}_{slugify(topic)[:36]}"
    for sub in ("flow_clips", "cards", "audio", "output"):
        (pdir / sub).mkdir(parents=True, exist_ok=True)
    readme = pdir / "flow_clips" / "LEIA_ME.txt"
    readme.write_text(
        "Solte aqui os 3 clipes de 8s gerados no Google Flow / Veo 3:\n"
        "  - hook_1.mp4\n"
        "  - hook_2.mp4\n"
        "  - hook_3.mp4\n\n"
        "Se algum arquivo não estiver aqui, o sistema usa automaticamente um fallback elegante\n"
        "com carta oficial HD + fundo editorial escuro animado (sem erro!).\n",
        encoding="utf-8",
    )
    return pdir


def inspect_flow_clips(project_dir: Path) -> dict[str, Path | None]:
    """Verifica quais dos 3 clipes do Google Flow (`hook_1.mp4`..`hook_3.mp4`) estão na pasta."""
    flow_dir = project_dir / "flow_clips"
    out: dict[str, Path | None] = {}
    for idx in (1, 2, 3):
        key = f"hook_{idx}"
        found: Path | None = None
        for ext in (".mp4", ".mov", ".webm"):
            cand = flow_dir / f"{key}{ext}"
            if cand.exists() and cand.stat().st_size > 10_000:
                found = cand
                break
        out[key] = found
    return out


# ==================== PASSO 1: PAUTA & ROTEIRO INVESTIGATIVO ====================
def step1_generate_script(
    topic: str,
    game_focus: str = "both",
    pilot_60s: bool = False,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> tuple[Path, dict[str, Any]]:
    """
    Gera o roteiro investigativo completo em EN-US + 3 prompts Veo 3 + cartas HD + metadados YouTube.
    - `pilot_60s=True` : ~60s (155–175 palavras, 6 cenas cobrindo TODOS os 5 tipos visuais para validação rápida!)
    - `pilot_60s=False`: 8–11 min (1.300–1.600 palavras, 20–24 cenas em capítulos estilo mini-documentário!)
    """
    cfg = dict(config or {})
    cfg["provedor_ia"] = "gemini"
    cfg["gemini_api_key"] = str(cfg.get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not cfg["gemini_api_key"]:
        raise RuntimeError("Chave Gemini API não configurada. Clique em ⚙ Config e cole sua chave do Google AI Studio.")

    project_dir = create_project_dir(topic)
    if progress_cb:
        progress_cb(0.15, "Escrevendo roteiro investigativo em Inglês...")
    _log(
        log_cb,
        f"[Passo 1] Gerando roteiro {'PILOTO 60s' if pilot_60s else 'COMPLETO 8–11 min'} (EN-US): {topic}",
    )

    if pilot_60s:
        length_spec = (
            "PILOT VALIDATION MODE (~60 seconds total):\n"
            "- Write EXACTLY 6 tight documentary scenes totaling 150 to 170 words in natural American English.\n"
            "- MUST include ALL 5 visual types in this exact variety so every visual module is demonstrated:\n"
            "  Scene 1: visual_type='veo_clip' (veo_slot=1, cold open hook, ~25 words)\n"
            "  Scene 2: visual_type='card_showcase' (official HD card with real USD price badge, ~25 words)\n"
            "  Scene 3: visual_type='price_chart' (animated USD line chart with 5 realistic data points, ~28 words)\n"
            "  Scene 4: visual_type='timeline_event' (editorial year milestone with highlighted key phrase, ~26 words)\n"
            "  Scene 5: visual_type='headline_quote' (investigative market headline/quote card, ~26 words)\n"
            "  Scene 6: visual_type='veo_clip' (veo_slot=2, sharp closing twist & CTA question, ~28 words)"
        )
    else:
        length_spec = (
            "FULL MINI-DOCUMENTARY MODE (8 to 11 minutes total):\n"
            "- Write 20 to 24 rich, gripping investigative scenes divided into 4–5 named chapters.\n"
            "- Total narration MUST be between 1,300 and 1,600 words in crisp, authoritative American English "
            "(style: MagnatesMedia, Patrick Boyle, ColdFusion meets TCG collectibles market journalism).\n"
            "- Open with Scenes 1–3 using `veo_clip` (veo_slot 1, 2, 3) for a cinematic 24-second documentary hook.\n"
            "- Alternate visual_type dynamically across `card_showcase`, `price_chart`, `timeline_event`, and `headline_quote` "
            "so no two consecutive scenes look identical and retention stays high all the way to minute 10."
        )

    game_hint = (
        "Pokémon TCG"
        if game_focus == "pokemon"
        else ("Magic: The Gathering" if game_focus == "magic" else "Pokémon TCG & Magic: The Gathering")
    )

    prompt = f"""You are an elite YouTube investigative documentary writer & creative director specializing in the high-RPM collectibles economy ({game_hint}: market bubbles, scams, iconic rarities, grading scandals, historic auctions).

TOPIC: "{topic}"

{length_spec}

STRICT REQUIREMENTS:
1. `hook_veo_prompts`: EXACTLY 3 cinematic 8-second prompts in English tailored for Google Flow / Veo 3 (16:9 widescreen, moody documentary lighting, photorealistic macro shots of cards/vaults/auction halls, slow camera push-in, NO readable text inside the video, NO watermarks).
2. `cards_to_fetch`: 3 to 6 REAL, famous, exact card names mentioned in the script (so TCGdex / Scryfall can download real official HD art!). Examples: "Charizard", "Pikachu", "Umbreon VMAX", "Black Lotus", "The One Ring", "Mox Sapphire".
3. Every `price_chart` scene MUST include `chart_title` and `chart_points` with 5 to 6 chronological points: `[{{"label": "1999", "value": 150}}, ...]`.
4. Every `card_showcase` scene MUST specify `card_name` matching one item in `cards_to_fetch`, plus `price_badge` (e.g. `"$420,000"`).
5. `youtube_metadata`:
   - `titles`: EXACTLY 3 high-CTR documentary titles in English;
   - `description`: SEO-optimized EN-US description with chapter timestamps placeholder and a clean affiliate links block (`[AFFILIATE_EBAY_LINK]`, `[AFFILIATE_TCGPLAYER_LINK]`, `[AFFILIATE_CARD_SLEEVES_LINK]`);
   - `tags`: 10 high-RPM English YouTube tags;
   - `thumbnail_prompt`: 1 clean, ultra-high-CTR YouTube thumbnail prompt (max 3 visual elements, dramatic lighting, no clutter).

Respond ONLY with valid JSON matching this exact schema:
{{
  "title": "Main Documentary Title",
  "game": "{game_focus}",
  "channel_name": "Vault Ledger",
  "channel_handle": "@vaultledger",
  "hook_veo_prompts": [
    "Prompt 1 for hook_1.mp4...",
    "Prompt 2 for hook_2.mp4...",
    "Prompt 3 for hook_3.mp4..."
  ],
  "cards_to_fetch": [
    {{"name": "Charizard", "game": "pokemon", "hint_set": "Base Set"}},
    {{"name": "Black Lotus", "game": "magic", "hint_set": "Alpha"}}
  ],
  "scenes": [
    {{
      "id": 1,
      "chapter": "CHAPTER 01 • THE MILLION DOLLAR ILLUSION",
      "visual_type": "veo_clip",
      "veo_slot": 1,
      "narration": "Spoken documentary narration for this scene...",
      "headline": "SHORT IMPACT HEADLINE",
      "subtext": "Optional concise secondary caption",
      "card_name": "Charizard",
      "price_badge": "$420,000",
      "year": "2022",
      "highlight_phrase": "Exact phrase to highlight like a yellow marker",
      "quote_source": "Auction House Record • 2022",
      "chart_title": "1st Edition Charizard PSA 10 Price (USD)",
      "chart_points": [
        {{"label": "2016", "value": 15000}},
        {{"label": "2018", "value": 45000}},
        {{"label": "2020", "value": 220000}},
        {{"label": "2022", "value": 420000}},
        {{"label": "2025", "value": 265000}}
      ],
      "sfx": "whoosh"
    }}
  ],
  "youtube_metadata": {{
    "titles": ["Title 1", "Title 2", "Title 3"],
    "description": "Full optimized English description with affiliate block...",
    "tags": ["pokemon investing", "tcg economy", "magic the gathering", "collectibles documentary"],
    "thumbnail_prompt": "Clean high-CTR thumbnail prompt..."
  }}
}}"""

    raw = generate_text_llm(
        prompt=prompt,
        config=cfg,
        expect_json=True,
        temperature=0.68,
        max_tokens=8192,
        timeout=95,
    )
    script_data = _parse_json_strict(raw)

    # Normalização defensiva para garantir estrutura impecável
    prompts_veo = [str(p).strip() for p in (script_data.get("hook_veo_prompts") or []) if str(p).strip()]
    while len(prompts_veo) < 3:
        prompts_veo.append(
            "Photorealistic 16:9 widescreen moody documentary macro shot of a graded collectible trading card inside a dark vault spotlight, slow cinematic dolly-in, golden dust particles, no text."
        )
    script_data["hook_veo_prompts"] = prompts_veo[:3]

    clean_scenes: list[dict[str, Any]] = []
    for idx, sc in enumerate(script_data.get("scenes") or []):
        narr = re.sub(r"\s+", " ", str(sc.get("narration") or "")).strip()
        if not narr:
            continue
        vtype = str(sc.get("visual_type") or "headline_quote").strip().lower()
        if vtype not in VALID_VISUAL_TYPES:
            vtype = "headline_quote"
        sfx = str(sc.get("sfx") or ("cash" if vtype in ("card_showcase", "price_chart") else "whoosh")).strip().lower()
        if sfx not in VALID_SFX:
            sfx = "whoosh"
        clean_scenes.append(
            {
                "id": idx + 1,
                "chapter": str(sc.get("chapter") or "").strip().upper()[:48],
                "visual_type": vtype,
                "veo_slot": int(sc.get("veo_slot") or ((idx % 3) + 1)),
                "narration": narr,
                "headline": str(sc.get("headline") or "")[:64],
                "subtext": str(sc.get("subtext") or "")[:110],
                "card_name": str(sc.get("card_name") or "").strip(),
                "price_badge": str(sc.get("price_badge") or "").strip()[:24],
                "year": str(sc.get("year") or "").strip()[:12],
                "highlight_phrase": str(sc.get("highlight_phrase") or "").strip()[:80],
                "quote_source": str(sc.get("quote_source") or "").strip()[:60],
                "chart_title": str(sc.get("chart_title") or "").strip()[:64],
                "chart_points": sc.get("chart_points") if isinstance(sc.get("chart_points"), list) else [],
                "sfx": sfx,
            }
        )
    if not clean_scenes:
        raise RuntimeError("A IA não retornou cenas válidas no roteiro.")

    script_data["scenes"] = clean_scenes
    script_data["pilot_60s"] = bool(pilot_60s)
    script_data["topic"] = topic
    script_data["word_count"] = sum(len(s["narration"].split()) for s in clean_scenes)
    script_data["project_dir"] = str(project_dir)

    (project_dir / "script.json").write_text(
        json.dumps(script_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _save_youtube_metadata_txt(project_dir, script_data)

    if progress_cb:
        progress_cb(1.0, "Roteiro e prompts Veo 3 prontos!")
    _log(
        log_cb,
        f"[Passo 1] Concluído! {len(clean_scenes)} cenas • {script_data['word_count']} palavras • 3 prompts Veo 3 salvos em {project_dir.name}/",
    )
    return project_dir, script_data


def _save_youtube_metadata_txt(project_dir: Path, script_data: dict[str, Any]) -> Path:
    ym = script_data.get("youtube_metadata") or {}
    titles = ym.get("titles") or [script_data.get("title") or "TCG Documentary"]
    desc = str(ym.get("description") or "").strip()
    tags = ", ".join(str(t) for t in (ym.get("tags") or []))
    thumb = str(ym.get("thumbnail_prompt") or "").strip()
    veos = script_data.get("hook_veo_prompts") or []

    lines = [
        "=== 3 HIGH-CTR YOUTUBE TITLES ===",
        *[f"{i+1}. {t}" for i, t in enumerate(titles)],
        "",
        "=== THUMBNAIL PROMPT (WHISK / IMAGEN / NANO BANANA) ===",
        thumb,
        "",
        "=== 3 GOOGLE FLOW / VEO 3 HOOK PROMPTS (8s EACH) ===",
        *[f"[hook_{i+1}.mp4]\n{p}\n" for i, p in enumerate(veos)],
        "=== YOUTUBE DESCRIPTION (EN-US + AFFILIATE READY) ===",
        desc,
        "",
        "=== TAGS ===",
        tags,
    ]
    out_txt = project_dir / "output" / "youtube_metadata.txt"
    out_txt.parent.mkdir(parents=True, exist_ok=True)
    out_txt.write_text("\n".join(lines), encoding="utf-8")
    return out_txt


# ==================== PASSO 2: COLETA DE CARTAS HD + PASTA FLOW ====================
def step2_fetch_assets(
    project_dir: Path,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Baixa todas as cartas oficiais em HD mencionadas em `script.json` e verifica os clipes Flow."""
    script_data = json.loads((project_dir / "script.json").read_text(encoding="utf-8"))
    cards_dir = project_dir / "cards"
    cards_dir.mkdir(parents=True, exist_ok=True)

    wanted: list[dict[str, str]] = []
    seen_names: set[str] = set()
    for item in script_data.get("cards_to_fetch") or []:
        if isinstance(item, str):
            nm, gm, hs = item, str(script_data.get("game") or "pokemon"), ""
        else:
            nm = str(item.get("name") or "").strip()
            gm = str(item.get("game") or script_data.get("game") or "pokemon").strip()
            hs = str(item.get("hint_set") or "").strip()
        if nm and nm.lower() not in seen_names:
            wanted.append({"name": nm, "game": gm, "hint_set": hs})
            seen_names.add(nm.lower())

    # Garante que toda carta referenciada em `scenes` também entre na busca
    for sc in script_data.get("scenes") or []:
        nm = str(sc.get("card_name") or "").strip()
        if nm and nm.lower() not in seen_names:
            wanted.append({"name": nm, "game": str(script_data.get("game") or "pokemon"), "hint_set": ""})
            seen_names.add(nm.lower())

    manifest: dict[str, dict[str, Any]] = {}
    total = max(1, len(wanted))
    for idx, item in enumerate(wanted):
        if progress_cb:
            progress_cb((idx + 0.3) / total, f"Baixando carta HD ({idx+1}/{total}): {item['name']}...")
        _log(log_cb, f"[Passo 2] Buscando carta oficial HD: {item['name']} ({item['game']})...")
        info = fetch_card_by_name(
            card_name=item["name"],
            game=item["game"],
            out_dir=cards_dir,
            hint_set=item["hint_set"],
        )
        if info:
            manifest[item["name"].lower()] = info
            _log(
                log_cb,
                f"[Passo 2] OK -> {info['name']} ({info['setName']}) • USD ${info['priceUsd']:.2f}",
            )
        else:
            _log(log_cb, f"[Passo 2] Aviso: não encontrada '{item['name']}'; será usado fallback elegante.")

    # Garante pelo menos 1 carta HD de reserva (Charizard ou Black Lotus) para fallbacks visuais
    if not manifest:
        fallback_game = "magic" if script_data.get("game") == "magic" else "pokemon"
        fallback_name = "Black Lotus" if fallback_game == "magic" else "Charizard"
        fb = fetch_card_by_name(fallback_name, fallback_game, cards_dir)
        if fb:
            manifest[fallback_name.lower()] = fb

    (cards_dir / "cards_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    flow_status = inspect_flow_clips(project_dir)
    if progress_cb:
        progress_cb(1.0, f"{len(manifest)} carta(s) HD baixadas!")
    _log(
        log_cb,
        f"[Passo 2] Concluído! {len(manifest)} carta(s) HD prontas • Flow clips encontrados: "
        f"{sum(1 for v in flow_status.values() if v)}/3",
    )
    return {"cards": manifest, "flow_clips": {k: str(v) if v else "" for k, v in flow_status.items()}}


# ==================== PASSO 3: NARRAÇÃO SINCRONIZADA + TIMELINE.JSON ====================
def step3_generate_narration(
    project_dir: Path,
    voice_choice: str = "doc_charon",
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Gera áudio em blocos por cena (`Charon` ou `Puck`), mede durações reais e grava `timeline.json`."""
    script_data = json.loads((project_dir / "script.json").read_text(encoding="utf-8"))
    scenes = script_data.get("scenes") or []
    if not scenes:
        raise RuntimeError("Nenhuma cena encontrada em script.json.")

    audio_dir = project_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    cfg = dict(config or {})
    cfg["idioma"] = "en-US"
    cfg["provedor_voz"] = str(cfg.get("provedor_voz") or "auto")
    cfg["tts_voz"] = "en-US-ChristopherNeural" if "charon" in voice_choice.lower() else "en-US-AndrewNeural"
    cfg["gemini_api_key"] = str(cfg.get("gemini_api_key") or "").strip() or load_gemini_api_key()

    beats = [str(s["narration"]).strip() for s in scenes]
    if progress_cb:
        progress_cb(0.15, f"Sintetizando narração sincronizada ({len(beats)} cenas • {voice_choice})...")
    _log(log_cb, f"[Passo 3] Gerando narração EN-US em {len(beats)} blocos exatos (voz: {voice_choice})...")

    final_wav, total_dur, beat_spans, word_timings = synthesize_beat_synced_audio(
        beats=beats,
        work_dir=audio_dir,
        config=cfg,
        provider=cfg["provedor_voz"],
        voice_style=voice_choice,
        pause_sec=0.22,
        log_cb=log_cb,
    )

    narr_out = audio_dir / "narration_full.wav"
    if final_wav.resolve() != narr_out.resolve():
        shutil.copy2(final_wav, narr_out)

    timeline_scenes: list[dict[str, Any]] = []
    for idx, sc in enumerate(scenes):
        s_t, e_t = beat_spans[idx] if idx < len(beat_spans) else (0.0, 4.0)
        next_start = beat_spans[idx + 1][0] if idx + 1 < len(beat_spans) else round(total_dur + 0.8, 3)
        entry = dict(sc)
        entry["startSec"] = round(s_t, 3)
        entry["endSec"] = round(next_start, 3)
        entry["durationSec"] = round(max(0.8, next_start - s_t), 3)
        timeline_scenes.append(entry)

    timeline = {
        "title": script_data.get("title") or "TCG Documentary",
        "channelName": script_data.get("channel_name") or "Vault Ledger",
        "channelHandle": script_data.get("channel_handle") or "@vaultledger",
        "voice": voice_choice,
        "narrationPath": str(narr_out),
        "totalDurationSec": round(total_dur + 0.85, 2),
        "scenes": timeline_scenes,
        "words": [{"text": w.text, "start": w.start, "end": w.end} for w in word_timings],
    }

    (audio_dir / "timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if progress_cb:
        progress_cb(1.0, f"Timeline sincronizada pronta ({timeline['totalDurationSec']:.1f}s)!")
    _log(
        log_cb,
        f"[Passo 3] Concluído! `timeline.json` salvo com {len(timeline_scenes)} cenas sincronizadas ({timeline['totalDurationSec']:.1f}s).",
    )
    return timeline


# ==================== PASSO 4: RENDER 16:9 & SHORT 9:16 (REMOTION) ====================
def _stage_file(src: Path, job_public: Path, target_name: str) -> str:
    job_public.mkdir(parents=True, exist_ok=True)
    dst = job_public / target_name
    shutil.copy2(src, dst)
    return dst.relative_to(REMOTION_DIR / "public").as_posix()


def _run_remotion_render(
    composition_id: str,
    props: dict[str, Any],
    output_mp4: Path,
    job_id: str,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
) -> Path:
    job_public = REMOTION_PUBLIC_JOBS / job_id
    job_public.mkdir(parents=True, exist_ok=True)
    props_file = job_public / "render_props.json"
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
        "--crf=19",
        "--concurrency=4",
        "--pixel-format=yuv420p",
    ]
    _log(log_cb, f"[Remotion] Renderizando '{composition_id}' -> {output_mp4.name}...")
    if progress_cb:
        progress_cb(0.10, f"Preparando {composition_id}...")

    proc = subprocess.Popen(
        cmd,
        cwd=str(REMOTION_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    tail: list[str] = []
    last_pct = -1
    if proc.stdout:
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            tail.append(line)
            if len(tail) > 40:
                tail.pop(0)
            m_ren = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", line)
            if m_ren:
                d_f, t_f = int(m_ren.group(1)), max(1, int(m_ren.group(2)))
                frac = min(1.0, d_f / t_f)
                pct = int(frac * 100)
                if pct >= last_pct + 4 or d_f == t_f:
                    last_pct = pct
                    if progress_cb:
                        progress_cb(0.18 + 0.80 * frac, f"Renderizando quadros ({d_f}/{t_f})...")
            elif "Bundling" in line and progress_cb:
                m_b = re.search(r"(\d+)%", line)
                if m_b:
                    progress_cb(0.08 + 0.08 * (int(m_b.group(1)) / 100.0), f"Empacotando Remotion ({m_b.group(1)}%)...")

    ret = proc.wait(timeout=1800)
    shutil.rmtree(job_public, ignore_errors=True)

    if ret != 0 or not output_mp4.exists():
        raise RuntimeError(f"Erro no Remotion ({composition_id}):\n" + "\n".join(tail[-18:]))

    mb = output_mp4.stat().st_size / (1024 * 1024)
    if progress_cb:
        progress_cb(1.0, f"Concluído! {output_mp4.name} ({mb:.1f} MB)")
    _log(log_cb, f"[Remotion] Pronto! {output_mp4.name} ({mb:.1f} MB)")
    return output_mp4


def _build_staged_doc_props(project_dir: Path, job_id: str, max_duration_sec: float | None = None) -> dict[str, Any]:
    timeline = json.loads((project_dir / "audio" / "timeline.json").read_text(encoding="utf-8"))
    manifest_p = project_dir / "cards" / "cards_manifest.json"
    cards_manifest: dict[str, dict[str, Any]] = (
        json.loads(manifest_p.read_text(encoding="utf-8")) if manifest_p.exists() else {}
    )
    flow_clips = inspect_flow_clips(project_dir)

    job_public = REMOTION_PUBLIC_JOBS / job_id
    job_public.mkdir(parents=True, exist_ok=True)

    # Stage áudio principal, trilha de suspense e SFX
    narr_path = Path(timeline["narrationPath"])
    rel_narr = _stage_file(narr_path, job_public, f"narration{narr_path.suffix}")
    bed_path = generate_doc_suspense_bed(BASE_DIR / "assets" / "sfx" / "doc_suspense_bed.wav")
    rel_music = _stage_file(bed_path, job_public, "doc_music.wav")
    sfx_map = generate_doc_sfx_pack(BASE_DIR / "assets" / "sfx")
    rel_sfx = {k: _stage_file(p, job_public, p.name) for k, p in sfx_map.items()}

    # Stage cartas HD
    staged_cards: dict[str, dict[str, Any]] = {}
    fallback_card_rel = ""
    fallback_card_meta: dict[str, Any] = {}
    for idx, (k, info) in enumerate(cards_manifest.items()):
        cp = Path(info["imagePath"])
        if cp.exists():
            rel = _stage_file(cp, job_public, f"card_{idx:02d}{cp.suffix}")
            staged = dict(info)
            staged["relSrc"] = rel
            staged_cards[k] = staged
            if not fallback_card_rel:
                fallback_card_rel = rel
                fallback_card_meta = staged

    # Stage clipes Google Flow (hook_1..3.mp4) se o usuário tiver colocado na pasta!
    staged_flow: dict[int, str] = {}
    for slot in (1, 2, 3):
        fp = flow_clips.get(f"hook_{slot}")
        if fp and fp.exists():
            staged_flow[slot] = _stage_file(fp, job_public, f"hook_{slot}{fp.suffix}")

    def _lookup_card(name: str) -> dict[str, Any]:
        low = (name or "").strip().lower()
        if low in staged_cards:
            return staged_cards[low]
        for k, v in staged_cards.items():
            if low and (low in k or k in low):
                return v
        return fallback_card_meta

    total_dur = float(timeline["totalDurationSec"])
    if max_duration_sec is not None:
        total_dur = min(total_dur, float(max_duration_sec))

    rem_scenes: list[dict[str, Any]] = []
    for sc in timeline.get("scenes") or []:
        s_t = float(sc["startSec"])
        e_t = float(sc["endSec"])
        if max_duration_sec is not None and s_t >= max_duration_sec:
            break
        if max_duration_sec is not None:
            e_t = min(e_t, max_duration_sec)
        card_meta = _lookup_card(str(sc.get("card_name") or ""))
        slot = int(sc.get("veo_slot") or 1)
        veo_rel = staged_flow.get(slot, "") if sc.get("visual_type") == "veo_clip" else ""

        price_badge = str(sc.get("price_badge") or "").strip()
        if not price_badge and card_meta.get("priceUsd"):
            price_badge = f"${float(card_meta['priceUsd']):,.2f}"

        rem_scenes.append(
            {
                "id": int(sc.get("id") or len(rem_scenes) + 1),
                "chapter": str(sc.get("chapter") or ""),
                "visualType": str(sc.get("visual_type") or "headline_quote"),
                "startSec": round(s_t, 3),
                "endSec": round(e_t, 3),
                "headline": str(sc.get("headline") or ""),
                "subtext": str(sc.get("subtext") or ""),
                "year": str(sc.get("year") or ""),
                "highlightPhrase": str(sc.get("highlight_phrase") or ""),
                "quoteSource": str(sc.get("quote_source") or ""),
                "veoSrc": veo_rel,
                "cardSrc": str(card_meta.get("relSrc") or fallback_card_rel),
                "cardName": str(card_meta.get("name") or sc.get("card_name") or ""),
                "cardSet": str(card_meta.get("setName") or ""),
                "cardRarity": str(card_meta.get("rarity") or ""),
                "priceBadge": price_badge,
                "chartTitle": str(sc.get("chart_title") or ""),
                "chartPoints": sc.get("chart_points") or [],
                "sfx": str(sc.get("sfx") or "whoosh"),
            }
        )

    words = [w for w in (timeline.get("words") or []) if max_duration_sec is None or float(w["start"]) < max_duration_sec]
    return {
        "title": str(timeline.get("title") or "TCG Market Documentary"),
        "channelName": str(timeline.get("channelName") or "Vault Ledger"),
        "channelHandle": str(timeline.get("channelHandle") or "@vaultledger"),
        "durationSec": round(max(4.0, total_dur), 2),
        "fps": 30,
        "scenes": rem_scenes,
        "words": words,
        "narrationAudioSrc": rel_narr,
        "musicAudioSrc": rel_music,
        "musicVolume": 0.10,
        "sfxWhooshSrc": rel_sfx["whoosh"],
        "sfxPopSrc": rel_sfx["pop"],
        "sfxCashSrc": rel_sfx["cash"],
    }


def step4_render_documentary_16x9(
    project_dir: Path,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Renderiza o Mini-Documentário 16:9 (1920x1080@30fps) via Remotion `TcgDoc16x9`."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"doc16x9_{stamp}"
    props = _build_staged_doc_props(project_dir, job_id=job_id, max_duration_sec=None)
    out_mp4 = project_dir / "output" / f"documentary_16x9_{stamp}.mp4"
    return _run_remotion_render(
        composition_id="TcgDoc16x9",
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )


def step4_export_short_9x16(
    project_dir: Path,
    duration_sec: float = 45.0,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    """Exporta 1 Short de chamada 9:16 (45s) derivado dos primeiros 45s do gancho + legendas cinéticas."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"docshort_{stamp}"
    props = _build_staged_doc_props(project_dir, job_id=job_id, max_duration_sec=duration_sec)
    out_mp4 = project_dir / "output" / f"short_9x16_{int(duration_sec)}s_{stamp}.mp4"
    return _run_remotion_render(
        composition_id="TcgDocShort9x16",
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )
