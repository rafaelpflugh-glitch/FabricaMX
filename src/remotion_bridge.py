"""Ponte Python -> Remotion Studio (60fps) da Fábrica TK.

Permite renderizar qualquer uma das 3 composições profissionais do Remotion:
- `ViralShortPro` (GTA VI por capítulo, análises musicais com callouts, cortes com legendas spring)
- `TcgPackOpening` (Abertura de Booster Magic/Pokémon com flip 3D, brilho holo e saldo ao vivo)
- `ViralQuizFast` (Quizzes relâmpago de 10-18s estilo @Pokepampz)
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import BASE_DIR, OUTPUT_DIR, slugify
from src.avatar_animator import animate_talking_avatar
from src.llm_client import DEFAULT_GEMINI_MODEL, _call_gemini_rest, generate_text_llm, is_gemini_active, load_gemini_api_key
from src.scraper import NewsArticle
from src.scriptwriter import ScriptPackage, _clean_script_text, _language_pack, _normalize_hashtags, _parse_json_response
from src.tcg_fetcher import fetch_magic_booster_pack, fetch_pokemon_booster_pack
from src.video_engine import _generate_cinematic_bed, _pick_random_asset, save_post_metadata_txt
from src.video_fetcher import _find_ytdlp, download_video_hd, probe_video_info
from src.voice_studio import generate_sfx_pack, synthesize_beat_synced_audio, synthesize_pro_voice
from src.youtube_transcript import discover_youtube_candidate, fetch_transcript_cues

REMOTION_DIR = BASE_DIR / "remotion_studio"
REMOTION_PUBLIC_JOBS = REMOTION_DIR / "public" / "jobs"
AVATARS_DIR = BASE_DIR / "assets" / "avatars"

AVATAR_FRIENDLY_NAMES: dict[str, str] = {
    "ruiva_casual_laranja.png": "Ruiva Casual Natural • Laranja (Olhos Castanhos)",
    "ruiva_pack_pokemon.png": "Ruiva Alt E-Girl • Pack Pokémon (PC Dark)",
    "ruiva_pack_magic.png": "Ruiva Alt E-Girl • Pack Magic (PC Dark)",
    "nerd_girl_avatar.png": "Ruiva Alt E-Girl • Pack Neutro (PC Dark)",
    "nerd_girl_celular_v1.png": "Ruiva Alt E-Girl • Câmera Real (Franja Leve)",
    "nerd_girl_alt_studio.png": "Ruiva Alt E-Girl • Estúdio Dark",
    "nerd_girl_ruiva_fofa.png": "Ruiva Geek Fofa (Olhos Azuis)",
    "nerd_girl_ruiva_castanhos.png": "Ruiva Geek Fofa (Olhos Castanhos)",
    "nerd_girl_ruiva_natural.png": "Ruiva Geek TCG (Sem Franja)",
    "nerd_girl_egirl.png": "E-Girl Morena / Alt-Gamer (Quarto Neon)",
    "nerd_girl_casual.png": "Streamer Casual (Visual Natural)",
}

LogCallback = Callable[[str], None]


def list_available_avatars() -> list[tuple[str, str]]:
    """Retorna lista ordenada de (arquivo_ou_none, label_amigavel) encontrados em `assets/avatars/`."""
    items: list[tuple[str, str]] = []
    seen: set[str] = set()
    valid_exts = {".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mov"}

    if AVATARS_DIR.exists():
        # Primeiro os avatares principais na ordem recomendada
        for fname, label in AVATAR_FRIENDLY_NAMES.items():
            if (AVATARS_DIR / fname).exists():
                items.append((fname, label))
                seen.add(fname)
        # Depois qualquer outra imagem ou vídeo talking-head que o usuário jogar na pasta
        for f in sorted(AVATARS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if f.is_file() and f.suffix.lower() in valid_exts and f.name not in seen:
                pretty = f.stem.replace("_", " ").replace("-", " ").title()
                tag = "Vídeo" if f.suffix.lower() in {".mp4", ".webm", ".mov"} else "Foto"
                items.append((f.name, f"{pretty} ({tag})"))
                seen.add(f.name)

    items.append(("none", "Sem Avatar (Apenas Vídeo / Cartas)"))
    return items


def resolve_avatar_path(config: dict[str, Any], allow_default: bool = True) -> Path | None:
    """Resolve o caminho do avatar selecionado na interface (ou None se 'none')."""
    selected = str(config.get("avatar_selecionado") or "").strip()
    if selected.lower() == "none":
        return None
    if selected:
        candidate = AVATARS_DIR / selected
        if candidate.exists():
            return candidate
    if allow_default:
        default_path = AVATARS_DIR / "nerd_girl_avatar.png"
        if default_path.exists():
            return default_path
    return None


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
    extra_args: list[str] | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    log_cb: LogCallback | None = None,
) -> Path:
    """Invoca o Remotion CLI transmitindo progresso real (Bundling / Rendered X/Y) para a UI nunca parecer travada!"""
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
        "--crf=19",
        "--concurrency=4",
        "--pixel-format=yuv420p",
    ]
    if extra_args:
        cmd.extend(extra_args)
    _log(log_cb, f"[Remotion] Renderizando '{composition_id}' -> {output_mp4.name}...")
    if progress_cb:
        progress_cb(0.35, "Empacotando cena no Remotion...")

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

    tail_lines: list[str] = []
    last_pct = -1
    if proc.stdout:
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            tail_lines.append(line)
            if len(tail_lines) > 40:
                tail_lines.pop(0)
            m_ren = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", line)
            if m_ren:
                done_f, tot_f = int(m_ren.group(1)), max(1, int(m_ren.group(2)))
                frac = min(1.0, done_f / tot_f)
                pct = int(frac * 100)
                if pct >= last_pct + 5 or done_f == tot_f:
                    last_pct = pct
                    if progress_cb:
                        progress_cb(0.42 + 0.55 * frac, f"Renderizando quadros ({done_f}/{tot_f})...")
            elif "Bundling" in line and progress_cb:
                m_b = re.search(r"(\d+)%", line)
                if m_b:
                    progress_cb(0.35 + 0.06 * (int(m_b.group(1)) / 100.0), f"Preparando Remotion ({m_b.group(1)}%)...")

    ret = proc.wait(timeout=420)
    if cleanup_job:
        shutil.rmtree(job_public_dir, ignore_errors=True)

    if ret != 0 or not output_mp4.exists():
        err_tail = "\n".join(tail_lines[-18:])
        raise RuntimeError(f"Falha no render Remotion ({composition_id}):\n{err_tail}")

    mb = output_mp4.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[Remotion] Vídeo concluído! {output_mp4.name} ({mb:.1f} MB)")
    return output_mp4


def stage_sfx_for_job(job_public_dir: Path) -> dict[str, str]:
    """Gera e prepara os 3 SFX (`whoosh`, `ding`, `jackpot`) dentro do job atual do Remotion."""
    sfx_local = generate_sfx_pack(BASE_DIR / "assets" / "sfx")
    return {
        key: stage_asset_for_remotion(path, job_public_dir, target_name=path.name)
        for key, path in sfx_local.items()
    }


def _pick_chapter_from_youtube(url: str, log_cb: LogCallback | None = None) -> tuple[str, str, float, float, str]:
    """Lê os capítulos oficiais do YouTube e escolhe 1 capítulo fechado (ideal 52–75s) para coerência visual 100%."""
    ytdlp = _find_ytdlp()
    raw = subprocess.check_output(
        [ytdlp, "--dump-single-json", "--no-warnings", "--skip-download", url],
        text=True,
        timeout=35,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    meta = json.loads(raw)
    title = str(meta.get("title") or "GTA VI")
    channel = str(meta.get("channel") or "YouTube")
    chapters = meta.get("chapters") or []

    good: list[tuple[float, float, str]] = []
    for c in chapters:
        s = float(c.get("start_time") or 0)
        e = float(c.get("end_time") or 0)
        ctitle = str(c.get("title") or "")
        if "intro" in ctitle.lower() or (e - s) < 35:
            continue
        good.append((s, e, ctitle))

    if not good:
        dur = float(meta.get("duration") or 90)
        return title, channel, 12.0, min(dur - 2.0, 72.0), "Destaque Principal"

    ideal = [g for g in good if 52 <= (g[1] - g[0]) <= 76]
    s, e, ct = ideal[0] if ideal else good[0]
    # Pula 3s iniciais de cartela numerada ("Number 17") para abrir direto na gameplay!
    if re.match(r"^(number|#|item|\d+)", ct.strip(), flags=re.IGNORECASE) and (e - s) > 25:
        s += 3.0
    _log(log_cb, f"[RemotionCapítulo] Capítulo escolhido: '{ct}' ({s:.0f}s -> {min(e, s + 72.0):.0f}s)")
    return title, channel, s, min(e, s + 72.0), ct


def run_remotion_chapter_pipeline(
    config: dict[str, Any],
    work_dir: Path,
    custom_url: str = "",
    exclude_urls: set[str] | None = None,
    log_cb: LogCallback | None = None,
) -> tuple[Path, Path, NewsArticle, ScriptPackage]:
    """
    MODO REMOTION 60FPS POR CAPÍTULO (GTA VI / Gameranx / T5G / Tone Lab / Shark Tank):
    1. Escolhe 1 capítulo fechado (52–75s) do vídeo oficial no YouTube -> baixa APENAS aquele capítulo em 1080p HD.
    2. Adapta roteiro cronológico sincronizado com a transcrição exata daquele capítulo (100% coerência visual!).
    3. Gera narração humana via VoiceStudio (Gemini Flash TTS / ElevenLabs / OmniVoice / Edge-TTS).
    4. Renderiza em 1080x1920@60fps no Remotion `ViralShortPro` com legendas spring, callouts técnicos e logo do canal!
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    paths_dict = config.get("paths") or {}
    output_dir = Path(paths_dict["output_dir"]) if paths_dict.get("output_dir") else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    video_url = (custom_url or "").strip()
    if not video_url:
        cand = discover_youtube_candidate(config=config, mode="adaptador_yt", exclude_urls=exclude_urls, log_cb=log_cb)
        video_url = cand.url

    v_title, channel, start_s, end_s, ch_title = _pick_chapter_from_youtube(video_url, log_cb=log_cb)
    clip_path = download_video_hd(video_url, work_dir / "chapter_hd.mp4", section=f"*{start_s:.1f}-{end_s:.1f}", log_cb=log_cb)
    if not clip_path:
        raise RuntimeError(f"Não foi possível baixar o capítulo HD de {video_url}")
    actual_dur, _, _ = probe_video_info(clip_path)

    excerpt = ""
    try:
        cues = fetch_transcript_cues(video_url, work_dir, preferred_langs=("en", "pt", "es"), log_cb=log_cb)
        lines = [f"[{c.start - start_s:.0f}s] {c.text}" for c in cues if start_s - 1 <= c.start <= end_s + 1]
        excerpt = "\n".join(lines)[:4500]
    except Exception:
        excerpt = f"Cena real do capítulo '{ch_title}' de '{v_title}' ({channel})."

    lp = _language_pack(config)
    target_words = max(115, min(175, int(actual_dur * 2.5)))
    canal_nome = str(config.get("canal_nome") or config.get("nicho_nome") or "Vice Radar")
    canal_handle = str(config.get("canal_handle") or "@viceradar")
    accent = str((config.get("legenda") or {}).get("cor_ativa") or "#FF2ED1")

    prompt = f"""{lp['persona']}
Abaixo está a transcrição CRONOLÓGICA EXATA de UM ÚNICO CAPÍTULO ({actual_dur:.0f}s) do vídeo "{v_title}" ({channel}):

{excerpt}

Escreva uma narração em {lp['lang_name']} que acompanhe NA MESMA ORDEM EXATA o que está passando na tela durante esses {actual_dur:.0f} segundos!
REGRAS ESTRITAS:
- Extensão: entre {target_words - 15} e {target_words + 15} palavras (para casar com {actual_dur:.0f}s de vídeo!).
- ZERO saudações, traduzir 100% para o idioma pedido (sem misturar espanhol ou inglês solto), frases curtas de impacto, pergunta rápida no final.
- Responda APENAS com JSON:
  {{"roteiro": "...", "gancho_tela": "3 A 5 PALAVRAS EM CAIXA ALTA", "anotacao_1": "Frase técnica curta aos 10s", "anotacao_2": "Frase técnica curta aos 28s", "descricao_tiktok": "1 frase curta sem hashtags", "hashtags": ["#tag1", "#tag2", "#tag3", "#tag4", "#tag5", "#tag6"]}}"""

    _log(log_cb, "[RemotionCapítulo] Gerando roteiro 100% sincronizado com o capítulo via IA...")
    raw = generate_text_llm(prompt=prompt, config=config, expect_json=True, temperature=0.72, max_tokens=2048, timeout=90)
    data = _parse_json_response(raw)
    roteiro = _clean_script_text(str(data.get("roteiro") or ""))
    gancho = str(data.get("gancho_tela") or ch_title[:36]).strip().upper()[:46]
    descricao = str(data.get("descricao_tiktok") or v_title).strip()
    hashtags = _normalize_hashtags(data.get("hashtags"), config)

    voice_provider = str(config.get("provedor_voz") or "auto")
    voice_path, voice_dur, word_timings = synthesize_pro_voice(
        text=roteiro,
        work_dir=work_dir,
        config=config,
        provider=voice_provider,
        voice_style="masculino_energetico",
        log_cb=log_cb,
    )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"cap_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id
    final_dur = min(actual_dur, voice_dur + 0.6)

    rel_clip = stage_asset_for_remotion(clip_path, job_public, target_name="chapter_hd.mp4")
    rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
    bed_path = _generate_cinematic_bed(work_dir, niche_id=str(config.get("nicho_ativo") or "gta_vi"))
    rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
    sfx = stage_sfx_for_job(job_public)

    brand_dir = Path(paths_dict["branding_dir"]) if paths_dict.get("branding_dir") else (BASE_DIR / "assets" / "branding")
    logo_path = _pick_random_asset([brand_dir], (".png", ".jpg", ".webp"))
    rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name=f"logo{logo_path.suffix}") if logo_path else ""

    avatar_path = resolve_avatar_path(config, allow_default=False)
    rel_avatar = stage_asset_for_remotion(avatar_path, job_public, target_name=f"avatar{avatar_path.suffix}") if avatar_path else ""

    annotations = []
    if data.get("anotacao_1"):
        annotations.append({"startSec": 7.5, "endSec": 14.5, "badge": "DETALHE", "text": str(data["anotacao_1"])[:56]})
    if data.get("anotacao_2") and final_dur > 28:
        annotations.append({"startSec": 25.0, "endSec": 33.0, "badge": "SEGREDO", "text": str(data["anotacao_2"])[:56]})

    props = {
        "channelName": canal_nome,
        "channelHandle": canal_handle,
        "logoSrc": rel_logo,
        "accentColor": accent,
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
        "avatarSrc": rel_avatar,
        "captionYPercent": 79,
    }

    base_name = f"{stamp}_remotion60_cap_{slugify(ch_title)[:30]}"
    mp4_out = output_dir / f"{base_name}.mp4"
    txt_out = output_dir / f"{base_name}.txt"

    render_remotion_composition(
        composition_id="ViralShortPro",
        props=props,
        output_mp4=mp4_out,
        job_id=job_id,
        cleanup_job=True,
        log_cb=log_cb,
    )
    save_post_metadata_txt(
        txt_path=txt_out,
        title=f"{v_title} [{ch_title}]",
        source=f"Remotion 60fps Capítulo • {channel}",
        url=f"{video_url}#t={int(start_s)}",
        gancho_tela=gancho,
        descricao_tiktok=descricao,
        hashtags=hashtags,
        roteiro=roteiro,
    )

    article = NewsArticle(
        title=f"{v_title} — {ch_title}",
        url=f"{video_url}#t={int(start_s)}",
        source=f"Remotion Capítulo • {channel}",
        summary=descricao,
        full_text=excerpt[:1000],
    )
    script = ScriptPackage(
        roteiro=roteiro,
        gancho_tela=gancho,
        descricao_tiktok=descricao,
        hashtags=hashtags,
        word_count=len(roteiro.split()),
    )
    return mp4_out, txt_out, article, script


