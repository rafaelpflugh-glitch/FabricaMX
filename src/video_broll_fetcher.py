"""Coletor de B-Roll em Vídeo Real (9:16 Tela Cheia • Anti-Content ID, Frescura <=24m & Auditoria Vision) — V1.0.

Regras V1.0 de Produção:
1. Frescura obrigatória:
   Aceita no `yt-dlp` APENAS vídeos publicados nos últimos 24 meses (`upload_date >= hoje - 730 dias`).
2. Bloqueio estrito de contexto errado e TV/debate:
   - Rejeita programas de TV / mesas redondas / debates / podcasts / resumos (`FOX Sports`, `TUDN`,
     `ESPN Deportes`, `Fútbol Picante`, `La Última Palabra`, `debate`, `podcast`, `resumen`, etc.).
   - Bloqueia `Selección Mexicana`, `El Tri`, `Mundial`, `Copa América`, `Nations League`, `Team USA`
     quando o preset for de clube (via `club_profile`).
3. Diversidade obrigatória:
   - Múltiplos vídeos-fonte distintos, máximo 2 clipes por fonte com >= 15s de espaçamento,
     cortando 5s iniciais e 5s finais e 12% inferiores anti-tarja.
4. Auditoria Visual de Cenas via Gemini 2.5 Flash Vision (Contact Sheet de Keyframes):
   - Extrai 1 frame do meio de cada clipe candidato (3–4s), monta 1 contact sheet numerado e envia
     em 1 ÚNICA chamada ao `gemini-3-flash-preview` com o perfil do clube (`club_profiles.json`).
   - REJEITA tela preta com texto/carta corrida, banner/tarja gigante de TV, camisa/estádio de outro
     time ou seleção (ex.: verde do México), close aleatório sem contexto (ônibus, parede, segurança/staff).
   - CLASSIFICA cada clipe aprovado em: `training`, `fans`, `stadium`, `press_or_arrival`.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src import BASE_DIR, normalize_text, slugify
from src.cancel_control import (
    CancellationToken,
    JobCancelledError,
    check_cancelled,
    run_cancellable_subprocess,
)
from src.llm_client import GEMINI_VISION_MODELS, call_gemini_vision, load_gemini_api_key

YUNET_MODEL_PATH = BASE_DIR / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
BROLL_CACHE_ROOT = BASE_DIR / "assets" / "cache" / "broll"
SPORTS_OUTPUT_ROOT_REF = BASE_DIR / "output" / "sports_viral"

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float, str], None]

MAX_BROLL_AGE_DAYS = 730  # 24 meses estritos!
MEDIA_COOLDOWN_DAYS = 0
MEDIA_COOLDOWN_VIDEOS = 2
LRU_OFFSET_ROTATION_SEC = (0.0, 0.5, 1.0)
VALID_SCENE_CATEGORIES = ("training", "fans", "stadium", "press_or_arrival")

# Âncoras esportivas obrigatórias para buscas contextuais de adversário/estádio (evita falsos positivos domésticos!)
SPORTS_CONTEXT_REQUIRED_TOKENS = (
    "futbol", "soccer", "estadio", "stadium", "cancha", "aficion", "hinchada",
    "tribuna", "porra", "barra", "liga", "partido", "equipo", "club", "gol",
    "entrenamiento", "balon", "campo", "arena", "basketball", "nba", "nfl",
    "football", "fans", "crowd", "pitch", "match", "vs", "torneo", "copa",
)

# Termos não-esportivos bloqueados (pintura de parede azul, DIY, casa, parque, roda-gigante, árvores/fachadas aleatórias)
NON_SPORTS_NOISE_TOKENS = (
    "pintando", "pintura", "pared", "pintar", "brocha", "rodillo", "decoracion",
    "remodelacion", "construccion", "albanil", "receta", "cocina", "tutorial de",
    "maquillaje", "makeup", "manualidades", "diy", "house tour", "painting a wall",
    "home improvement", "interior design", "unboxing", "vlog familiar", "broma",
    "ferris wheel", "rueda de la fortuna", "amusement park", "city tour", "park walk",
)

# Sinais em `visionReason` / título de cenas aleatórias sem contexto de jogo (árvores, palmeiras, fachadas, arquivo P&B, telas vazias, videoclipes)
SCENIC_NON_MATCH_TOKENS = (
    "ferris wheel",
    "rueda de la fortuna",
    "palm tree",
    "palm trees",
    "palmera",
    "trees outside",
    "flags flying outside",
    "building facade",
    "exterior facade",
    "parking lot",
    "empty street",
    "street view",
    "scenic trees",
    "black and white",
    "black-and-white",
    "monochrome",
    "archival",
    "vintage",
    "restaurant",
    "restaurante",
    "antes y despues",
    "empty graphic",
    "blank blue",
    "solid blue",
    "transition card",
    "logo screen",
    "music video",
    "videoclip",
    "corrido",
    "rapper",
    "green smoke",
    "red smoke",
)

# Palavras de tom emocional SÉRIO / LUTO / DERROTA / LESÃO / CRISE em um beat
SERIOUS_OR_MOURNING_BEAT_TOKENS = (
    "perder a su padre",
    "perdida de su padre",
    "perdio a su padre",
    "fallecio",
    "fallecimiento",
    "murio",
    "muerte",
    "luto",
    "tragedia",
    "tragico",
    "enfermedad",
    "cancer",
    "derrota",
    "derrotas",
    "derrotado",
    "perdio",
    "perdieron",
    "perder",
    "quedo fuera",
    "quedaron fuera",
    "tropiezo",
    "tropiezos",
    "frustracion",
    "frustraciones",
    "cayo",
    "cayeron",
    "eliminacion",
    "eliminado",
    "eliminados",
    "lesion",
    "lesionado",
    "lesiones",
    "fractura",
    "cirugia",
    "operacion",
    "duro golpe",
    "momento duro",
    "ano duro",
    "triste",
    "tristeza",
    "dolor",
    "doloroso",
    "crisis",
    "despedido",
    "fracaso",
    "adios doloroso",
    "retiro",
    "golpe animico",
    "lost his father",
    "passed away",
    "mourning",
    "tragedy",
    "devastating",
    "heartbreak",
    "heartbreaking",
    "defeat",
    "eliminated",
    "knocked out",
    "injury",
    "injured",
    "surgery",
    "torn acl",
    "sad news",
)

# Sinais de clipe FESTIVO / COMEMORAÇÃO / TORCIDA PULANDO / JOGADORES RINDO (proibido em beats sérios/luto/derrota!)
FESTIVE_CELEBRATION_CLIP_TOKENS = (
    "celebrat",
    "celebrac",
    "festej",
    "fiesta",
    "trophy",
    "trofeo",
    "confetti",
    "champagne",
    "cheering",
    "jumping",
    "saltando",
    "banderazo",
    "laughing",
    "smiling",
    "riendo",
    "sonriendo",
    "carnaval",
    "angel turned blue",
    "bicampeon",
    "tricampeon",
    "campeon",
    "victory",
    "triunfo",
    "alegria",
    "cantando",
    "feliz",
    "parade",
    "street celebration",
    "party",
)


def is_serious_or_mourning_beat(beat_text: str) -> bool:
    """Detecta se o texto de um beat tem tom sério, derrota, lesão, crise ou luto (proibindo cenas de festa/comemoração)."""
    norm = normalize_text(beat_text or "")
    if not norm:
        return False
    for tok in SERIOUS_OR_MOURNING_BEAT_TOKENS:
        if " " in tok:
            if tok in norm:
                return True
        else:
            if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", norm):
                return True
    return False


def is_festive_celebration_clip(clip: dict[str, Any] | None) -> bool:
    """Detecta se um clipe/foto retrata festa, comemoração, troféu, torcida pulando ou jogadores rindo."""
    if not isinstance(clip, dict):
        return False
    explicit_tone = str(clip.get("emotionalTone") or "").strip().lower()
    if explicit_tone == "festive":
        return True
    if explicit_tone == "sober":
        return False
    cat = str(clip.get("sceneCategory") or "").strip().lower()
    blob = normalize_text(
        f"{clip.get('sourceTitle') or ''} {clip.get('visionReason') or ''} {clip.get('contextLabel') or ''}"
    )
    if any(ft in blob for ft in FESTIVE_CELEBRATION_CLIP_TOKENS):
        return True
    # Clipes da categoria `fans` quase sempre são torcida cantando/pulando/festejando
    if cat == "fans":
        return True
    return False


def is_scenic_non_match_clip(clip_or_data: dict[str, Any]) -> bool:
    """Detecta falsos positivos de cache/Vision: árvores, palmeiras, roda-gigante, fachadas ou bandeiras aleatórias sem jogo."""
    blob = normalize_text(
        f"{clip_or_data.get('sourceTitle') or ''} {clip_or_data.get('visionReason') or ''}"
    )
    return any(tok in blob for tok in SCENIC_NON_MATCH_TOKENS)

# Termos PROIBIDOS em títulos (anti-Content ID + anti-programas de TV/comentaristas/podcasts)
FORBIDDEN_VIDEO_TITLE_PATTERNS = (
    # Jogos / highlights / Content ID
    "resumen",
    "highlights",
    "full game",
    "full match",
    "partido completo",
    "goles y resumen",
    "todos los goles",
    "mejores jugadas",
    "best plays",
    "game recap",
    # Programas de TV / mesas redondas / comentaristas / opinião
    "fox sports",
    "fox one",
    "tudn",
    "espn deportes",
    "futbol picante",
    "la ultima palabra",
    "linea de 4",
    "sportscenter",
    "first take",
    "undisputed",
    "get up",
    "debate",
    "analisis",
    "opinion",
    "en vivo",
    "live stream",
    "live:",
    "minuto a minuto",
    "transmision",
    "podcast",
    "reaccion",
    "reaction",
    "programa completo",
    "mesa redonda",
    "noticias hoy",
    "ultimas noticias",
    "rumores",
    "bombshell",
    "fichajes hoy",
    # Videogames / Shorts / Shows musicais, videoclipes, rap & arquivo histórico
    "fifa 2",
    "ea fc",
    "efootball",
    "nba 2k",
    "madden",
    "gameplay",
    "tiktok",
    "#shorts",
    "shorts",
    "banda ms",
    "concierto",
    "concert",
    "espectaculo de medio tiempo",
    "show de medio tiempo",
    "halftime show",
    "fieston",
    "escenario",
    "corrido",
    "videoclip",
    "video oficial",
    "official video",
    "music video",
    "rap de",
    "cancion de",
    "letra",
    "lyrics",
    "antes y despues",
    "archivo historico",
    # Visitas sociais / caridade / autógrafos fora de clima esportivo
    "maquina con causa",
    "machine with a cause",
    "visitan la noria",
    "visitan coapa",
    "visita social",
    "fundacion",
    "meet and greet",
    "firma de autografos",
)

# Canais de programas de debate / TV esportiva bloqueados
FORBIDDEN_CHANNEL_TOKENS = (
    "fox sports",
    "fox one",
    "fox deportes",
    "tudn",
    "espn deportes",
    "espn mexico",
    "espn fans",
    "espn",
    "liga bbva mx",
    "azteca deportes",
    "telemundo deportes",
    "claro sports",
    "marca claro",
    "futbol picante",
    "record",
    "mediotiempo",
    "diario as",
    "bolavip",
    "el futbolero",
    "w deportes",
    "rg la deportiva",
    "multimedios",
    "first take",
    "undisputed",
    "la ultima palabra",
)

# Termos de seleções nacionais bloqueados quando o preset é de CLUBE!
NATIONAL_TEAM_BLOCK_TOKENS = (
    "seleccion mexicana",
    "el tri",
    "tricolor",
    "mundial",
    "copa america",
    "nations league",
    "copa oro",
    "gold cup",
    "world cup",
    "team usa",
    "olympics",
    "juegos olimpicos",
    "fiba",
    "seleccion nacional",
    "seleccion de mexico",
)

# Termos de futebol/esporte feminino e categorias de base bloqueados em pautas masculinas profissionais!
WOMEN_AND_YOUTH_BLOCK_TOKENS = (
    "femenil",
    "femenino",
    "femenina",
    "women",
    "wnba",
    "sub-17",
    "sub 17",
    "sub-19",
    "sub 19",
    "sub-20",
    "sub 20",
    "sub-23",
    "sub 23",
    "u17",
    "u19",
    "u20",
    "u23",
    "juvenil",
    "fuerzas basicas",
    "cantera",
    "infantil",
    "kids",
    "rayadas",
    "amazonas",
)

WOMENS_ARTICLE_SIGNAL_TOKENS = (
    "femenil",
    "femenino",
    "femenina",
    "women",
    "wnba",
    "jugadora",
    "jugadoras",
)


def _is_womens_sports_article(article: dict[str, Any] | None) -> bool:
    """Detecta se a pauta atual trata explicitamente do time feminino."""
    if not article:
        return False
    blob = normalize_text(
        f"{article.get('title') or ''} {article.get('summary') or ''} {str(article.get('full_text') or '')[:450]}"
    )
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", blob)
        for tok in WOMENS_ARTICLE_SIGNAL_TOKENS
    )

# Padrão de placar de jogo no título (ex: "América 2-1 Chivas")
SCORE_IN_TITLE_RE = re.compile(r"\b\d{1,3}\s*[-–]\s*\d{1,3}\b")

# Palavras-sinal de bastidor puro (recebem bônus de prioridade na seleção!)
PURE_BACKSTAGE_TOKENS = (
    "entrenamiento",
    "llegada",
    "conferencia",
    "prensa",
    "aficion",
    "estadio",
    "vestidor",
    "calentamiento",
    "cancha",
    "coapa",
    "azteca",
    "tribuna",
    "porra",
    "monumental",
    "kaoz",
    "recibimiento",
    "practice",
    "shootaround",
    "warmups",
    "locker room",
    "press conference",
    "arena",
    "arrival",
    "fans",
    "crowd",
    "tunnel",
)

# Clubes homônimos / ruído internacional que nunca devem ser confundidos com Club América (MX)
WRONG_CLUB_TOKENS = (
    "america-pe",
    "america pe",
    "america mg",
    "america-mg",
    "america mineiro",
    "america de cali",
    "america cali",
    "america rn",
    "america-rn",
    "palmeiras",
    "corinthians",
    "flamengo",
    "manchester",
    "bon jovi",
    "concert",
    "bootleg",
)


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _ytdlp_base_cmd() -> list[str]:
    return [sys.executable, "-m", "yt_dlp"]


def _cutoff_date_24m() -> datetime:
    return datetime.now() - timedelta(days=MAX_BROLL_AGE_DAYS)


def _parse_upload_date(raw: str) -> datetime | None:
    s = re.sub(r"[^0-9]", "", str(raw or ""))
    if len(s) != 8:
        return None
    try:
        return datetime.strptime(s, "%Y%m%d")
    except Exception:
        return None


def build_safe_broll_queries(
    preset_cfg: dict[str, Any],
    article: dict[str, Any],
    script_broll_queries: list[str] | None = None,
    club_profile: dict[str, Any] | None = None,
) -> list[str]:
    """
    Constrói ~11 queries puras de bastidor cobrindo as 4 categorias (`fans`, `training`, `stadium`, `press_or_arrival`),
    incorporando as queries específicas de arquibancada/torcida do `club_profiles.json` e ano recente.
    """
    preset_id = str(preset_cfg.get("id") or "")
    lang = str(preset_cfg.get("lang") or "es-MX").lower()
    title = str(article.get("title") or "")
    title_norm = normalize_text(title)
    yr = datetime.now().year
    prev_yr = yr - 1

    is_club = bool((club_profile or {}).get("is_club", True))
    extra_forbidden = [normalize_text(k) for k in ((club_profile or {}).get("forbidden_broll_keywords") or []) if k]

    def _query_is_safe(q: str) -> bool:
        qn = normalize_text(q)
        if len(q.strip()) < 8:
            return False
        if any(bad in qn for bad in FORBIDDEN_VIDEO_TITLE_PATTERNS):
            return False
        if is_club and any(nt in qn for nt in NATIONAL_TEAM_BLOCK_TOKENS):
            return False
        if extra_forbidden and any(fb in qn for fb in extra_forbidden):
            return False
        return True

    queries: list[str] = []

    # 1) Queries específicas da torcida/arquibancada vindas do club_profiles.json (prioridade para categoria `fans`!)
    fan_queries = list(((club_profile or {}).get("fanbase") or {}).get("fan_broll_queries") or [])
    for fq in fan_queries[:3]:
        if _query_is_safe(fq):
            queries.append(f"{fq.strip()} {yr}")

    # 2) Queries sugeridas pelo roteirista filtradas contra TV/debate/seleção
    for q in script_broll_queries or []:
        if _query_is_safe(q):
            queries.append(q.strip())

    # 3) Banco balanceado das 4 categorias com âncora de ano recente para maximizar frescura <= 24 meses
    if preset_id == "ligamx_america":
        defaults = [
            f"Club America entrenamiento Coapa {yr}",
            f"Club America entrenamiento Coapa {prev_yr}",
            f"Club America calentamiento cancha estadio {yr}",
            f"aficion Club America Estadio Ciudad de los Deportes cantando {yr}",
            f"La Monumental Club America tribuna banderas {prev_yr}",
            f"Andre Jardine conferencia de prensa Club America {yr}",
            f"Club America vestidor celebracion Coapa {prev_yr}",
            f"Club America jugadores salida tunel estadio {yr}",
            f"Club America Estadio Azteca aficion recibimiento {prev_yr}",
            f"Club America llegada estadio jugadores {yr}",
        ]
    elif preset_id in ("ligamx_chivas", "ligamx_cruzazul", "ligamx_chivas_cruzazul"):
        if preset_id == "ligamx_cruzazul" or (preset_id == "ligamx_chivas_cruzazul" and ("cruz azul" in title_norm or (club_profile or {}).get("id") == "cruz_azul")):
            defaults = [
                f"Cruz Azul entrenamiento La Noria {yr}",
                f"Cruz Azul entrenamiento La Noria {prev_yr}",
                f"aficion Cruz Azul Sangre Azul tribuna estadio {yr}",
                f"Cruz Azul calentamiento cancha estadio {prev_yr}",
                f"Cruz Azul conferencia de prensa director tecnico {yr}",
                f"Cruz Azul vestidor jugadores La Noria {prev_yr}",
                f"Cruz Azul salida tunel cancha estadio {yr}",
            ]
        else:
            defaults = [
                f"Chivas entrenamiento Verde Valle {yr}",
                f"Chivas entrenamiento Verde Valle {prev_yr}",
                f"aficion Chivas Estadio Akron recibimiento cantando {yr}",
                f"Chivas calentamiento cancha Estadio Akron {prev_yr}",
                f"Chivas conferencia de prensa Guadalajara {yr}",
                f"Chivas vestidor jugadores Guadalajara {prev_yr}",
                f"Chivas salida tunel cancha Estadio Akron {yr}",
            ]
    elif lang.startswith("en"):
        if preset_id == "nfl_cowboys" or (club_profile or {}).get("id") == "dallas_cowboys" or (
            preset_id == "nfl_nba_drama" and any(t in title_norm for t in ("cowboys", "nfl", "eagles", "chiefs", "prescott"))
        ):
            defaults = [
                f"Dallas Cowboys practice training camp field {yr}",
                f"Dallas Cowboys fans AT&T Stadium crowd atmosphere {yr}",
                f"Dallas Cowboys warmups field stadium {prev_yr}",
                f"Dallas Cowboys press conference head coach {yr}",
                f"Dallas Cowboys tunnel entrance AT&T Stadium {prev_yr}",
                f"Dallas Cowboys stadium crowd fans night atmosphere {yr}",
                f"Dallas Cowboys locker room practice Frisco {prev_yr}",
            ]
        else:
            defaults = [
                f"Los Angeles Lakers practice shootaround {yr}",
                f"Lakers fans Crypto.com Arena crowd atmosphere {yr}",
                f"Lakers pregame warmups court arena {prev_yr}",
                f"JJ Redick postgame press conference Lakers {yr}",
                f"LeBron James postgame locker room interview Lakers {yr}",
                f"Los Angeles Lakers tunnel arrival Crypto Arena {prev_yr}",
                f"Lakers training facility practice El Segundo {prev_yr}",
            ]
    else:
        topic = str((club_profile or {}).get("club_name") or preset_cfg.get("focus") or "Club America").strip()
        defaults = (
            [
                f"{topic} practice training {yr}",
                f"{topic} fans crowd stadium atmosphere {yr}",
                f"{topic} warmups field court {prev_yr}",
                f"{topic} press conference coach {yr}",
                f"{topic} arrival tunnel stadium {prev_yr}",
                f"{topic} locker room behind the scenes {prev_yr}",
            ]
            if lang.startswith("en")
            else [
                f"{topic} entrenamiento cancha {yr}",
                f"{topic} aficion estadio cantando {yr}",
                f"{topic} calentamiento estadio {prev_yr}",
                f"{topic} conferencia de prensa {yr}",
                f"{topic} salida tunel estadio {prev_yr}",
                f"{topic} vestidor jugadores {prev_yr}",
            ]
        )

    seen_norm = {normalize_text(x) for x in queries}
    for d in defaults:
        dn = normalize_text(d)
        if dn not in seen_norm and _query_is_safe(d):
            queries.append(d)
            seen_norm.add(dn)

    return queries[:12]


def _extract_required_anchors(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
) -> list[str]:
    """Extrai palavras-âncora obrigatórias para garantir que todo vídeo B-Roll seja 100% do clube/liga alvo."""
    anchors: list[str] = []
    if club_profile:
        for t in (club_profile.get("match_tokens") or []) + (club_profile.get("nicknames") or []):
            nt = normalize_text(str(t))
            if len(nt) >= 3 and nt not in anchors:
                anchors.append(nt)
        cn = normalize_text(str(club_profile.get("club_name") or ""))
        if len(cn) >= 3 and cn not in anchors:
            anchors.append(cn)

    pid = str(preset_cfg.get("id") or "")
    if pid == "ligamx_america":
        extra = ["club america", "america", "aguilas", "coapa", "azteca", "jardine", "banos", "henry martin", "malagon", "fidalgo", "azulcrema", "monumental"]
    elif pid == "ligamx_chivas":
        extra = ["chivas", "guadalajara", "rebano", "akron", "verde valle", "chivahermanos"]
    elif pid == "ligamx_cruzazul":
        extra = ["cruz azul", "la noria", "maquina", "celeste", "sangre azul", "cementeros"]
    elif pid == "ligamx_chivas_cruzazul":
        extra = ["chivas", "guadalajara", "rebano", "akron", "cruz azul", "la noria", "maquina", "celeste"]
    elif pid == "nba_lakers":
        extra = ["lakers", "los angeles lakers", "lebron", "luka doncic", "redick", "reaves", "pelinka", "crypto.com arena", "crypto arena", "laker nation"]
    elif pid == "nfl_cowboys":
        extra = ["cowboys", "dallas cowboys", "dak prescott", "ceedee", "parsons", "jerry jones", "frisco", "at&t stadium", "cowboys nation"]
    elif pid == "nfl_nba_drama":
        extra = ["lakers", "lebron", "luka", "redick", "nba", "cowboys", "nfl", "warriors", "celtics", "knicks", "chiefs", "eagles", "durant"]
    else:
        extra = [normalize_text(k) for k in (preset_cfg.get("keywords") or []) if len(k) >= 3]

    for e in extra:
        if e and e not in anchors:
            anchors.append(e)
    return anchors or [normalize_text(str(preset_cfg.get("league") or ""))]


def _is_safe_backstage_entry(
    entry: dict[str, Any],
    required_anchors: list[str] | None = None,
    club_profile: dict[str, Any] | None = None,
    is_womens_story: bool = False,
    allow_national_team_context: bool = False,
) -> tuple[bool, int]:
    """
    Rejeita rigorosamente programas de TV, mesas redondas, debates, podcasts, resumos de jogo,
    seleções nacionais (em presets de clube), time feminino/base (em pautas masculinas)
    e vídeos que não pertençam ao clube/esporte alvo!
    """
    title = str(entry.get("title") or "")
    desc = str(entry.get("description") or "")[:240]
    channel = normalize_text(str(entry.get("channel") or entry.get("uploader") or ""))
    tnorm = normalize_text(title)
    dnorm = normalize_text(desc)
    blob = f"{tnorm} {channel} {dnorm}"
    dur = float(entry.get("duration") or 0)

    # Duração saudável: entre 40s e 30 minutos
    if dur < 40 or dur > 1800:
        return False, 0
    if SCORE_IN_TITLE_RE.search(title):
        return False, 0
    if any(bad in tnorm for bad in FORBIDDEN_VIDEO_TITLE_PATTERNS):
        return False, 0
    if any(ns in f"{tnorm} {dnorm}" for ns in NON_SPORTS_NOISE_TOKENS):
        return False, 0
    if any(ch in channel for ch in FORBIDDEN_CHANNEL_TOKENS):
        return False, 0
    if any(wrong in blob for wrong in WRONG_CLUB_TOKENS):
        return False, 0

    # Bloqueio estrito de Futebol Feminino e Categorias de Base em pautas masculinas principais!
    if not is_womens_story and any(wy in f"{tnorm} {channel} {dnorm}" for wy in WOMEN_AND_YOUTH_BLOCK_TOKENS):
        return False, 0

    # Bloqueio de seleção nacional quando o preset for de clube (exceto se a query contextual pedir explicitamente o evento/seleção externa da matéria)!
    is_club = bool((club_profile or {}).get("is_club", True))
    if is_club and not allow_national_team_context and any(nt in f"{tnorm} {channel}" for nt in NATIONAL_TEAM_BLOCK_TOKENS):
        return False, 0

    # Bloqueio de palavras-chave proibidas do perfil do clube
    if not allow_national_team_context:
        for fb in (club_profile or {}).get("forbidden_broll_keywords") or []:
            fbn = normalize_text(str(fb))
            if fbn and fbn in f"{tnorm} {channel}":
                return False, 0

    # Trava obrigatória de relevância: título/canal/descrição precisa citar o clube/liga alvo
    if required_anchors and not any(anc in blob for anc in required_anchors if anc):
        return False, 0

    score = sum(10 for tok in PURE_BACKSTAGE_TOKENS if tok in tnorm)
    if any(club in channel for club in ("club america", "lakers", "chivas", "cruz azul", "guadalajara", "cowboys")):
        score += 24
    if 60 <= dur <= 600:
        score += 8
    return True, score


def _ytdlp_cookies_args(config: dict[str, Any] | None = None) -> list[str]:
    """Retorna `['--cookies', path]` somente se o usuário tiver configurado um arquivo de cookies explícito."""
    raw = str((config or {}).get("ytdlp_cookies_file") or "").strip()
    if raw and Path(raw).is_file():
        return ["--cookies", raw]
    return []


def _batch_fetch_upload_dates(
    video_ids: list[str],
    cancel_token: CancellationToken | None = None,
    config: dict[str, Any] | None = None,
    diag_out: dict[str, Any] | None = None,
) -> dict[str, str]:
    """
    Consulta em lote a `upload_date` real (YYYYMMDD) via `yt-dlp --skip-download --print`
    para impor a trava estrita de frescura <= 24 meses ANTES de baixar qualquer vídeo.
    Registra em `diag_out['bot_gate']` se o YouTube exigir login/cookies nesta rede.
    """
    if not video_ids:
        return {}
    check_cancelled(cancel_token)
    urls = [f"https://www.youtube.com/watch?v={vid}" for vid in video_ids]
    cmd = [
        *_ytdlp_base_cmd(),
        *_ytdlp_cookies_args(config),
        "--skip-download",
        "--no-warnings",
        "--ignore-errors",
        "--no-playlist",
        "--print",
        "%(id)s|%(upload_date)s",
        *urls,
    ]
    dates: dict[str, str] = {}
    try:
        proc = run_cancellable_subprocess(
            cmd,
            cancel_token=cancel_token,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(22, len(urls) * 5),
        )
        stderr_low = (proc.stderr or "").lower()
        if diag_out is not None and ("sign in to confirm" in stderr_low or "not a bot" in stderr_low):
            diag_out["bot_gate"] = True
            diag_out["stderr_sample"] = (proc.stderr or "").strip()[:180]
        for line in (proc.stdout or "").splitlines():
            if "|" not in line:
                continue
            vid, udate = line.strip().split("|", 1)
            vid = vid.strip()
            udate = udate.strip()
            if vid and len(re.sub(r"[^0-9]", "", udate)) == 8:
                dates[vid] = re.sub(r"[^0-9]", "", udate)
    except JobCancelledError:
        raise
    except Exception:
        pass
    return dates


def _search_safe_youtube_videos(
    query: str,
    required_anchors: list[str] | None = None,
    club_profile: dict[str, Any] | None = None,
    is_womens_story: bool = False,
    max_candidates: int = 20,
    skip_video_ids: set[str] | None = None,
    require_sports_anchor: bool = False,
    allow_national_team_context: bool = False,
    config: dict[str, Any] | None = None,
    diag_out: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> list[dict[str, Any]]:
    """
    Busca candidatos limpos no YouTube via `yt-dlp` (aprofundando até `max_candidates` para sair
    do mesmo top-10 repetido), pula IDs já no cache/cooldown antes de consultar datas, aplica filtro
    anti-TV/anti-seleção/anti-ruído-doméstico e verifica `upload_date` <= 24 meses!
    """
    check_cancelled(cancel_token)
    skip_ids = skip_video_ids or set()
    cmd = [
        *_ytdlp_base_cmd(),
        "--flat-playlist",
        "--dump-json",
        "--no-warnings",
        "--ignore-errors",
        f"ytsearch{max_candidates}:{query}",
    ]
    try:
        proc = run_cancellable_subprocess(
            cmd,
            cancel_token=cancel_token,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        raw_entries: list[dict[str, Any]] = []
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            vid_id = str(obj.get("id") or "").strip()
            if not vid_id or vid_id in skip_ids:
                continue
            if require_sports_anchor:
                blob_sp = normalize_text(
                    f"{obj.get('title') or ''} {obj.get('channel') or obj.get('uploader') or ''} {str(obj.get('description') or '')[:220]}"
                )
                if not any(sp in blob_sp for sp in SPORTS_CONTEXT_REQUIRED_TOKENS):
                    continue
            ok, sc = _is_safe_backstage_entry(
                obj,
                required_anchors=required_anchors,
                club_profile=club_profile,
                is_womens_story=is_womens_story,
                allow_national_team_context=allow_national_team_context,
            )
            if not ok:
                continue
            raw_entries.append(
                {
                    "id": vid_id,
                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                    "title": str(obj.get("title") or "").strip(),
                    "channel": str(obj.get("channel") or obj.get("uploader") or "").strip(),
                    "duration": float(obj.get("duration") or 0),
                    "score": sc,
                }
            )
        raw_entries.sort(key=lambda x: x["score"], reverse=True)
        # Checa upload_date real dos top 8 candidatos inéditos em 1 única chamada batch do yt-dlp
        top_check = raw_entries[:8]
        if not top_check:
            return []

        local_diag: dict[str, Any] = {}
        dates_map = _batch_fetch_upload_dates(
            [e["id"] for e in top_check],
            cancel_token=cancel_token,
            config=config,
            diag_out=local_diag,
        )
        if local_diag.get("bot_gate"):
            if diag_out is not None:
                diag_out["bot_gate"] = True
            _log(
                log_cb,
                "[B-Roll] Aviso: YouTube exigiu login/cookies nesta rede (yt-dlp bot-check) — usando cache limpo + mix híbrido de fotos editoriais inéditas.",
            )
            return []
        cutoff_dt = _cutoff_date_24m()
        now_dt = datetime.now()
        fresh_entries: list[dict[str, Any]] = []
        rejected_old = 0

        for e in top_check:
            raw_d = dates_map.get(e["id"], "")
            dt = _parse_upload_date(raw_d)
            if dt is None or dt < cutoff_dt:
                rejected_old += 1
                continue
            age_days = max(0, (now_dt - dt).days)
            e["upload_date"] = dt.strftime("%Y-%m-%d")
            e["upload_date_raw"] = raw_d
            e["age_days"] = age_days
            # Bônus para vídeos ainda mais recentes (< 6 meses / < 12 meses)
            if age_days <= 180:
                e["score"] += 16
            elif age_days <= 365:
                e["score"] += 8
            fresh_entries.append(e)

        if rejected_old:
            _log(log_cb, f"[B-Roll] Frescura <=24m ('{query[:36]}'): {len(fresh_entries)} recente(s), {rejected_old} antigo(s) bloqueado(s).")
        fresh_entries.sort(key=lambda x: x["score"], reverse=True)
        return fresh_entries
    except JobCancelledError:
        raise
    except Exception as exc:
        _log(log_cb, f"[B-Roll] Aviso na busca '{query}': {exc}")
        return []


def _download_source_segment(
    video_info: dict[str, Any],
    out_mp4: Path,
    offset_shift_sec: int = 0,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> Path | None:
    """
    Baixa apenas um trecho limpo (pula os 6-8s iniciais e 5s finais para eliminar vinhetas de canal,
    com suporte a `offset_shift_sec` para explorar janelas mais profundas de vídeos longos e trava `--dateafter` 24m).
    """
    dur = float(video_info.get("duration") or 80.0)
    base_start = 8 if dur > 80 else 5
    max_shift = max(0, int(dur) - base_start - 70)
    applied_shift = min(max(0, int(offset_shift_sec)), max_shift)
    start_s = base_start + applied_shift
    end_s = min(int(dur) - 5, start_s + 64)
    if end_s - start_s < 24:
        start_s = 5
        end_s = max(start_s + 22, int(dur) - 5)

    def _fmt_ts(sec: int) -> str:
        return f"{sec // 60}:{sec % 60:02d}"

    section = f"*{_fmt_ts(start_s)}-{_fmt_ts(end_s)}"
    cutoff_str = _cutoff_date_24m().strftime("%Y%m%d")
    out_tpl = str(out_mp4.with_suffix("")) + ".%(ext)s"
    cmd = [
        *_ytdlp_base_cmd(),
        *_ytdlp_cookies_args(config),
        "--no-warnings",
        "--no-playlist",
        "--dateafter",
        cutoff_str,
        "--download-sections",
        section,
        "--force-keyframes-at-cuts",
        "-f",
        "bestvideo[height>=720][height<=1080][ext=mp4]/best[height>=720][height<=1080][ext=mp4]/bestvideo[height>=480][ext=mp4]/best[height>=480]",
        "--merge-output-format",
        "mp4",
        "-o",
        out_tpl,
        video_info["url"],
    ]
    _log(
        log_cb,
        f"[B-Roll] Baixando {section} ({video_info.get('upload_date', '?')}): {video_info['title'][:52]} ({video_info['channel']})...",
    )
    try:
        run_cancellable_subprocess(
            cmd,
            cancel_token=cancel_token,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        stem = out_mp4.stem
        for cand in sorted(out_mp4.parent.glob(f"{stem}.*")):
            if cand.suffix.lower() in (".mp4", ".mkv", ".webm") and cand.stat().st_size > 220_000:
                return cand
    except JobCancelledError:
        raise
    except Exception as exc:
        _log(log_cb, f"[B-Roll] Timeout/erro ao baixar trecho: {exc}")
    return None


def _detect_face_center_bgr(bgr: np.ndarray, detector: Any | None) -> tuple[bool, float, float]:
    h, w = bgr.shape[:2]
    if detector is None or h < 64 or w < 64:
        return False, 0.5, 0.35
    scale = min(1.0, 480.0 / float(max(w, h)))
    dw, dh = max(32, int(round(w * scale))), max(32, int(round(h * scale)))
    small = cv2.resize(bgr, (dw, dh), interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    try:
        detector.setInputSize((dw, dh))
        _, dets = detector.detect(small)
        if dets is not None and len(dets) > 0:
            best = max(dets, key=lambda r: float(r[2]) * float(r[3]) * (float(r[14]) if len(r) > 14 else 0.8))
            fx, fy, fw, fh = float(best[0]), float(best[1]), float(best[2]), float(best[3])
            if fw >= dw * 0.04 and fh >= dh * 0.05:
                cx = max(0.15, min(0.85, (fx + fw * 0.5) / dw))
                cy = max(0.14, min(0.45, (fy + fh * 0.30) / dh))
                return True, cx, cy
    except Exception:
        pass
    return False, 0.5, 0.35


def _has_heavy_tv_banner(bgr: np.ndarray) -> bool:
    """Descarta frames com tarjas chapadas de TV/mesa redonda na base (72–100%) ou topo (0–12%)."""
    h, w = bgr.shape[:2]
    if h < 120 or w < 120:
        return False
    for strip in (
        bgr[int(h * 0.84) :, :, :],
        bgr[int(h * 0.72) : int(h * 0.90), :, :],
        bgr[: int(h * 0.12), :, :],
    ):
        hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
        high_sat_ratio = float(np.mean((hsv[:, :, 1] > 140) & (hsv[:, :, 2] > 95)))
        std_val = float(np.std(strip))
        if high_sat_ratio > 0.52 and std_val < 52.0:
            return True
    return False


def _slice_clean_vertical_clips(
    source_video: Path,
    video_info: dict[str, Any],
    clips_dir: Path,
    prefix: str,
    max_clips: int = 2,
    min_spacing_sec: float = 15.0,
    clip_dur_sec: float = 4.2,
    log_cb: LogCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> list[dict[str, Any]]:
    """
    Extrai até `max_clips` clipes limpos de `clip_dur_sec` por vídeo-fonte:
    - Pula os 5s iniciais e 5s finais (zero vinhetas de canal!).
    - Garante espaçamento mínimo de `min_spacing_sec` (15s) entre cortes da mesma fonte.
    - Aplica corte inferior de 12% (`crop_h = 88%` do topo) para NUNCA vazar tarja de texto de TV/YouTube.
    - Extrai frame EXATO do meio do clipe (`clip_dur_sec * 0.5`) para auditoria no Contact Sheet Vision.
    """
    cap = cv2.VideoCapture(str(source_video))
    if not cap.isOpened():
        return []

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    total_dur = total_frames / max(1.0, fps)

    if src_w < 480 or src_h < 360 or total_dur < clip_dur_sec + 10.0:
        cap.release()
        return []

    detector = None
    if hasattr(cv2, "FaceDetectorYN") and YUNET_MODEL_PATH.exists():
        try:
            detector = cv2.FaceDetectorYN.create(str(YUNET_MODEL_PATH), "", (320, 320), 0.60, 0.3, 5000)
        except Exception:
            detector = None

    usable_start = 5.0
    usable_end = max(usable_start + clip_dur_sec, total_dur - 5.0)
    span = usable_end - usable_start
    n_candidates = min(14, max(6, int(span / 4.0)))
    step = max(2.5, (span - clip_dur_sec) / max(1, n_candidates - 1))

    scored_windows: list[dict[str, Any]] = []
    for wi in range(n_candidates):
        t0 = usable_start + wi * step
        if t0 + clip_dur_sec > usable_end:
            break

        sample_frames: list[np.ndarray] = []
        for dt in (0.5, clip_dur_sec * 0.5, clip_dur_sec - 0.6):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int((t0 + dt) * fps))
            ok, frm = cap.read()
            if ok and frm is not None:
                sample_frames.append(frm)
        if len(sample_frames) < 3:
            continue

        f0, f_mid, f_end = sample_frames[0], sample_frames[1], sample_frames[2]
        gray_mid = cv2.cvtColor(f_mid, cv2.COLOR_BGR2GRAY)
        mean_luma = float(np.mean(gray_mid))
        std_luma = float(np.std(gray_mid))
        dark_ratio = float(np.mean(gray_mid < 35))
        gh, gw = gray_mid.shape[:2]
        center_luma = float(np.mean(gray_mid[int(gh * 0.12) : int(gh * 0.68), int(gw * 0.20) : int(gw * 0.80)]))

        # Rejeita cenas muito escuras, subexpostas, contraluz ou com grande área preta sem detalhes
        if mean_luma < 42.0 or mean_luma > 236.0 or std_luma < 24.0 or dark_ratio > 0.52 or center_luma < 38.0:
            continue

        g0_small = cv2.resize(cv2.cvtColor(f0, cv2.COLOR_BGR2GRAY), (160, 90))
        ge_small = cv2.resize(cv2.cvtColor(f_end, cv2.COLOR_BGR2GRAY), (160, 90))
        motion_diff = float(np.mean(cv2.absdiff(g0_small, ge_small)))
        # Exige movimento real (motion_diff >= 10.0) para eliminar cenas quase estáticas / cards com texto!
        if motion_diff < 10.0:
            continue

        sharpness = float(cv2.Laplacian(gray_mid, cv2.CV_64F).var())
        if sharpness < 42.0:
            continue

        if _has_heavy_tv_banner(f_mid):
            continue

        face_xs: list[float] = []
        face_ys: list[float] = []
        for sf in sample_frames:
            hf, fx, fy = _detect_face_center_bgr(sf, detector)
            if hf:
                face_xs.append(fx)
                face_ys.append(fy)

        has_face = len(face_xs) > 0
        focus_x = float(np.median(face_xs)) if has_face else 0.50
        focus_y = float(np.median(face_ys)) if has_face else 0.30

        quality_score = min(400.0, sharpness) * 0.4 + min(30.0, motion_diff) * 4.5 + (45.0 if has_face else 0.0)
        scored_windows.append(
            {
                "t0": t0,
                "focus_x": focus_x,
                "focus_y": focus_y,
                "has_face": has_face,
                "sharpness": round(sharpness, 1),
                "motion": round(motion_diff, 1),
                "score": quality_score,
            }
        )

    cap.release()
    if not scored_windows:
        return []

    scored_windows.sort(key=lambda x: x["score"], reverse=True)
    picked: list[dict[str, Any]] = []
    for cand in scored_windows:
        if all(abs(cand["t0"] - p["t0"]) >= min_spacing_sec for p in picked):
            picked.append(cand)
            if len(picked) >= max_clips:
                break
    picked.sort(key=lambda x: x["t0"])

    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    clips_dir.mkdir(parents=True, exist_ok=True)
    out_clips: list[dict[str, Any]] = []
    mid_sec = f"{clip_dur_sec * 0.5:.2f}"

    for ci, win in enumerate(picked):
        check_cancelled(cancel_token)
        out_clip = clips_dir / f"{prefix}_{ci:02d}.mp4"
        thumb_jpg = clips_dir / f"{prefix}_{ci:02d}_thumb.jpg"

        target_ar = 9.0 / 16.0
        clean_h = int(round(src_h * 0.88))
        clean_h -= clean_h % 2
        src_ar_clean = src_w / float(max(1, clean_h))

        if src_ar_clean > target_ar:
            crop_h = clean_h
            crop_w = int(round(crop_h * target_ar))
            crop_w -= crop_w % 2
            cx_px = int(round(win["focus_x"] * src_w))
            crop_x = max(0, min(src_w - crop_w, cx_px - crop_w // 2))
            crop_y = 0
        else:
            crop_w = src_w - (src_w % 2)
            crop_h = int(round(crop_w / target_ar))
            crop_h = min(clean_h, crop_h - (crop_h % 2))
            crop_x = 0
            crop_y = 0

        vf = (
            f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y},"
            f"scale=1080:1920:flags=lanczos,"
            f"eq=contrast=1.05:saturation=1.08,"
            f"fps=30"
        )
        try:
            run_cancellable_subprocess(
                [
                    ffmpeg,
                    "-y",
                    "-ss",
                    f"{win['t0']:.2f}",
                    "-i",
                    str(source_video),
                    "-t",
                    f"{clip_dur_sec:.2f}",
                    "-an",
                    "-vf",
                    vf,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "21",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(out_clip),
                ],
                cancel_token=cancel_token,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            if not out_clip.exists() or out_clip.stat().st_size < 45_000:
                continue

            # Extrai 1 keyframe do MEIO exato do clipe para o Contact Sheet Vision
            run_cancellable_subprocess(
                [ffmpeg, "-y", "-ss", mid_sec, "-i", str(out_clip), "-frames:v", "1", "-q:v", "3", str(thumb_jpg)],
                cancel_token=cancel_token,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )

            out_clips.append(
                {
                    "path": out_clip,
                    "thumbPath": thumb_jpg if thumb_jpg.exists() else None,
                    "mediaType": "video",
                    "width": 1080,
                    "height": 1920,
                    "aspectRatio": 0.5625,
                    "sharpness": win["sharpness"],
                    "motionScore": win["motion"],
                    "hasFace": win["has_face"],
                    "focusX": 50.0,
                    "focusY": round(max(18.0, min(40.0, win["focus_y"] * 100.0)), 1),
                    "layoutMode": "fullscreen_video",
                    "sourceId": str(video_info.get("id") or prefix),
                    "sourceTitle": str(video_info.get("title") or "")[:80],
                    "sourceChannel": str(video_info.get("channel") or "")[:40],
                    "uploadDate": str(video_info.get("upload_date") or ""),
                    "ageDays": int(video_info.get("age_days") or 0),
                    "timestampSec": round(win["t0"], 1),
                    "sceneCategory": "stadium",
                    "visionReason": "",
                }
            )
        except Exception as exc:
            _log(log_cb, f"[B-Roll] Aviso ao fatiar clipe {prefix}_{ci:02d}: {exc}")

    return out_clips


def _build_broll_contact_sheet_b64(
    items: list[tuple[int, Path]],
    save_debug_path: Path | None = None,
) -> str:
    """Monta Contact Sheet vertical numerado (#00, #01, ...) com os keyframes do meio de cada clipe B-Roll."""
    if not items:
        return ""
    cols = min(6, max(1, len(items)))
    rows = max(1, math.ceil(len(items) / cols))
    tile_w, tile_h = 220, 360
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), color=(10, 14, 24))
    draw = ImageDraw.Draw(sheet)

    try:
        font = ImageFont.truetype("arialbd.ttf", 24)
    except Exception:
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 24)
        except Exception:
            font = ImageFont.load_default()

    for pos_i, (clip_idx, thumb_path) in enumerate(items):
        r = pos_i // cols
        c = pos_i % cols
        x0, y0 = c * tile_w, r * tile_h
        try:
            with Image.open(thumb_path) as im:
                rgb = im.convert("RGB")
                contained = ImageOps.contain(rgb, (tile_w - 6, tile_h - 6), method=Image.Resampling.BILINEAR)
                ox = x0 + (tile_w - contained.width) // 2
                oy = y0 + (tile_h - contained.height) // 2
                sheet.paste(contained, (ox, oy))
        except Exception:
            pass

        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(52, 66, 92), width=2)
        tag = f"#{clip_idx:02d}"
        draw.rectangle([x0 + 4, y0 + 4, x0 + 68, y0 + 36], fill=(250, 204, 21), outline=(0, 0, 0), width=2)
        draw.text((x0 + 10, y0 + 6), tag, fill=(5, 7, 12), font=font)

    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=84, optimize=True)
    raw_bytes = buf.getvalue()
    if save_debug_path:
        try:
            save_debug_path.write_bytes(raw_bytes)
        except Exception:
            pass
    return base64.b64encode(raw_bytes).decode("ascii")