def run_remotion_tcg_pipeline(
    config: dict[str, Any],
    work_dir: Path,
    game_hint: str = "",
    progress_cb: Callable[[float, str], None] | None = None,
    log_cb: LogCallback | None = None,
) -> tuple[Path, Path, NewsArticle, ScriptPackage]:
    """
    MODO REMOTION 60FPS PACK OPENING TCG (Pokémon / Magic + Preços Reais + Avatar):
    1. Busca 5 cartas reais HD + preços de mercado via API gratuita (TCGdex Pokémon / Scryfall Magic).
    2. Gera áudio SINCRONIZADO CARTA POR CARTA (zero drift! Carta 5 vira no milissegundo exato da fala!).
    3. Monta flip 3D + brilho holo + placar lucro/prejuízo + Avatar reagindo no Remotion 60fps!
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    paths_dict = config.get("paths") or {}
    output_dir = Path(paths_dict["output_dir"]) if paths_dict.get("output_dir") else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    hint_low = f"{game_hint} {config.get('clube_foco', '')}".lower()
    use_pokemon = "poke" in hint_low or "poké" in hint_low

    if progress_cb:
        progress_cb(0.12, f"Buscando cartas HD ({'Pokémon' if use_pokemon else 'Magic'})...")
    _log(log_cb, f"[RemotionTCG] Buscando booster real ({'Pokémon TCG' if use_pokemon else 'Magic: The Gathering'})...")
    try:
        if use_pokemon:
            pack_title, pack_cost, raw_cards = fetch_pokemon_booster_pack(work_dir / "cards", num_cards=5)
        else:
            pack_title, pack_cost, raw_cards = fetch_magic_booster_pack(work_dir / "cards", num_cards=5)
    except Exception as exc:
        _log(log_cb, f"[RemotionTCG] Aviso na API primária ({exc}); usando Scryfall Magic como fallback confiável.")
        pack_title, pack_cost, raw_cards = fetch_magic_booster_pack(work_dir / "cards", num_cards=5)
        use_pokemon = False

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"tcg_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id

    staged_cards = []
    total_brl = 0.0
    for idx, c in enumerate(raw_cards):
        rel_img = stage_asset_for_remotion(Path(c["imagePath"]), job_public, target_name=f"card_{idx:02d}{Path(c['imagePath']).suffix}")
        total_brl += float(c["priceBrl"])
        staged_cards.append(
            {
                "name": c["name"],
                "setName": c["setName"],
                "rarity": c["rarity"],
                "imageSrc": rel_img,
                "priceUsd": c["priceUsd"],
                "priceBrl": c["priceBrl"],
                "isChase": c["isChase"],
            }
        )

    best_card = staged_cards[-1]
    profit = total_brl - pack_cost
    jogo_nome = "Pokémon" if use_pokemon else "Magic"

    # Roteiro dividido em blocos exatos: [Intro, Carta 1, Carta 2, ..., Carta Final + Resultado]
    beat_lines: list[str] = [
        f"Será que vale a pena abrir esse pacote de {jogo_nome} de {int(pack_cost)} reais ou deixar lacrado? Bora ver!"
    ]
    for idx, sc in enumerate(staged_cards):
        val_int = max(1, int(round(float(sc["priceBrl"]))))
        if idx == 0:
            beat_lines.append(f"Primeira carta: {sc['name']}, valendo {val_int} reais.")
        elif idx < len(staged_cards) - 1:
            beat_lines.append(f"Agora {sc['name']}, somando mais {val_int} reais no saldo.")
        else:
            final_line = (
                f"Deu um lucro absurdo de {int(round(profit))} reais! Você abriria ou deixava lacrado? Comenta aí!"
                if profit > 0
                else "Dessa vez deu prejuízo! Você arriscaria abrir? Comenta aí!"
            )
            beat_lines.append(f"Segura essa última carta: {sc['name']}, valendo incríveis {val_int} reais! {final_line}")

    roteiro = " ".join(beat_lines)

    if progress_cb:
        progress_cb(0.24, "Gerando voz sincronizada carta por carta...")
    voice_provider = str(config.get("provedor_voz") or "auto")
    voice_path, voice_dur, beat_spans, _ = synthesize_beat_synced_audio(
        beats=beat_lines,
        work_dir=work_dir,
        config=config,
        provider=voice_provider,
        voice_style="feminino_criadora_br",
        pause_sec=0.14,
        log_cb=log_cb,
    )

    # Aplica os tempos EXATOS (startSec e durationSec) em cada carta!
    intro_dur = max(1.8, beat_spans[0][1] + 0.08) if beat_spans else 2.4
    for idx, sc in enumerate(staged_cards):
        span_idx = idx + 1
        if span_idx < len(beat_spans):
            s_t, e_t = beat_spans[span_idx]
            next_start = beat_spans[span_idx + 1][0] if span_idx + 1 < len(beat_spans) else (voice_dur + 0.6)
            sc["startSec"] = round(s_t, 3)
            sc["durationSec"] = round(max(1.2, next_start - s_t), 3)

    rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
    bed_path = _generate_cinematic_bed(work_dir, niche_id="gta_vi")
    rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
    sfx = stage_sfx_for_job(job_public)

    brand_dir = Path(paths_dict["branding_dir"]) if paths_dict.get("branding_dir") else (BASE_DIR / "assets" / "branding")
    logo_path = _pick_random_asset([brand_dir], (".png", ".jpg", ".webp"))
    rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name=f"logo{logo_path.suffix}") if logo_path else ""

    avatar_path = resolve_avatar_path(config, allow_default=True)
    rel_avatar = ""
    rel_avatar_video = ""
    if avatar_path:
        rel_avatar = stage_asset_for_remotion(avatar_path, job_public, target_name=f"avatar{avatar_path.suffix}")
        try:
            animated = animate_talking_avatar(
                image_path=avatar_path,
                audio_path=voice_path,
                work_dir=work_dir / "avatar_anim",
                config=config,
                max_seconds=min(4.2, intro_dur),
                log_cb=log_cb,
            )
            if animated != avatar_path and animated.suffix.lower() in {".mp4", ".webm", ".mov"}:
                rel_avatar_video = stage_asset_for_remotion(animated, job_public, target_name=f"avatar_talking{animated.suffix}")
        except Exception as exc:
            _log(log_cb, f"[RemotionTCG] Aviso no animador de avatar ({exc}); mantendo foto estática.")

    canal_nome = str(config.get("canal_nome") or "Vice Radar")
    canal_handle = str(config.get("canal_handle") or "@viceradar")
    accent = "#FF2ED1" if use_pokemon else "#F59E0B"

    props = {
        "channelName": canal_nome,
        "channelHandle": canal_handle,
        "logoSrc": rel_logo,
        "accentColor": accent,
        "packTitle": pack_title,
        "packCost": pack_cost,
        "currencySymbol": "R$",
        "cards": staged_cards,
        "introDurationSec": round(intro_dur, 3),
        "totalDurationSec": round(voice_dur + 0.65, 2),
        "musicAudioSrc": rel_music,
        "sfxDingSrc": sfx["ding"],
        "sfxJackpotSrc": sfx["jackpot"],
        "narrationAudioSrc": rel_voice,
        "avatarSrc": rel_avatar,
        "avatarVideoSrc": rel_avatar_video,
        "ctaText": "COMENTA: ABRIRIA OU DEIXAVA LACRADO? 👇",
    }

    jogo_tag = "pokemon" if use_pokemon else "magic"
    base_name = f"{stamp}_remotion60_tcg_{jogo_tag}_{slugify(best_card['name'])[:22]}"
    mp4_out = output_dir / f"{base_name}.mp4"
    txt_out = output_dir / f"{base_name}.txt"

    render_remotion_composition(
        composition_id="TcgPackOpening",
        props=props,
        output_mp4=mp4_out,
        job_id=job_id,
        cleanup_job=True,
        progress_cb=progress_cb,
        log_cb=log_cb,
    )

    desc = f"Abrimos um {pack_title} e tiramos {best_card['name']} de R$ {best_card['priceBrl']:.2f}! Você abriria ou deixava lacrado?"
    hashtags = ["#TCG", "#PackOpening", "#PokemonTCG" if use_pokemon else "#MagicTheGathering", "#CartasRaras", "#NerdBR", "#Shorts"]
    save_post_metadata_txt(
        txt_path=txt_out,
        title=f"{pack_title} — Hit {best_card['name']}",
        source=f"Remotion 60fps TCG ({jogo_tag.upper()})",
        url=f"tcg://{jogo_tag}/{slugify(best_card['name'])}_{stamp}",
        gancho_tela=pack_title,
        descricao_tiktok=desc,
        hashtags=hashtags,
        roteiro=roteiro,
    )

    article = NewsArticle(
        title=f"{pack_title} — {best_card['name']} (R$ {best_card['priceBrl']:.2f})",
        url=f"tcg://{jogo_tag}/{slugify(best_card['name'])}_{stamp}",
        source=f"Remotion TCG • {jogo_tag.upper()}",
        summary=desc,
        full_text=roteiro,
    )
    script = ScriptPackage(
        roteiro=roteiro,
        gancho_tela=pack_title,
        descricao_tiktok=desc,
        hashtags=hashtags,
        word_count=len(roteiro.split()),
    )
    return mp4_out, txt_out, article, script


def _extract_reference_frames_b64(video_path: Path, out_dir: Path, num_frames: int = 5) -> tuple[list[str], list[Path]]:
    """Extrai `num_frames` quadros-chave ao longo do vídeo de exemplo para análise visual Gemini Vision."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dur, _, _ = probe_video_info(video_path)
    dur = max(2.0, float(dur or 15.0))
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    b64_list: list[str] = []
    paths: list[Path] = []
    for idx in range(num_frames):
        ts = dur * (0.12 + 0.76 * (idx / max(1, num_frames - 1)))
        frame_p = out_dir / f"ref_frame_{idx:02d}.jpg"
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-ss",
                    f"{ts:.2f}",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale='min(540,iw)':-2",
                    "-q:v",
                    "4",
                    str(frame_p),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if frame_p.exists():
                b64_list.append(base64.b64encode(frame_p.read_bytes()).decode("ascii"))
                paths.append(frame_p)
        except Exception:
            continue
    return b64_list, paths


def run_remotion_reference_clone_pipeline(
    config: dict[str, Any],
    work_dir: Path,
    source_ref: str = "",
    log_cb: LogCallback | None = None,
) -> tuple[Path, Path, NewsArticle, ScriptPackage]:
    """
    MODO CLONADOR DE FÓRMULA VIRAL (Subir Vídeo Exemplo .MP4 local OU Link YouTube/Shorts/TikTok):
    1. Carrega o vídeo de exemplo local ou baixa via yt-dlp.
    2. Analisa 5 quadros-chave + transcrição via Gemini Vision para decifrar o formato vencedor
       (Pack Pokémon, Pack Magic, Quiz Relâmpago ou Vídeo Narrado/Gameplay).
    3. Recria a NOSSA versão 100% original no Remotion 60fps/30fps com nossa logo, @handle,
       voz realista Gemini Flash TTS e nossa Apresentadora Virtual!
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    paths_dict = config.get("paths") or {}
    output_dir = Path(paths_dict["output_dir"]) if paths_dict.get("output_dir") else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    ref = (source_ref or "").strip().strip('"').strip("'")
    if not ref:
        raise RuntimeError(
            "Selecione um vídeo de exemplo (.mp4) clicando em '📂 Subir Vídeo' ou cole um link do YouTube/Shorts/TikTok!"
        )

    local_candidate = Path(ref)
    is_local = local_candidate.exists() and local_candidate.is_file()
    transcript_excerpt = ""

    if is_local:
        _log(log_cb, f"[ClonarExemplo] Usando vídeo local enviado: {local_candidate.name}")
        ref_video = work_dir / f"ref_local{local_candidate.suffix.lower() or '.mp4'}"
        shutil.copy2(local_candidate, ref_video)
        ref_label = local_candidate.stem
        ref_url = f"local://{local_candidate.name}"
    else:
        _log(log_cb, f"[ClonarExemplo] Baixando vídeo de exemplo da URL: {ref}")
        dl = download_video_hd(ref, work_dir / "ref_download.mp4", section="*0-75", log_cb=log_cb)
        if not dl or not dl.exists():
            raise RuntimeError(f"Não foi possível baixar o vídeo de exemplo: {ref}")
        ref_video = dl
        ref_label = slugify(ref)[:32]
        ref_url = ref
        try:
            cues = fetch_transcript_cues(ref, work_dir, preferred_langs=("pt", "en", "es"), log_cb=log_cb)
            transcript_excerpt = " ".join(c.text for c in cues)[:2400]
        except Exception:
            transcript_excerpt = ""

    actual_dur, _, _ = probe_video_info(ref_video)
    actual_dur = max(8.0, min(68.0, float(actual_dur or 30.0)))
    frames_b64, frame_paths = _extract_reference_frames_b64(ref_video, work_dir / "ref_frames", num_frames=5)
    _log(log_cb, f"[ClonarExemplo] {len(frames_b64)} quadros-chave extraídos ({actual_dur:.1f}s). Analisando fórmula viral com IA...")

    lp = _language_pack(config)
    target_words = max(40, min(155, int(actual_dur * 2.4)))
    prompt = f"""Você é diretor criativo de Shorts virais de altíssima retenção.