def _parse_json_lenient(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s == -1 or e == -1:
        raise ValueError("Sem JSON válido na resposta Vision")
    snippet = cleaned[s : e + 1]
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", snippet)
        return json.loads(fixed)


def _heuristic_category_from_title(title: str) -> str:
    t = normalize_text(title)
    if any(k in t for k in ("aficion", "porra", "tribuna", "monumental", "kaoz", "fans", "crowd", "hinchada", "cantando", "recibimiento")):
        return "fans"
    if any(k in t for k in ("entrenamiento", "calentamiento", "coapa", "noria", "verde valle", "practice", "shootaround", "warmups", "drills")):
        return "training"
    if any(k in t for k in ("conferencia", "prensa", "press", "llegada", "arrival", "entrevista", "interview", "vestidor", "locker")):
        return "press_or_arrival"
    return "stadium"


def audit_broll_clips_gemini_vision(
    clips: list[dict[str, Any]],
    club_profile: dict[str, Any] | None,
    broll_dir: Path,
    config: dict[str, Any] | None = None,
    is_womens_story: bool = False,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Auditoria visual semântica em 1 ÚNICA chamada ao `gemini-3-flash-preview` via Contact Sheet de Keyframes:
    1. REJEITA tela preta com texto/carta corrida, banner/tarja gigante de TV com nome de jogador,
       camisa/estádio de outro clube ou seleção nacional (ex.: verde do México para Club América),
       ou close aleatório sem contexto (ônibus, parede, segurança/staff no corredor).
    2. CLASSIFICA cada clipe aprovado em: `training`, `fans`, `stadium` ou `press_or_arrival`.
    """
    if not clips:
        return []

    cfg = config or {}
    api_key = str(cfg.get("gemini_api_key") or "").strip() or load_gemini_api_key()
    sheet_items = [
        (idx, Path(c["thumbPath"]))
        for idx, c in enumerate(clips)
        if c.get("thumbPath") and Path(c["thumbPath"]).exists()
    ]
    if not api_key or not sheet_items:
        for c in clips:
            c["sceneCategory"] = _heuristic_category_from_title(c.get("sourceTitle", ""))
        return clips

    sheet_b64 = _build_broll_contact_sheet_b64(sheet_items, save_debug_path=broll_dir / "_broll_contact_sheet.jpg")
    if not sheet_b64:
        return clips

    prof = club_profile or {}
    club_name = str(prof.get("club_name") or "Target Sports Club")
    league = str(prof.get("league") or "Sports")
    colors = ", ".join(prof.get("colors_primary") or [])
    stadium = str(prof.get("stadium") or "")
    fan_names = ", ".join(((prof.get("fanbase") or {}).get("names") or []))
    forbidden_list = "\n".join(f"  - {item}" for item in (prof.get("forbidden_visuals") or []))
    ids_label = ", ".join(f"#{idx:02d}" for idx, _ in sheet_items)

    gender_rule = (
        "   - This story is about the WOMEN'S team; reject unrelated men's/kids clips."
        if is_womens_story
        else "   - MEN'S PRO FIRST TEAM ONLY: This story is about the MEN'S professional first team. REJECT (\"approved\": false) ANY clip showing female players (women's team / Femenil / WNBA) OR youth/academy/kids teams."
    )

    prompt = f"""You are the Head Visual Quality Auditor for a top-tier vertical sports documentary/news channel.
Inspect EVERY numbered vertical keyframe tile ({ids_label}) in this contact sheet (ignore ONLY our tiny yellow '#00'..'#29' corner index tag!).

TARGET CLUB PROFILE:
- Club: {club_name} ({league})
- Primary Club Colors: {colors}
- Stadium: {stadium}
- Fanbase: {fan_names}
- STRICTLY FORBIDDEN VISUALS FOR THIS CLUB:
{forbidden_list or "  - Wrong club or national team jersey/stadium; TV studio panels."}

RULES FOR EACH TILE:
1. REJECT (`"approved": false`) if the frame shows ANY of:
{gender_rule}
   - Very dark or underexposed frames, backlit silhouettes, faces or caps hidden in heavy shadow, or shots where the subject or club uniform cannot be clearly seen.
   - ZERO OVERLAID TEXT / ZERO TIKTOK CAPTIONS / ZERO WATERMARKS (HARD RULE): REJECT (`"approved": false`) ANY frame containing ANY overlaid text, TikTok/Reels/Shorts text boxes or captions (e.g. "Mi papá feliz", "Bicampeones"), giant white letters covering the screen, creator/channel watermarks ("MUNDO", "CANCAZ...", handles, logos), burned-in YouTube subtitles peeking at the bottom edge, or TV broadcast lower-third banners ("MONTE...", "GU...", chyrons). NEVER set `"approved": true` if you detect overlaid text or a visible watermark!
   - ANY arena, stadium, jumbotron, championship banner, logo, court, or jersey clearly belonging to a DIFFERENT team in the same league (e.g., Chicago Bulls red jumbotron/United Center, Boston Celtics, New York Knicks when target is Los Angeles Lakers; Chivas/Cruz Azul/Pumas when target is Club América) OR a NATIONAL TEAM (e.g., green Mexico National Team / El Tri jersey).
   - Musical concerts, live bands/singers performing on stage, halftime music shows, or dark/dim environments where neither sports action nor recognizable stadium stands/fans are clearly visible.
   - NON-SPORTS / DOMESTIC / RANDOM SCENIC / ARCHIVAL B&W / EMPTY GRAPHIC / MUSIC VIDEOS (HARD RULE): REJECT (`"approved": false`) ANY clip showing:
     * People painting a blue wall, home renovation/DIY, restaurants, generic streets/cars, OR random outdoor trees, palm trees, ferris wheels, empty building facades, parking lots, or distant exterior flags without clear stadium stands, pitch/court, or real match/training context;
     * Black-and-white / monochrome / vintage / historical archival footage (e.g., "Antes y Después" old B&W restaurant or decades-old scenes);
     * Empty solid-color graphic screens, transition wipes, static "CONFERENCIA DE PRENSA" / "LIVE" stream waiting slates, or nearly blank colored backgrounds with just a giant club crest/logo;
     * Close-up talking-head shots of fans, reporters, or players in caps/sunglasses speaking silently into a microphone or street vloggers talking to camera, or clips with gray burned-in footer subtitles;
     * Music videos, rap clips, corridos, singers, or colored smoke (e.g., green or red smoke) that contradicts the target club's primary colors!
   - Cheerleaders / dance squad performances (do NOT approve dance-squad routines — we want genuine sports fans in the stands, training, stadium views, or press conferences, never dancers over crisis/training/locker-room beats).
   - Blurred or obstructed close-ups: a pillar, column, concrete wall, handrail, corridor security/staff, exterior of a bus, blurry ground/feet, or a random YouTuber talking to webcam.
2. APPROVE (`"approved": true`) ONLY clean, unmistakable real sports footage matching `{club_name}` / `{league}` (or a contextual match opponent/player/tournament/stadium for this specific article) and CLASSIFY it into:
   - `"category"` (EXACTLY ONE):
     * `"training"`: players practicing on training field/court, warmups, drills, gym/pitch workout.
     * `"fans"`: supporters/crowd in stadium stands, flags, smoke, cheering fanbase, tifo.
     * `"stadium"`: stadium interior architecture, pitch/arena wide shot, tunnel/entrance onto field, match-day stadium vibe (NEVER random trees/palm trees/street facades!).
     * `"press_or_arrival"`: press conference, coach/player interview, locker room, team arrival/walking onto pitch.
   - `"tone"` (EXACTLY ONE): `"festive"` (celebration, trophy, confetti, cheering/jumping fans, laughing/smiling party) | `"sober"` (serious press conference, empty/moody stadium wide shot, pensive/focused expression) | `"neutral"` (normal training drills, walking, warmups).

Return ONLY valid JSON covering EVERY tile index present:
{{
  "clips": [
    {{"index": 0, "approved": true, "category": "training", "tone": "neutral", "reason": "Club America players in yellow training kits on Coapa pitch"}},
    {{"index": 1, "approved": false, "category": "rejected", "tone": "neutral", "reason": "Random palm trees and exterior flags without pitch or stadium context"}}
  ]
}}"""

    _log(
        log_cb,
        f"[B-Roll Vision] Auditando {len(sheet_items)} keyframes de B-Roll em 1 chamada (`{GEMINI_VISION_MODELS[0]}` • perfil '{club_name}')...",
    )
    try:
        raw = call_gemini_vision(
            prompt=prompt,
            api_key=api_key,
            images_b64=[sheet_b64],
            expect_json=True,
            temperature=0.1,
            max_tokens=4096,
            timeout=65,
        )
        parsed = _parse_json_lenient(raw)
        verdicts: dict[int, dict[str, Any]] = {}
        for item in parsed.get("clips") or []:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(str(item.get("index")).replace("#", "").strip())
            except Exception:
                continue
            approved = bool(item.get("approved", False))
            cat = str(item.get("category") or "").strip().lower()
            if cat not in VALID_SCENE_CATEGORIES:
                cat = _heuristic_category_from_title(clips[idx].get("sourceTitle", "")) if 0 <= idx < len(clips) else "stadium"
            reason = str(item.get("reason") or "").strip()[:140]
            # Trava de segurança em código: se o próprio Vision admitir texto sobreposto/watermark/tarja ou cena não-esportiva no reason, força REJEIÇÃO!
            reason_low = reason.lower()
            if approved and any(
                bad_tok in reason_low
                for bad_tok in (
                    "overlaid text",
                    "text overlay",
                    "watermark",
                    "tiktok caption",
                    "burned-in",
                    "lower-third",
                    "chyron",
                    "giant text",
                    "subtitles",
                    "painting",
                    "paint roller",
                    "blue wall",
                    "domestic",
                    "not sports",
                    "no sports",
                    "non-sports",
                    "unrelated to football",
                    "unrelated to soccer",
                    "unrelated to sports",
                    "diy",
                    "renovation",
                    "palm tree",
                    "ferris wheel",
                    "flags flying outside",
                    "building facade",
                    "trees outside",
                    "parking lot",
                    "empty street",
                    "black and white",
                    "black-and-white",
                    "monochrome",
                    "vintage",
                    "archival",
                    "restaurant",
                    "solid blue",
                    "blank screen",
                    "empty graphic",
                    "transition",
                    "music video",
                    "rapper",
                    "corrido",
                    "green smoke",
                    "red smoke",
                )
            ):
                approved = False
                reason = f"[Auto-override text/non-sports] {reason}"[:140]
            tone_v = str(item.get("tone") or "").strip().lower()
            if tone_v not in ("festive", "sober", "neutral"):
                tone_v = "festive" if (cat == "fans" or any(ft in reason_low for ft in FESTIVE_CELEBRATION_CLIP_TOKENS)) else "neutral"
            verdicts[idx] = {"approved": approved, "category": cat, "tone": tone_v, "reason": reason}

        approved_clips: list[dict[str, Any]] = []
        rejected_count = 0
        cat_counts: dict[str, int] = {k: 0 for k in VALID_SCENE_CATEGORIES}

        for idx, clip in enumerate(clips):
            v = verdicts.get(idx)
            if v is None:
                # Se o modelo omitiu algum índice, aplica fallback conservador de categoria
                clip["sceneCategory"] = _heuristic_category_from_title(clip.get("sourceTitle", ""))
                clip["visionReason"] = "fallback_unlisted"
                approved_clips.append(clip)
                cat_counts[clip["sceneCategory"]] = cat_counts.get(clip["sceneCategory"], 0) + 1
                continue

            if not v["approved"]:
                rejected_count += 1
                _log(
                    log_cb,
                    f"  ✖ B-Roll #{idx:02d} REJEITADO ({clip.get('uploadDate', '?')} | {clip.get('sourceTitle', '')[:38]}): {v['reason']}",
                )
                try:
                    Path(clip["path"]).unlink(missing_ok=True)
                except Exception:
                    pass
                continue

            clip["sceneCategory"] = v["category"]
            clip["emotionalTone"] = v.get("tone") or "neutral"
            clip["visionReason"] = v["reason"]
            approved_clips.append(clip)
            cat_counts[v["category"]] = cat_counts.get(v["category"], 0) + 1
            _log(
                log_cb,
                f"  ✔ B-Roll #{idx:02d} APROVADO [{v['category']:16s}] ({clip.get('uploadDate', '?')} | {clip.get('ageDays', 0)}d) — {v['reason'][:72]}",
            )

        _log(
            log_cb,
            f"[B-Roll Vision] Resultado: {len(approved_clips)} aprovado(s), {rejected_count} rejeitado(s) | "
            f"fans={cat_counts['fans']}, training={cat_counts['training']}, stadium={cat_counts['stadium']}, press_or_arrival={cat_counts['press_or_arrival']}.",
        )
        return approved_clips
    except Exception as exc:
        _log(log_cb, f"[B-Roll Vision] Aviso na auditoria ({exc}); mantendo clipes filtrados com classificação heurística.")
        for c in clips:
            c["sceneCategory"] = _heuristic_category_from_title(c.get("sourceTitle", ""))
        return clips


# ==================== MEMÓRIA ANTI-REPETIÇÃO ENTRE VÍDEOS (COOLDOWN GLOBAL POR CLUBE) ====================
def _resolve_broll_cache_slug(preset_cfg: dict[str, Any], club_profile: dict[str, Any] | None = None) -> str:
    raw = str((club_profile or {}).get("id") or preset_cfg.get("id") or "default").strip()
    return slugify(raw, max_length=40) or "default"


def _media_history_path(club_slug: str, history_path: Path | None = None) -> Path:
    if history_path is not None:
        return Path(history_path)
    return BROLL_CACHE_ROOT / club_slug / "media_usage_history.json"


def canonical_media_id(meta: dict[str, Any]) -> str:
    """Identificador estável de mídia (hash/stem do cache/sourceId+timestamp) para cooldown entre vídeos."""
    if not isinstance(meta, dict):
        return ""
    explicit = str(meta.get("mediaId") or "").strip()
    if explicit:
        return explicit
    sha = str(meta.get("savedSha256") or "").strip()
    if sha:
        return f"img_{sha[:16]}"
    cmp = meta.get("cacheMetaPath")
    if cmp:
        p = Path(str(cmp))
        return f"clip_{p.parent.name}_{p.stem}".lower()
    src_id = slugify(str(meta.get("sourceId") or ""), max_length=24)
    ts_s = meta.get("timestampSec")
    if src_id and ts_s is not None:
        return f"clip_{src_id}_{int(round(float(ts_s))):03d}s".lower()
    raw_p = str(meta.get("path") or "").strip()
    if raw_p:
        p = Path(raw_p)
        return f"file_{p.stem}".lower()
    return ""


def _hydrate_history_from_recent_jobs(club_slug: str, max_jobs: int = 8) -> dict[str, Any]:
    """Auto-indexa os últimos `max_jobs` vídeos concluídos do clube em `output/sports_viral/` quando ainda não existe histórico."""
    history: dict[str, Any] = {"club_slug": club_slug, "videos": [], "items": {}}
    if not SPORTS_OUTPUT_ROOT_REF.exists():
        return history
    slug_norm = normalize_text(club_slug.replace("_", " "))
    found_jobs: list[tuple[float, dict[str, Any], str]] = []
    for jf in sorted(SPORTS_OUTPUT_ROOT_REF.glob("*/sports_job_data.json"), reverse=True)[:50]:
        try:
            jdir = jf.parent
            if not any(p.is_file() and p.stat().st_size > 50_000 for p in jdir.glob("*.mp4")):
                continue
            d = json.loads(jf.read_text(encoding="utf-8"))
            cp_id = normalize_text(str(d.get("clubProfile") or d.get("preset") or "").replace("_", " "))
            if slug_norm and cp_id and slug_norm not in cp_id and cp_id not in slug_norm:
                continue
            found_jobs.append((jf.stat().st_mtime, d, jdir.name))
            if len(found_jobs) >= max_jobs:
                break
        except Exception:
            continue
    # Processa do mais antigo para o mais recente para manter ordem cronológica exata
    found_jobs.sort(key=lambda x: x[0])
    for mtime, d, job_name in found_jobs:
        ts_iso = datetime.fromtimestamp(mtime).isoformat(timespec="seconds")
        metas = list(d.get("beatImagesMeta") or [])
        if not metas:
            continue
        vid_idx = len(history["videos"])
        m_ids: list[str] = []
        s_ids: list[str] = []
        b0_mid = canonical_media_id(metas[0]) if metas else ""
        b0_sid = str((metas[0] or {}).get("sourceId") or "") if metas else ""
        for pm in metas:
            mid = canonical_media_id(pm)
            if not mid:
                continue
            m_ids.append(mid)
            sid = str(pm.get("sourceId") or "")
            if sid:
                s_ids.append(sid)
            rec = history["items"].setdefault(
                mid,
                {
                    "path": str(pm.get("path") or ""),
                    "source_id": sid,
                    "last_used_at": "",
                    "use_count": 0,
                    "last_video_index": -1,
                    "last_start_offset_sec": 0.0,
                    "used_as_beat01_at": "",
                },
            )
            rec["use_count"] = int(rec.get("use_count") or 0) + 1
            rec["last_used_at"] = ts_iso
            rec["last_video_index"] = vid_idx
            if mid == b0_mid:
                rec["used_as_beat01_at"] = ts_iso
        history["videos"].append(
            {
                "job_id": job_name,
                "timestamp": ts_iso,
                "beat01_media_id": b0_mid,
                "beat01_source_id": b0_sid,
                "media_ids": list(dict.fromkeys(m_ids)),
                "source_ids": list(dict.fromkeys(s_ids)),
            }
        )
    return history


def load_club_media_history(
    club_slug: str,
    history_path: Path | None = None,
) -> dict[str, Any]:
    """Carrega histórico persistente de uso de mídia por clube (`media_usage_history.json`), auto-hidratando se novo."""
    hp = _media_history_path(club_slug, history_path)
    if hp.exists():
        try:
            data = json.loads(hp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict) and isinstance(data.get("videos"), list):
                return data
        except Exception:
            pass
    # Só auto-hidrata do diretório real se estivermos usando o caminho padrão do clube (não em temp de testes!)
    if history_path is None:
        hydrated = _hydrate_history_from_recent_jobs(club_slug, max_jobs=MEDIA_COOLDOWN_VIDEOS)
        if hydrated["videos"]:
            try:
                hp.parent.mkdir(parents=True, exist_ok=True)
                hp.write_text(json.dumps(hydrated, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        return hydrated
    return {"club_slug": club_slug, "videos": [], "items": {}}


def record_club_media_usage(
    club_slug: str,
    used_metas: list[dict[str, Any]],
    *,
    beat01_meta: dict[str, Any] | None = None,
    job_id: str = "",
    history_path: Path | None = None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Registra mídias usadas após a conclusão bem-sucedida de um vídeo no histórico persistente do clube."""
    hp = _media_history_path(club_slug, history_path)
    history = load_club_media_history(club_slug, history_path=history_path)
    ref_dt = now_dt or datetime.now()
    now_iso = ref_dt.isoformat(timespec="seconds")

    videos_list: list[dict[str, Any]] = list(history.get("videos") or [])
    items_map: dict[str, dict[str, Any]] = dict(history.get("items") or {})
    next_vid_idx = len(videos_list)

    b0_meta = beat01_meta if beat01_meta is not None else (used_metas[0] if used_metas else None)
    b0_mid = canonical_media_id(b0_meta) if isinstance(b0_meta, dict) else ""
    b0_sid = str((b0_meta or {}).get("sourceId") or "") if isinstance(b0_meta, dict) else ""

    m_ids: list[str] = []
    s_ids: list[str] = []
    seen_local: set[str] = set()
    for pm in used_metas:
        if not isinstance(pm, dict):
            continue
        mid = canonical_media_id(pm)
        if not mid or mid in seen_local:
            continue
        seen_local.add(mid)
        m_ids.append(mid)
        sid = str(pm.get("sourceId") or "")
        if sid:
            s_ids.append(sid)
        used_offset = float(pm.get("videoStartOffsetSec") or 0.0)
        rec = dict(
            items_map.get(mid)
            or {
                "path": str(pm.get("path") or ""),
                "source_id": sid,
                "last_used_at": "",
                "use_count": 0,
                "last_video_index": -1,
                "last_start_offset_sec": 0.0,
                "used_as_beat01_at": "",
            }
        )
        rec["path"] = str(pm.get("path") or rec.get("path") or "")
        if sid:
            rec["source_id"] = sid
        rec["use_count"] = int(rec.get("use_count") or 0) + 1
        rec["last_used_at"] = now_iso
        rec["last_video_index"] = next_vid_idx
        rec["last_start_offset_sec"] = round(used_offset, 2)
        if mid == b0_mid:
            rec["used_as_beat01_at"] = now_iso
        items_map[mid] = rec

    videos_list.append(
        {
            "job_id": job_id or f"job_{next_vid_idx:04d}",
            "timestamp": now_iso,
            "beat01_media_id": b0_mid,
            "beat01_source_id": b0_sid,
            "media_ids": m_ids,
            "source_ids": list(dict.fromkeys(s_ids)),
        }
    )
    # Mantém janela dos últimos 40 vídeos
    if len(videos_list) > 40:
        shift = len(videos_list) - 40
        videos_list = videos_list[shift:]
        for rec in items_map.values():
            if int(rec.get("last_video_index", -1)) >= 0:
                rec["last_video_index"] = max(-1, int(rec["last_video_index"]) - shift)

    history = {"club_slug": club_slug, "videos": videos_list, "items": items_map}
    try:
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return history


def validate_video_offset_sec(
    video_path: Path | str | None,
    candidate_offset_sec: float,
    fallback_offsets: tuple[float, ...] = (0.5, 1.0),
) -> float:
    """
    Valida via OpenCV que o frame no `videoStartOffsetSec` (0.5s–1.0s) tem nitidez e conteúdo visual real
    (nunca tela azul quase vazia, transição gráfica ou fade preto). Se o offset falhar, tenta o próximo ou retorna `0.0`.
    """
    if not video_path or float(candidate_offset_sec or 0.0) <= 0.0:
        return 0.0
    vp = Path(str(video_path))
    if not vp.exists():
        return 0.0

    def _frame_is_clean(cap_obj: Any, fps_v: float, total_dur_v: float, off_s: float) -> bool:
        if off_s < 0.0 or off_s + 0.6 >= total_dur_v:
            return False
        for probe in (off_s, min(total_dur_v - 0.25, off_s + 0.35)):
            cap_obj.set(cv2.CAP_PROP_POS_FRAMES, int(probe * fps_v))
            ok_f, frm = cap_obj.read()
            if not ok_f or frm is None:
                return False
            gray = cv2.cvtColor(frm, cv2.COLOR_BGR2GRAY)
            mean_l = float(np.mean(gray))
            std_l = float(np.std(gray))
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            # Detecta tela sólida/vazia (ex.: fundo azul chapado com escudo no meio) via densidade de bordas + variância
            edges = cv2.Canny(gray, 50, 140)
            edge_density = float(np.mean(edges > 0))
            # Também checa se >68% dos pixels estão concentrados num único tom de cor (tela gráfica vazia)
            hsv = cv2.cvtColor(cv2.resize(frm, (160, 90)), cv2.COLOR_BGR2HSV)
            hue_hist, _ = np.histogram(hsv[:, :, 0], bins=18, range=(0, 180))
            dom_hue_ratio = float(np.max(hue_hist)) / float(max(1, hsv.shape[0] * hsv.shape[1]))
            if mean_l < 42.0 or mean_l > 236.0 or std_l < 26.0 or sharp < 45.0 or edge_density < 0.014:
                return False
            if dom_hue_ratio > 0.72 and std_l < 44.0:
                return False
        return True

    cap = cv2.VideoCapture(str(vp))
    if not cap.isOpened():
        return 0.0
    try:
        fps_v = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        total_frames_v = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        total_dur_v = total_frames_v / max(1.0, fps_v)
        order: list[float] = []
        cand_clamped = round(max(0.5, min(1.0, float(candidate_offset_sec))), 2)
        order.append(cand_clamped)
        for fo in fallback_offsets:
            if fo not in order:
                order.append(fo)
        for off in order:
            if _frame_is_clean(cap, fps_v, total_dur_v, off):
                return off
        return 0.0
    except Exception:
        return 0.0
    finally:
        cap.release()


def compute_clip_cooldown_info(
    clip: dict[str, Any],
    history: dict[str, Any] | None,
    *,
    cooldown_days: int = MEDIA_COOLDOWN_DAYS,
    cooldown_videos: int = MEDIA_COOLDOWN_VIDEOS,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """
    Calcula estado de cooldown e próximo offset de corte LRU para um clipe:
    - `in_cooldown`: True se usado nos últimos `cooldown_days` (7d) OU nos últimos `cooldown_videos` (8 vídeos do clube).
    - `was_last_beat01`: True se este clipe foi o Beat #01 no vídeo imediatamente anterior (proibição estrita!).
    - `was_last_beat01_source`: True se veio do mesmo `sourceId` do Beat #01 do vídeo imediatamente anterior.
    - `next_start_offset_sec`: offset rotacionado (`0.0 -> 1.0 -> 1.8 -> 0.5`) quando reutilizado em fallback LRU.
    """
    mid = canonical_media_id(clip)
    sid = str(clip.get("sourceId") or "")
    if not history:
        return {
            "media_id": mid,
            "in_cooldown": False,
            "was_last_beat01": False,
            "was_last_beat01_source": False,
            "use_count": int(clip.get("_useCount") or 0),
            "last_used_at": str(clip.get("_lastUsedAt") or ""),
            "next_start_offset_sec": 0.0,
        }

    videos = list(history.get("videos") or [])
    items = history.get("items") or {}
    rec = items.get(mid) or {}
    ref_dt = now_dt or datetime.now()

    recent_vids = videos[-cooldown_videos:] if cooldown_videos > 0 else []
    recent_mids: set[str] = set()
    for rv in recent_vids:
        recent_mids.update(str(x) for x in (rv.get("media_ids") or []))

    last_vid = videos[-1] if videos else {}
    was_last_b01 = bool(mid and mid == str(last_vid.get("beat01_media_id") or ""))
    was_last_b01_src = bool(sid and sid == str(last_vid.get("beat01_source_id") or ""))

    last_used_iso = str(rec.get("last_used_at") or clip.get("_lastUsedAt") or "")
    use_count = max(int(rec.get("use_count") or 0), int(clip.get("_useCount") or 0))
    in_day_cd = False
    if cooldown_days > 0 and last_used_iso:
        try:
            lu_dt = datetime.fromisoformat(last_used_iso.replace("Z", "+00:00")).replace(tzinfo=None)
            in_day_cd = (ref_dt - lu_dt).total_seconds() < float(cooldown_days) * 86400.0
        except Exception:
            in_day_cd = False

    in_cooldown = (mid in recent_mids) or in_day_cd

    # Se já foi usado antes, escolhe um `start_sec` diferente (somente 0.5s–1.0s, evitando transições no final do clipe!)
    next_offset = 0.0
    if use_count > 0:
        prev_off = float(rec.get("last_start_offset_sec") or 0.0)
        candidates = [o for o in LRU_OFFSET_ROTATION_SEC if abs(o - prev_off) >= 0.35 and 0.5 <= o <= 1.0]
        if not candidates:
            candidates = [0.5, 1.0]
        next_offset = candidates[use_count % len(candidates)]

    return {
        "media_id": mid,
        "in_cooldown": in_cooldown,
        "was_last_beat01": was_last_b01,
        "was_last_beat01_source": was_last_b01_src,
        "use_count": use_count,
        "last_used_at": last_used_iso,
        "next_start_offset_sec": round(next_offset, 2),
    }


def extract_contextual_broll_queries(
    article: dict[str, Any],
    beats: list[dict[str, Any]] | None = None,
    club_profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """
    Extrai entidades contextuais específicas da pauta (adversário, cidade ou estádio externo —
    ex.: `Jaiba Brava`, `Tampico Madero`, `Estadio Tamaulipas`) para buscar B-Roll dedicado
    quando a pauta tiver 0 (ou poucas) fotos de atletas, evitando jogar tudo no balde genérico do clube.
    Retorna lista de dicts: `{"query": str, "anchors": list[str], "context_tokens": list[str], "label": str}`.
    """
    prof = club_profile or {}
    is_en = str(prof.get("language") or "ES-MX").upper().startswith("EN")
    generic_venue_words = {
        "estadio", "stadium", "arena", "field", "club", "ciudad", "deportes",
        "training", "center", "ground", "facility", "futbol", "football",
    }
    club_tokens: set[str] = set()
    for t in (
        [prof.get("club_name"), prof.get("stadium"), prof.get("training_ground")]
        + list(prof.get("nicknames") or [])
        + list(prof.get("match_tokens") or [])
    ):
        nt = normalize_text(str(t or ""))
        if len(nt) >= 3:
            club_tokens.add(nt)
            for part in nt.split():
                if len(part) >= 5 and part not in generic_venue_words:
                    club_tokens.add(part)

    raw_text = "\n".join(
        [
            str(article.get("title") or ""),
            str(article.get("summary") or ""),
            str(article.get("full_text") or "")[:1400],
            "\n".join(str(b.get("text") or "") for b in (beats or [])[:16]),
            "\n".join(str(b.get("image_query") or "") for b in (beats or [])[:16]),
        ]
    )

    out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    sport_word = "soccer stadium fans" if is_en else "futbol estadio aficion"
    trailing_stops = {"el", "la", "los", "las", "de", "del", "en", "con", "por", "para", "un", "una", "se", "su"}

    def _add_ctx(entity: str, kind: str) -> None:
        ent_c = re.sub(r"\s+", " ", entity).strip(" ,.;:!?¡¿\"'()")
        parts_c = ent_c.split()
        while len(parts_c) > 1 and normalize_text(parts_c[-1]) in trailing_stops:
            parts_c.pop()
        ent_c = " ".join(parts_c)
        ent_n = normalize_text(ent_c)
        if len(ent_n) < 5 or ent_n in seen_keys:
            return
        if any(ct == ent_n or (len(ct) >= 5 and ct in ent_n) for ct in club_tokens):
            return
        if any(bad in ent_n for bad in FORBIDDEN_VIDEO_TITLE_PATTERNS + NATIONAL_TEAM_BLOCK_TOKENS + NON_SPORTS_NOISE_TOKENS):
            return
        if ent_n in ("liga mx", "futbol mexicano", "partido amistoso", "nueva fecha", "comunicado oficial", "primer equipo"):
            return
        seen_keys.add(ent_n)
        toks = [t for t in ent_n.split() if len(t) >= 4 and t not in ("estadio", "stadium", "arena", "club", "equipo", "futbol", "mexico")]
        if not toks:
            return
        q = f"{ent_c} {sport_word}" if kind == "opponent" else f"{ent_c} {'football pitch crowd' if is_en else 'futbol cancha aficion'}"
        out.append(
            {
                "query": q,
                "anchors": [ent_n] + toks[:2],
                "context_tokens": list(dict.fromkeys([ent_n] + toks)),
                "label": ent_c,
                "kind": kind,
            }
        )

    # 1) Estádios/Arenas externos citados explicitamente (ex.: "Estadio Tamaulipas", "Estadio Nemesio Diez")
    for m in re.finditer(
        r"\b(Estadio[ \t]+[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+(?:[ \t]+(?:de[ \t]+|del[ \t]+|los[ \t]+)?[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+){0,2})\b",
        raw_text,
    ):
        _add_ctx(m.group(1), "venue")
    for m in re.finditer(
        r"\b([A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+){0,2}[ \t]+(?:Stadium|Arena|Field))\b",
        raw_text,
    ):
        _add_ctx(m.group(1), "venue")

    # 2) Entidades/clubes/torneios externos explícitos (ex.: Lionel Messi, Inter Miami, Campeones Cup, Boca Juniors, Selección Argentina)
    raw_norm = normalize_text(raw_text)
    known_external_specs = (
        ("Lionel Messi", "player", f"Lionel Messi Inter Miami entrenamiento calentamiento {datetime.now().year}", ["messi", "lionel messi"], False),
        ("Inter Miami", "opponent", f"Inter Miami entrenamiento estadio aficion {datetime.now().year}", ["inter miami", "miami"], False),
        ("Campeones Cup", "tournament", f"Campeones Cup futbol estadio aficion trofeo", ["campeones cup", "campeones"], False),
        ("Leagues Cup", "tournament", f"Leagues Cup futbol estadio aficion {datetime.now().year}", ["leagues cup"], False),
        ("Concacaf Champions Cup", "tournament", f"Concacaf Champions Cup futbol estadio aficion {datetime.now().year}", ["concacaf", "concachampions", "champions cup"], False),
        ("Boca Juniors", "opponent", f"Boca Juniors Bombonera hinchada entrenamiento {datetime.now().year}", ["boca juniors", "boca", "bombonera"], False),
        ("River Plate", "opponent", f"River Plate Monumental hinchada entrenamiento {datetime.now().year}", ["river plate", "monumental"], False),
        ("Atlético Tucumán", "opponent", f"Atletico Tucuman estadio hinchada futbol {datetime.now().year}", ["atletico tucuman", "tucuman"], False),
        ("Selección Argentina", "national_ext", f"Seleccion Argentina entrenamiento estadio aficion {datetime.now().year}", ["argentina", "albiceleste", "scaloni"], True),
    )
    for label_k, kind_k, q_k, ancs_k, allow_nt in known_external_specs:
        ln = normalize_text(label_k)
        if ln in seen_keys or any(ct == ln or (len(ct) >= 5 and ct in ln) for ct in club_tokens):
            continue
        if any(re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", raw_norm) for a in ancs_k):
            seen_keys.add(ln)
            out.append(
                {
                    "query": q_k,
                    "anchors": list(ancs_k),
                    "context_tokens": list(dict.fromkeys([ln] + ancs_k)),
                    "label": label_k,
                    "kind": kind_k,
                    "allow_national_team_context": allow_nt,
                }
            )

    # 3) Adversários / clubes externos citados após preposições de confronto ("ante la Jaiba Brava", "contra Tigres", "conjunto de Tampico Madero")
    opp_patterns = (
        r"(?:ante|contra|frente[ \t]+a|vs\.?|versus|conjunto[ \t]+de|club|equipo[ \t]+de)[ \t]+(?:el[ \t]+|la[ \t]+|los[ \t]+|las[ \t]+)?([A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+(?:[ \t]+[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]+){0,2})",
    )
    for pat in opp_patterns:
        for m in re.finditer(pat, raw_text):
            _add_ctx(m.group(1), "opponent")

    return out[:4]


def _load_cached_broll_clips(
    club_slug: str,
    is_womens_story: bool = False,
    media_history: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Carrega clipes 9:16 previamente auditados pelo Vision em `assets/cache/broll/<club_slug>/<categoria>/`,
    descartando automaticamente qualquer item que tenha ultrapassado 24 meses (`MAX_BROLL_AGE_DAYS`)
    ou caia em bloqueios não-esportivos/TV, e ordena priorizando clipes FORA de cooldown e depois LRU!
    """
    club_dir = BROLL_CACHE_ROOT / club_slug
    if not club_dir.exists():
        return []

    now_dt = datetime.now()
    loaded: list[dict[str, Any]] = []
    expired_n = 0
    purged_n = 0

    for cat in VALID_SCENE_CATEGORIES:
        cat_dir = club_dir / cat
        if not cat_dir.exists():
            continue
        for meta_file in sorted(cat_dir.glob("*.json")):
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                mp4_name = str(data.get("filename") or "")
                mp4_path = cat_dir / mp4_name
                thumb_name = str(data.get("thumbFilename") or "")
                thumb_path = (cat_dir / thumb_name) if thumb_name and (cat_dir / thumb_name).exists() else None

                title_norm = normalize_text(str(data.get("sourceTitle") or ""))
                chan_norm = normalize_text(str(data.get("sourceChannel") or ""))
                reason_norm = normalize_text(str(data.get("visionReason") or ""))
                src_blob = f"{title_norm} {chan_norm} {reason_norm}".strip()
                is_forbidden_cached = (
                    any(fp in title_norm for fp in FORBIDDEN_VIDEO_TITLE_PATTERNS)
                    or any(fc in chan_norm for fc in FORBIDDEN_CHANNEL_TOKENS)
                    or any(ns in src_blob for ns in NON_SPORTS_NOISE_TOKENS)
                    or is_scenic_non_match_clip(data)
                )
                if is_forbidden_cached:
                    purged_n += 1
                    for fp_del in (mp4_path, thumb_path, meta_file):
                        try:
                            if fp_del is not None and fp_del.exists():
                                fp_del.unlink()
                        except Exception:
                            pass
                    continue

                if not mp4_name or not mp4_path.exists() or mp4_path.stat().st_size < 45_000:
                    continue

                dt = _parse_upload_date(str(data.get("uploadDate") or ""))
                if dt is None:
                    continue
                age_days = max(0, (now_dt - dt).days)
                if age_days > MAX_BROLL_AGE_DAYS:
                    expired_n += 1
                    continue

                if not is_womens_story and any(wy in src_blob for wy in WOMEN_AND_YOUTH_BLOCK_TOKENS):
                    continue
                if thumb_path is not None:
                    try:
                        g_th = cv2.imread(str(thumb_path), cv2.IMREAD_GRAYSCALE)
                        if g_th is not None:
                            if float(np.mean(g_th)) < 42.0 or float(np.mean(g_th < 35)) > 0.52:
                                continue
                    except Exception:
                        pass
                clip_obj = {
                    "path": mp4_path,
                    "thumbPath": thumb_path,
                    "mediaType": "video",
                    "width": int(data.get("width") or 1080),
                    "height": int(data.get("height") or 1920),
                    "aspectRatio": float(data.get("aspectRatio") or 0.5625),
                    "sharpness": float(data.get("sharpness") or 80.0),
                    "motionScore": float(data.get("motionScore") or 10.0),
                    "hasFace": bool(data.get("hasFace", False)),
                    "focusX": float(data.get("focusX") or 50.0),
                    "focusY": float(data.get("focusY") or 30.0),
                    "layoutMode": "fullscreen_video",
                    "sourceId": str(data.get("sourceId") or meta_file.stem),
                    "sourceTitle": str(data.get("sourceTitle") or "")[:80],
                    "sourceChannel": str(data.get("sourceChannel") or "")[:40],
                    "uploadDate": str(data.get("uploadDate") or ""),
                    "ageDays": age_days,
                    "timestampSec": float(data.get("timestampSec") or 0.0),
                    "sceneCategory": cat,
                    "emotionalTone": str(data.get("emotionalTone") or ("festive" if is_festive_celebration_clip(data) else "neutral")),
                    "visionReason": str(data.get("visionReason") or ""),
                    "fromCache": True,
                    "cacheMetaPath": meta_file,
                    "_useCount": int(data.get("useCount") or 0),
                    "_lastUsedAt": str(data.get("lastUsedAt") or ""),
                }
                cd = compute_clip_cooldown_info(clip_obj, media_history, now_dt=now_dt)
                clip_obj["mediaId"] = cd["media_id"]
                clip_obj["_inCooldown"] = cd["in_cooldown"]
                clip_obj["_wasLastBeat01"] = cd["was_last_beat01"]
                clip_obj["_useCount"] = cd["use_count"]
                clip_obj["_lastUsedAt"] = cd["last_used_at"]
                clip_obj["videoStartOffsetSec"] = cd["next_start_offset_sec"] if cd["use_count"] > 0 else 0.0
                loaded.append(clip_obj)
            except Exception:
                continue

    # Prioridade absoluta: fora de cooldown primeiro, depois LRU (lastUsedAt mais antigo, menor useCount)!
    loaded.sort(key=lambda x: (1 if x.get("_inCooldown") else 0, x["_lastUsedAt"] or "", x["_useCount"], x["ageDays"]))
    if loaded or expired_n or purged_n:
        fresh_n = sum(1 for c in loaded if not c.get("_inCooldown"))
        cats_summary = ", ".join(
            f"{cat}={sum(1 for c in loaded if c['sceneCategory'] == cat)}"
            for cat in VALID_SCENE_CATEGORIES
        )
        _log(
            log_cb,
            f"[B-Roll Cache] {len(loaded)} clipe(s) em `assets/cache/broll/{club_slug}/` ({fresh_n} fora de cooldown {MEDIA_COOLDOWN_VIDEOS}v · {cats_summary})"
            + (f" • {purged_n} bloqueado(s) expurgado(s)" if purged_n else "")
            + (f" • {expired_n} expirado(s) >24m ignorado(s)" if expired_n else ""),
        )
    return loaded


def _save_approved_clips_to_broll_cache(
    club_slug: str,
    clips: list[dict[str, Any]],
    log_cb: LogCallback | None = None,
) -> int:
    """Persiste clipes aprovados pelo Vision do clube em `assets/cache/broll/<club_slug>/<categoria>/` (não polui o cache genérico com adversários/estádios externos)."""
    saved = 0
    for c in clips:
        if c.get("fromCache") or c.get("isContextualExternal"):
            continue
        cat = str(c.get("sceneCategory") or "stadium").strip().lower()
        if cat not in VALID_SCENE_CATEGORIES:
            cat = "stadium"
        src_mp4 = Path(c["path"])
        if not src_mp4.exists():
            continue
        src_id = slugify(str(c.get("sourceId") or src_mp4.stem), max_length=24)
        ts_tag = int(round(float(c.get("timestampSec") or 0.0)))
        stem = f"{src_id}_{ts_tag:03d}s"
        cat_dir = BROLL_CACHE_ROOT / club_slug / cat
        cat_dir.mkdir(parents=True, exist_ok=True)
        dst_mp4 = cat_dir / f"{stem}.mp4"
        dst_thumb = cat_dir / f"{stem}_thumb.jpg"
        dst_meta = cat_dir / f"{stem}.json"

        try:
            if not dst_mp4.exists():
                shutil.copy2(src_mp4, dst_mp4)
            thumb_src = c.get("thumbPath")
            has_thumb = False
            if thumb_src and Path(thumb_src).exists():
                if not dst_thumb.exists():
                    shutil.copy2(Path(thumb_src), dst_thumb)
                has_thumb = True

            record = {
                "filename": dst_mp4.name,
                "thumbFilename": dst_thumb.name if has_thumb else "",
                "sourceId": str(c.get("sourceId") or src_id),
                "sourceTitle": str(c.get("sourceTitle") or "")[:80],
                "sourceChannel": str(c.get("sourceChannel") or "")[:40],
                "uploadDate": str(c.get("uploadDate") or ""),
                "timestampSec": round(float(c.get("timestampSec") or 0.0), 1),
                "sceneCategory": cat,
                "emotionalTone": str(c.get("emotionalTone") or ("festive" if is_festive_celebration_clip(c) else "neutral")),
                "visionReason": str(c.get("visionReason") or "")[:140],
                "width": int(c.get("width") or 1080),
                "height": int(c.get("height") or 1920),
                "aspectRatio": float(c.get("aspectRatio") or 0.5625),
                "sharpness": float(c.get("sharpness") or 0.0),
                "motionScore": float(c.get("motionScore") or 0.0),
                "hasFace": bool(c.get("hasFace", False)),
                "focusX": float(c.get("focusX") or 50.0),
                "focusY": float(c.get("focusY") or 30.0),
                "cachedAt": datetime.now().isoformat(timespec="seconds"),
                "lastUsedAt": "",
                "useCount": 0,
            }
            if not dst_meta.exists():
                dst_meta.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
                saved += 1
            c["cacheMetaPath"] = dst_meta
            c["mediaId"] = canonical_media_id(c)
        except Exception:
            continue

    if saved:
        _log(log_cb, f"[B-Roll Cache] +{saved} clipe(s) novo(s) salvo(s) em `assets/cache/broll/{club_slug}/`!")
    return saved


def mark_broll_cache_clips_used(used_clips: list[dict[str, Any]]) -> None:
    """Atualiza `useCount` e `lastUsedAt` dos clipes usados neste vídeo para rotação nas próximas gerações."""
    now_iso = datetime.now().isoformat(timespec="seconds")
    seen_paths: set[str] = set()
    for c in used_clips:
        mp = c.get("cacheMetaPath")
        if not mp:
            continue
        p = Path(mp)
        key = str(p)
        if key in seen_paths or not p.exists():
            continue
        seen_paths.add(key)
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["useCount"] = int(data.get("useCount") or 0) + 1
            data["lastUsedAt"] = now_iso
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            continue


def fetch_sports_video_broll(
    preset_cfg: dict[str, Any],
    article: dict[str, Any],
    target_clips: int,
    broll_dir: Path,
    script_broll_queries: list[str] | None = None,
    club_profile: dict[str, Any] | None = None,
    beats: list[dict[str, Any]] | None = None,
    media_history: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> list[dict[str, Any]]:
    """
    Coleta clipes de vídeo real em movimento (1080x1920 @ 30fps, mudo, <= 24 meses, sem TV/seleção)
    com Cooldown Global de Mídia por Clube (7 dias / últimos 8 vídeos) + B-Roll Contextual (adversário/estádio):
      - Verifica quantos clipes do cache estão FORA de cooldown; se o pool inédito não cobrir `target_clips`,
        busca fontes inéditas no YouTube variando queries, ordem de busca e profundidade (`ytsearch20`).
      - Quando a pauta cita adversário ou estádio específico (ex.: `Jaiba Brava`, `Estadio Tamaulipas`),
        coleta clipes contextuais dedicados (sempre com âncora esportiva + Vision anti-ruído doméstico).
    """
    broll_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = broll_dir / "_raw_sources"
    clips_dir = broll_dir / "clips_9x16"
    raw_dir.mkdir(parents=True, exist_ok=True)
    clips_dir.mkdir(parents=True, exist_ok=True)

    is_womens_story = _is_womens_sports_article(article)
    club_slug = _resolve_broll_cache_slug(preset_cfg, club_profile)
    history = media_history if media_history is not None else load_club_media_history(club_slug)
    cached_clips = _load_cached_broll_clips(
        club_slug,
        is_womens_story=is_womens_story,
        media_history=history,
        log_cb=log_cb,
    )
    fresh_cached = [c for c in cached_clips if not c.get("_inCooldown")]
    fresh_categories = {c.get("sceneCategory") for c in fresh_cached}
    used_video_ids: set[str] = {str(c.get("sourceId") or "") for c in cached_clips if c.get("sourceId")}

    # 1) Queries contextuais de adversário/local (ex.: Estadio Tamaulipas, Jaiba Brava, Tampico Madero)
    contextual_specs = extract_contextual_broll_queries(article, beats=beats, club_profile=club_profile)
    if contextual_specs:
        _log(
            log_cb,
            "[B-Roll Contextual] Pauta cita local/adversário específico -> buscando B-Roll dedicado: "
            + ", ".join(cs["label"] for cs in contextual_specs),
        )

    # 2) Queries rotacionadas do clube (gira o ponto de partida a cada vídeo para sair sempre do mesmo top-10!)
    queries = build_safe_broll_queries(
        preset_cfg,
        article,
        script_broll_queries=script_broll_queries,
        club_profile=club_profile,
    )
    run_count = len(history.get("videos") or [])
    if len(queries) > 3 and run_count > 0:
        rot = run_count % len(queries)
        queries = queries[rot:] + queries[:rot]

    required_anchors = _extract_required_anchors(preset_cfg, club_profile=club_profile)

    # Decide quantas fontes NOVAS baixar com base no pool FORA DE COOLDOWN (não em clipes repetidos 12x!)
    fresh_shortfall = max(0, target_clips - len(fresh_cached))
    if len(fresh_cached) >= target_clips and len(fresh_categories) >= 2:
        min_sources = 3
        raw_target_clips = 6
        mode_tag = f"POOL FRESCO ({len(fresh_cached)}/{len(cached_clips)} fora de cooldown + {min_sources} fontes novas)"
    else:
        need_clips = max(6, min(18, fresh_shortfall + 2))
        min_sources = max(4, min(9, (need_clips + 1) // 2))
        raw_target_clips = min(22, max(8, need_clips))
        mode_tag = f"RENOVANDO POOL COOLDOWN ({len(fresh_cached)}/{len(cached_clips)} fora de cooldown + {min_sources} fontes novas)"

    cutoff_label = _cutoff_date_24m().strftime("%Y-%m-%d")
    _log(
        log_cb,
        f"[B-Roll] {mode_tag} • frescura >= {cutoff_label} (cooldown 7d/8v • anti-TV/não-esportivo)...",
    )

    clips_by_source: list[list[dict[str, Any]]] = []
    source_counter = 0
    # Deslocamento dinâmico de janela de download (varia por rodada para não pegar sempre os mesmos segundos iniciais)
    dl_offset_shift = (run_count % 3) * 18
    yt_diag: dict[str, Any] = {}

    # 2A) Busca primeiro até 1 fonte limpa por entidade contextual (estádio/adversário)
    for cs in contextual_specs:
        check_cancelled(cancel_token)
        if yt_diag.get("bot_gate"):
            break
        cands = _search_safe_youtube_videos(
            cs["query"],
            required_anchors=cs["anchors"],
            club_profile=club_profile,
            is_womens_story=is_womens_story,
            max_candidates=16,
            skip_video_ids=used_video_ids,
            require_sports_anchor=True,
            allow_national_team_context=bool(cs.get("allow_national_team_context", False)),
            config=config,
            diag_out=yt_diag,
            log_cb=log_cb,
            cancel_token=cancel_token,
        )
        for c in cands[:2]:
            check_cancelled(cancel_token)
            if c["id"] in used_video_ids:
                continue
            used_video_ids.add(c["id"])
            src_idx = source_counter
            source_counter += 1
            dst = raw_dir / f"ctx_{src_idx:02d}_{slugify(c['id'])}.mp4"
            dl = _download_source_segment(c, dst, offset_shift_sec=dl_offset_shift, config=config, log_cb=log_cb, cancel_token=cancel_token)
            if not dl or not dl.exists():
                continue
            sliced = _slice_clean_vertical_clips(
                source_video=dl,
                video_info=c,
                clips_dir=clips_dir,
                prefix=f"ctx{src_idx:02d}",
                max_clips=2,
                min_spacing_sec=15.0,
                clip_dur_sec=4.2,
                log_cb=log_cb,
                cancel_token=cancel_token,
            )
            try:
                dl.unlink(missing_ok=True)
            except Exception:
                pass
            if sliced:
                for sl_c in sliced:
                    sl_c["isContextualExternal"] = True
                    sl_c["contextTokens"] = list(cs["context_tokens"])
                    sl_c["contextLabel"] = cs["label"]
                _log(
                    log_cb,
                    f"[B-Roll Contextual] '{cs['label']}' ({c.get('upload_date', '?')} • '{c['title'][:40]}'): {len(sliced)} clipe(s)",
                )
                clips_by_source.append(sliced)
                break

    # 2B) Busca fontes inéditas do clube (aprofundando `ytsearch20` e pulando IDs já no cache!)
    for qi, q in enumerate(queries):
        check_cancelled(cancel_token)
        if yt_diag.get("bot_gate"):
            break
        if len(clips_by_source) >= min_sources and sum(len(g) for g in clips_by_source) >= raw_target_clips:
            break
        if progress_cb:
            progress_cb(
                0.14 + 0.14 * (len(clips_by_source) / max(1, min_sources)),
                f"Coletando bastidores inéditos <=24m ({len(clips_by_source)}/{min_sources}): {q[:26]}...",
            )
        cands = _search_safe_youtube_videos(
            q,
            required_anchors=required_anchors,
            club_profile=club_profile,
            is_womens_story=is_womens_story,
            max_candidates=20,
            skip_video_ids=used_video_ids,
            config=config,
            diag_out=yt_diag,
            log_cb=log_cb,
            cancel_token=cancel_token,
        )
        want_from_query = 2 if (qi >= len(queries) - 4 and len(clips_by_source) < min_sources) else 1
        got_here = 0

        for c in cands:
            check_cancelled(cancel_token)
            if got_here >= want_from_query:
                break
            if c["id"] in used_video_ids:
                continue
            used_video_ids.add(c["id"])
            src_idx = source_counter
            source_counter += 1
            dst = raw_dir / f"src_{src_idx:02d}_{slugify(c['id'])}.mp4"
            dl = _download_source_segment(c, dst, offset_shift_sec=dl_offset_shift, config=config, log_cb=log_cb, cancel_token=cancel_token)
            if not dl or not dl.exists():
                continue

            sliced = _slice_clean_vertical_clips(
                source_video=dl,
                video_info=c,
                clips_dir=clips_dir,
                prefix=f"s{src_idx:02d}",
                max_clips=2,
                min_spacing_sec=15.0,
                clip_dur_sec=4.2,
                log_cb=log_cb,
                cancel_token=cancel_token,
            )
            try:
                dl.unlink(missing_ok=True)
            except Exception:
                pass

            if sliced:
                ts_list = ", ".join(f"{s['timestampSec']:.0f}s" for s in sliced)
                _log(
                    log_cb,
                    f"[B-Roll] Fonte nova #{len(clips_by_source) + 1} ({c.get('upload_date', '?')} • '{c['title'][:42]}' • {c['channel'][:20]}): {len(sliced)} clipe(s) @ [{ts_list}]",
                )
                clips_by_source.append(sliced)
                got_here += 1

    # 2C) Trava contra fallback pesado de cache em cooldown (>35% em cooldown):
    # Se os clipes novos + cache fora de cooldown ainda não cobrem >= 65% de `target_clips`,
    # força busca expandida com sinônimos/ângulos variados (treino goleiros, estádio noite, chegada ônibus, gradas)!
    est_fresh_pool = len(fresh_cached) + sum(len(g) for g in clips_by_source)
    min_fresh_goal = math.ceil(target_clips * 0.65)
    if not yt_diag.get("bot_gate") and est_fresh_pool < min_fresh_goal:
        club_disp = str((club_profile or {}).get("club_name") or preset_cfg.get("focus") or "").split("(")[0].strip()
        yr_cur = datetime.now().year
        is_en_lang = str(preset_cfg.get("lang") or "es-MX").lower().startswith("en")
        synonym_queries = (
            [
                f"{club_disp} pregame tunnel walkout stadium {yr_cur}",
                f"{club_disp} practice drills court field {yr_cur}",
                f"{club_disp} fans arena night atmosphere {yr_cur - 1}",
                f"{club_disp} team bus arrival locker room {yr_cur}",
            ]
            if is_en_lang
            else [
                f"{club_disp} llegada autobus estadio aficion {yr_cur}",
                f"{club_disp} entrenamiento porteros cancha {yr_cur}",
                f"{club_disp} estadio noche iluminacion gradas {yr_cur - 1}",
                f"{club_disp} calentamiento previo vestidor {yr_cur}",
                f"{club_disp} sesion entrenamiento jugadores {yr_cur - 1}",
            ]
        )
        _log(
            log_cb,
            f"[B-Roll Cooldown Guard] Pool fresco ({est_fresh_pool}/{target_clips}) abaixo de 65% -> forçando busca expandida com sinônimos...",
        )
        for sq in synonym_queries:
            check_cancelled(cancel_token)
            if len(fresh_cached) + sum(len(g) for g in clips_by_source) >= min_fresh_goal + 2:
                break
            cands = _search_safe_youtube_videos(
                sq,
                required_anchors=required_anchors,
                club_profile=club_profile,
                is_womens_story=is_womens_story,
                max_candidates=25,
                skip_video_ids=used_video_ids,
                log_cb=log_cb,
                cancel_token=cancel_token,
            )
            for c in cands[:2]:
                check_cancelled(cancel_token)
                if c["id"] in used_video_ids:
                    continue
                used_video_ids.add(c["id"])
                src_idx = source_counter
                source_counter += 1
                dst = raw_dir / f"exp_{src_idx:02d}_{slugify(c['id'])}.mp4"
                dl = _download_source_segment(c, dst, offset_shift_sec=dl_offset_shift + 24, log_cb=log_cb, cancel_token=cancel_token)
                if not dl or not dl.exists():
                    continue
                sliced = _slice_clean_vertical_clips(
                    source_video=dl,
                    video_info=c,
                    clips_dir=clips_dir,
                    prefix=f"e{src_idx:02d}",
                    max_clips=2,
                    min_spacing_sec=15.0,
                    clip_dur_sec=4.2,
                    log_cb=log_cb,
                    cancel_token=cancel_token,
                )
                try:
                    dl.unlink(missing_ok=True)
                except Exception:
                    pass
                if sliced:
                    _log(
                        log_cb,
                        f"[B-Roll Expandido] +1 fonte inédita ({c.get('upload_date', '?')} • '{c['title'][:40]}'): {len(sliced)} clipe(s)",
                    )
                    clips_by_source.append(sliced)
                    break

    # Intercala round-robin entre todas as fontes novas antes da auditoria Vision
    interleaved_new: list[dict[str, Any]] = []
    for round_i in range(2):
        for grp in clips_by_source:
            if round_i < len(grp):
                interleaved_new.append(grp[round_i])

    # Auditoria visual semântica em 1 chamada (Gemini 2.5 Flash Vision) sobre os keyframes novos
    check_cancelled(cancel_token)
    audited_new: list[dict[str, Any]] = []
    if interleaved_new:
        if progress_cb:
            progress_cb(0.29, "Auditando cenas B-Roll novas no Gemini 2.5 Flash Vision...")
        audited_new = audit_broll_clips_gemini_vision(
            clips=interleaved_new,
            club_profile=club_profile,
            broll_dir=broll_dir,
            config=config,
            is_womens_story=is_womens_story,
            log_cb=log_cb,
        )
        _save_approved_clips_to_broll_cache(club_slug, audited_new, log_cb=log_cb)
        for c_new in audited_new:
            c_new["mediaId"] = canonical_media_id(c_new)
            c_new["_inCooldown"] = False
            c_new["_wasLastBeat01"] = False
            c_new["_useCount"] = 0
            c_new["_lastUsedAt"] = ""
            c_new["videoStartOffsetSec"] = 0.0

    # Combina clipes novos recém-auditados (prioridade máxima) + cache fora de cooldown + cache LRU!
    combined = audited_new + cached_clips
    combined = [c for c in combined if int(c.get("ageDays") or 0) <= MAX_BROLL_AGE_DAYS]

    distinct_sources = len({c.get("sourceId") for c in combined})
    fresh_total = sum(1 for c in combined if not c.get("_inCooldown"))
    _log(
        log_cb,
        f"[B-Roll] Pool final auditado: {len(combined)} clipe(s) ({len(audited_new)} novo(s) + {len(cached_clips)} cache · {fresh_total} fora de cooldown) "
        f"de {distinct_sources} fonte(s) distinta(s) • 0 clipes > 24 meses!",
    )
    return combined