Analise os quadros (e transcrição opcional) deste VÍDEO DE EXEMPLO de {actual_dur:.0f} segundos e crie a NOSSA VERSÃO 100% ORIGINAL em {lp['lang_name']} com a mesma fórmula viral, ritmo e apelo visual!

Transcrição/Referência (se disponível):
{transcript_excerpt or '(Analise diretamente pelos quadros da imagem!)'}

Classifique o formato principal em `formato`:
- "tcg_pokemon" se o vídeo for abertura de pacote / cartas de Pokémon;
- "tcg_magic" se o vídeo for abertura de pacote / cartas de Magic: The Gathering ou TCG fantasy;
- "quiz" se o vídeo for quiz rápido / escolha entre 4 opções / pergunta interativa;
- "gameplay_narrado" para qualquer outro vídeo (GTA, games, curiosidades, música, cortes, react, etc.).

Responda APENAS com JSON válido:
{{
  "formato": "tcg_pokemon|tcg_magic|quiz|gameplay_narrado",
  "titulo_curto": "Título curto do vídeo (até 50 chars)",
  "gancho_tela": "3 A 5 PALAVRAS DE IMPACTO EM CAIXA ALTA",
  "roteiro": "Narração 100% original em {lp['lang_name']} com cerca de {target_words} palavras, natural, empolgante e com pergunta no final",
  "anotacao_1": "Frase curta de destaque na tela",
  "anotacao_2": "Segunda frase curta de destaque",
  "quiz_pergunta": "Se formato=quiz, pergunta curta de impacto (ex: QUAL POKÉMON É MAIS RARO?)",
  "quiz_opcoes": ["Opção A", "Opção B", "Opção C", "Opção D"],
  "quiz_correta_idx": 0,
  "descricao_tiktok": "1 frase curta sem hashtags",
  "hashtags": ["#Shorts", "#Viral", "#Games", "#Curiosidades", "#Brasil", "#FYP"]
}}"""

    if is_gemini_active(config) and frames_b64:
        api_key = str(config.get("gemini_api_key") or "").strip() or load_gemini_api_key()
        model = str(config.get("gemini_modelo") or DEFAULT_GEMINI_MODEL).strip()
        raw = _call_gemini_rest(
            prompt=prompt,
            model=model,
            api_key=api_key,
            images_b64=frames_b64,
            expect_json=True,
            temperature=0.65,
            max_tokens=4096,
            timeout=65,
        )
    else:
        raw = generate_text_llm(prompt=prompt, config=config, expect_json=True, temperature=0.7, max_tokens=2048, timeout=90)

    data = _parse_json_response(raw)
    formato = str(data.get("formato") or "gameplay_narrado").strip().lower()
    _log(log_cb, f"[ClonarExemplo] Fórmula detectada pela IA: '{formato}' -> gerando a NOSSA versão 60fps/HD!")

    # 1) Se o exemplo for Pack Opening Pokémon ou Magic -> usa nosso motor TCG oficial HD + nossa apresentadora!
    if formato in ("tcg_pokemon", "tcg_magic"):
        hint = "pokemon" if formato == "tcg_pokemon" else "magic"
        return run_remotion_tcg_pipeline(config=config, work_dir=work_dir, game_hint=hint, log_cb=log_cb)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    canal_nome = str(config.get("canal_nome") or config.get("nicho_nome") or "Vice Radar")
    canal_handle = str(config.get("canal_handle") or "@viceradar")
    accent = str((config.get("legenda") or {}).get("cor_ativa") or "#FF2ED1")
    roteiro = _clean_script_text(str(data.get("roteiro") or f"Olha só esse detalhe insano que quase ninguém reparou! O que você achou? Comenta aí!"))
    gancho = str(data.get("gancho_tela") or data.get("titulo_curto") or "VOCÊ VIU ISSO?").strip().upper()[:46]
    descricao = str(data.get("descricao_tiktok") or gancho).strip()
    hashtags = _normalize_hashtags(data.get("hashtags"), config)

    # 2) Se o exemplo for Quiz Relâmpago -> renderiza nossa versão 60fps no ViralQuizFast com nossa Apresentadora!
    if formato == "quiz":
        job_id = f"quiz_{stamp}"
        job_public = REMOTION_PUBLIC_JOBS / job_id
        voice_path, voice_dur, _ = synthesize_pro_voice(
            text=roteiro,
            work_dir=work_dir,
            config=config,
            provider=str(config.get("provedor_voz") or "auto"),
            voice_style="feminino_criadora_br",
            log_cb=log_cb,
        )
        rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
        bed_path = _generate_cinematic_bed(work_dir, niche_id="gta_vi")
        rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
        sfx = stage_sfx_for_job(job_public)
        brand_dir = Path(paths_dict["branding_dir"]) if paths_dict.get("branding_dir") else (BASE_DIR / "assets" / "branding")
        logo_path = _pick_random_asset([brand_dir], (".png", ".jpg", ".webp"))
        rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name=f"logo{logo_path.suffix}") if logo_path else ""

        opcoes_txt = [str(x)[:28] for x in (data.get("quiz_opcoes") or ["Opção A", "Opção B", "Opção C", "Opção D"])][:4]
        while len(opcoes_txt) < 4:
            opcoes_txt.append(f"Opção {chr(65 + len(opcoes_txt))}")
        correta_idx = int(data.get("quiz_correta_idx") or 0) % 4
        # Usa quadros do vídeo (ou cartas TCG) como imagens dos 4 cards do quiz
        labels_abcd = ["A", "B", "C", "D"]
        quiz_opts = []
        for i in range(4):
            img_src_local = frame_paths[i % len(frame_paths)] if frame_paths else (BASE_DIR / "assets" / "avatars" / "nerd_girl_avatar.png")
            rel_opt = stage_asset_for_remotion(img_src_local, job_public, target_name=f"opt_{i}{img_src_local.suffix}")
            quiz_opts.append(
                {
                    "label": labels_abcd[i],
                    "title": opcoes_txt[i],
                    "imageSrc": rel_opt,
                    "isCorrect": i == correta_idx,
                }
            )
        countdown_s = max(5.0, min(11.0, round(voice_dur - 3.0, 1)))
        props = {
            "channelName": canal_nome,
            "channelHandle": canal_handle,
            "logoSrc": rel_logo,
            "accentColor": accent,
            "question": str(data.get("quiz_pergunta") or gancho)[:64],
            "options": quiz_opts,
            "countdownSec": countdown_s,
            "revealDurationSec": 3.2,
            "answerExplanation": f"Resposta certa: {labels_abcd[correta_idx]} — {opcoes_txt[correta_idx]}!",
            "narrationAudioSrc": rel_voice,
            "musicAudioSrc": rel_music,
            "sfxDingSrc": sfx["jackpot"],
        }
        base_name = f"{stamp}_clone_quiz_{slugify(ref_label)[:22]}"
        mp4_out = output_dir / f"{base_name}.mp4"
        txt_out = output_dir / f"{base_name}.txt"
        render_remotion_composition("ViralQuizFast", props, mp4_out, job_id=job_id, cleanup_job=True, log_cb=log_cb)
    else:
        # 3) Versão Nossa (Gameplay / Curiosidade / Análise / Corte) no ViralShortPro com nossa marca + avatar + voz!
        job_id = f"clone_{stamp}"
        job_public = REMOTION_PUBLIC_JOBS / job_id
        avatar_path = resolve_avatar_path(config, allow_default=False)
        v_style = "feminino_criadora_br" if avatar_path else "masculino_energetico"
        voice_path, voice_dur, word_timings = synthesize_pro_voice(
            text=roteiro,
            work_dir=work_dir,
            config=config,
            provider=str(config.get("provedor_voz") or "auto"),
            voice_style=v_style,
            log_cb=log_cb,
        )
        final_dur = min(actual_dur, max(10.0, voice_dur + 0.6))
        rel_clip = stage_asset_for_remotion(ref_video, job_public, target_name=f"ref_clip{ref_video.suffix or '.mp4'}")
        rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
        bed_path = _generate_cinematic_bed(work_dir, niche_id=str(config.get("nicho_ativo") or "gta_vi"))
        rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
        sfx = stage_sfx_for_job(job_public)
        brand_dir = Path(paths_dict["branding_dir"]) if paths_dict.get("branding_dir") else (BASE_DIR / "assets" / "branding")
        logo_path = _pick_random_asset([brand_dir], (".png", ".jpg", ".webp"))
        rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name=f"logo{logo_path.suffix}") if logo_path else ""
        rel_avatar = stage_asset_for_remotion(avatar_path, job_public, target_name=f"avatar{avatar_path.suffix}") if avatar_path else ""

        annotations = []
        if data.get("anotacao_1"):
            annotations.append({"startSec": 4.5, "endSec": min(11.0, final_dur - 1), "badge": "DETALHE", "text": str(data["anotacao_1"])[:54]})
        if data.get("anotacao_2") and final_dur > 18:
            annotations.append({"startSec": 13.0, "endSec": min(20.0, final_dur - 1), "badge": "SEGREDO", "text": str(data["anotacao_2"])[:54]})

        props = {
            "channelName": canal_nome,
            "channelHandle": canal_handle,
            "logoSrc": rel_logo,
            "accentColor": accent,
            "hookTitle": gancho,
            "hookDurationSec": 3.8,
            "durationSec": round(final_dur, 2),
            "fps": 30,
            "layout": "framed_1x1",
            "segments": [{"src": rel_clip, "durationSec": round(final_dur, 2), "startFromSec": 0, "zoom": 1.06}],
            "narrationAudioSrc": rel_voice,
            "musicAudioSrc": rel_music,
            "musicVolume": 0.14,
            "sfxWhooshSrc": sfx["whoosh"],
            "words": [{"text": w.text, "start": w.start, "end": w.end} for w in word_timings],
            "annotations": annotations,
            "avatarSrc": rel_avatar,
            "captionYPercent": 79,
        }
        base_name = f"{stamp}_clone_nosso_{slugify(ref_label)[:24]}"
        mp4_out = output_dir / f"{base_name}.mp4"
        txt_out = output_dir / f"{base_name}.txt"
        render_remotion_composition("ViralShortPro", props, mp4_out, job_id=job_id, cleanup_job=True, log_cb=log_cb)

    save_post_metadata_txt(
        txt_path=txt_out,
        title=str(data.get("titulo_curto") or ref_label),
        source=f"Clonador de Exemplo ({formato})",
        url=ref_url,
        gancho_tela=gancho,
        descricao_tiktok=descricao,
        hashtags=hashtags,
        roteiro=roteiro,
    )
    article = NewsArticle(
        title=str(data.get("titulo_curto") or ref_label),
        url=ref_url,
        source=f"Clonador Viral ({formato})",
        summary=descricao,
        full_text=roteiro,
    )
    script = ScriptPackage(
        roteiro=roteiro,
        gancho_tela=gancho,
        descricao_tiktok=descricao,
        hashtags=hashtags,
        word_count=len(roteiro.split()),
    )
    return mp4_out, txt_out, article, script
