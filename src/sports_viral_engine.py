"""Sports Viral Engine (65s • 9:16) — Fábrica TK.

Motor de alta retenção estilo @yaguilas1 para vídeos verticais esportivos (62–68s, 1080x1920@30fps):
1. Coleta notícias quentes do dia via RSS reais (ESPN Deportes MX, Mediotiempo, Récord, ESPN/CBS Sports US)
   ou pauta manual colada pelo usuário.
2. Reescreve a pauta via Gemini Flash API em 175–195 palavras divididas em 18–24 beats visuais
   (2,5–3,5s por corte), gancho explosivo 0–3s sem cumprimentos, card de debate em tela dividida
   (`versus_card`) e pergunta polêmica de fechamento.
3. Coleta 20+ fotos reais editoriais de alta resolução com controle rigoroso de qualidade:
   - Resolução mínima obrigatória: largura >= 1000px E altura >= 650px (zero thumbnails).
   - Blacklist estrita de domínios sujos (YouTube/ytimg, TikTok, bancos com marca d'água, Pinterest).
   - Filtro anti-borrão OpenCV (variância do Laplaciano >= 60).
   - Detecção facial OpenCV (YuNet FaceDetectorYN / Haar fallback) gerando `focusX`, `focusY` e
     `layoutMode` (`fullscreen_face` vs `framed_cinema`) para nunca cortar rostos nem esticar fotos 16:9.
4. Sintetiza TODA a narração em UMA ÚNICA chamada ao Gemini Flash TTS (`Puck` ou `Charon`) para
   100% de consistência de timbre do 0 ao 66s, ajusta ritmo com FFmpeg `atempo` (trava 62–68s) e
   alinha cada beat e palavra com `faster-whisper` (`base` CPU) — fallback por pausas se offline.
5. Renderiza a composição Remotion `SportsViral65s` com `framed_cinema` / `fullscreen_face`,
   whip-pan/zoom-punch com motion blur, tela dividida de debate guiada por rosto, badge de plantão,
   legendas cinéticas, SFX sincronizados e trilha esportiva a ~12%.
"""

from __future__ import annotations

import base64
import concurrent.futures
import difflib
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import wave
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote_plus, urljoin, urlparse

import cv2
import feedparser
import numpy as np
import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageStat

from src import BASE_DIR, normalize_text, slugify
from src.cancel_control import (
    CancellationToken,
    JobCancelledError,
    check_cancelled,
    kill_process_tree,
    run_cancellable_subprocess,
)
from src.club_profiles import (
    format_club_profile_for_script_prompt,
    format_editorial_dna_for_qa,
    get_league_trusted_domains,
    resolve_club_profile,
)
from src.entity_photo_resolver import (
    ENTITY_CACHE_ROOT,
    VideoImageDedupRegistry,
    normalize_source_url,
    resolve_contextual_editorial_photos,
    resolve_verified_article_fallback_photos,
    resolve_verified_entities_batch,
    sha256_file,
)
from src.llm_client import call_gemini_vision, generate_text_llm, load_gemini_api_key
from src.sports_news_fetcher import (
    MIN_FULL_TEXT_CHARS,
    enrich_whitelisted_article,
    fetch_trusted_sports_news,
    record_recent_topic,
)
from src.tts_subtitles import normalize_text_for_tts
from src.video_broll_fetcher import (
    BROLL_CACHE_ROOT,
    MAX_BROLL_AGE_DAYS,
    compute_clip_cooldown_info,
    fetch_sports_video_broll,
    is_festive_celebration_clip,
    is_serious_or_mourning_beat,
    load_club_media_history,
    mark_broll_cache_clips_used,
    record_club_media_usage,
    validate_video_offset_sec,
)
from src.video_qa_reviewer import review_rendered_video_qa
from src.voice_studio import (
    _estimate_word_timings,
    generate_sports_sfx_pack,
    generate_sports_tension_bed,
    synthesize_pro_voice,
)

try:
    from ddgs import DDGS

    _DDGS_NEW_API = True
except ImportError:  # pragma: no cover
    try:
        from duckduckgo_search import DDGS  # type: ignore

        _DDGS_NEW_API = False
    except ImportError:
        DDGS = None  # type: ignore
        _DDGS_NEW_API = True

SPORTS_OUTPUT_ROOT = BASE_DIR / "output" / "sports_viral"
REMOTION_DIR = BASE_DIR / "remotion_studio"
REMOTION_PUBLIC_JOBS = REMOTION_DIR / "public" / "jobs"
YUNET_MODEL_PATH = BASE_DIR / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)

# Limites estritos de qualidade visual
MIN_IMG_WIDTH = 1000
MIN_IMG_HEIGHT = 650
MIN_SHARPNESS_LAPLACIAN = 60.0
MIN_ASPECT_RATIO = 0.42
MAX_ASPECT_RATIO = 2.35

NEGATIVE_SEARCH_SUFFIX = "-youtube -thumbnail -meme -logo -escudo"

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float, str], None]

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en-US;q=0.8,en;q=0.7",
}

IMAGE_HEADERS = {
    "User-Agent": HTTP_HEADERS["User-Agent"],
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}

# ==================== PRESETS DE CANAIS / LIGAS ====================
SPORTS_PRESETS: dict[str, dict[str, Any]] = {
    "Club América": {
        "id": "ligamx_america",
        "lang": "es-MX",
        "league": "LIGA MX",
        "badge": "ÚLTIMA HORA • LIGA MX",
        "focus": "Club América (Águilas de Coapa, fichajes, rumores y polémica Liga MX)",
        "primary_color": "#FACC15",
        "secondary_color": "#0A2463",
        "accent_color": "#FACC15",
        "keywords": [
            "américa",
            "america",
            "águilas",
            "aguilas",
            "coapa",
            "jardine",
            "henry martín",
            "henry martin",
            "malagón",
            "malagon",
            "fidalgo",
            "zendejas",
            "azteca",
            "clásico",
            "clasico",
            "fichaje",
            "refuerzo",
            "tricampeón",
            "liga mx",
        ],
        "rss_urls": [],
        "fallback_queries": [
            '"Club America" match action stadium photo Liga MX',
            '"Estadio Azteca" crowd night match photo',
            '"Club America" fans stadium crowd photo Liga MX',
            '"Club America" training session Coapa pitch photo',
            '"Club America" team huddle field photo Liga MX',
            '"Club America" press conference microphone photo Liga MX',
        ],
        "title_hashtags": ["#ClubAmerica", "#LigaMX", "#Shorts"],
        "default_hashtags": [
            "#ClubAmerica",
            "#Aguilas",
            "#LigaMX",
            "#Coapa",
            "#Fichajes",
            "#FutbolMexicano",
        ],
    },
    "Chivas": {
        "id": "ligamx_chivas",
        "lang": "es-MX",
        "league": "LIGA MX",
        "badge": "ÚLTIMA HORA • LIGA MX",
        "focus": "Chivas de Guadalajara (El Rebaño Sagrado, Verde Valle, fichajes y polémica Liga MX)",
        "primary_color": "#DC2626",
        "secondary_color": "#1E3A8A",
        "accent_color": "#FACC15",
        "keywords": [
            "chivas",
            "guadalajara",
            "rebaño",
            "rebano",
            "akron",
            "verde valle",
            "piojo alvarado",
            "alvarado",
            "chicharito",
            "rangel",
            "amaury vergara",
            "chivahermanos",
            "liga mx",
            "fichaje",
            "refuerzo",
        ],
        "rss_urls": [],
        "fallback_queries": [
            '"Chivas Guadalajara" match action stadium photo Liga MX',
            '"Estadio Akron" crowd night match photo Guadalajara',
            '"Chivas" Verde Valle training pitch photo',
            '"Chivas" press conference photo Liga MX',
            '"Chivas" fans stadium crowd photo',
        ],
        "title_hashtags": ["#Chivas", "#LigaMX", "#Shorts"],
        "default_hashtags": [
            "#Chivas",
            "#RebanoSagrado",
            "#LigaMX",
            "#Chivahermanos",
            "#Fichajes",
            "#FutbolMexicano",
        ],
    },
    "Cruz Azul": {
        "id": "ligamx_cruzazul",
        "lang": "es-MX",
        "league": "LIGA MX",
        "badge": "ÚLTIMA HORA • LIGA MX",
        "focus": "Cruz Azul (La Máquina, La Noria, fichajes, crisis y polémica Liga MX)",
        "primary_color": "#0284C7",
        "secondary_color": "#DC2626",
        "accent_color": "#FACC15",
        "keywords": [
            "cruz azul",
            "máquina",
            "maquina",
            "celestes",
            "la noria",
            "noria",
            "kevin mier",
            "sepúlveda",
            "sepulveda",
            "sangre azul",
            "cementeros",
            "liga mx",
            "fichaje",
            "refuerzo",
        ],
        "rss_urls": [],
        "fallback_queries": [
            '"Cruz Azul" stadium pitch night match photo Liga MX',
            '"Cruz Azul" fans stadium crowd photo Liga MX',
            '"Cruz Azul" La Noria training pitch photo',
            '"Cruz Azul" team huddle field photo Liga MX',
            '"Cruz Azul" press conference photo Liga MX',
            '"Estadio Ciudad de los Deportes" Cruz Azul crowd photo',
        ],
        "title_hashtags": ["#CruzAzul", "#LigaMX", "#Shorts"],
        "default_hashtags": [
            "#CruzAzul",
            "#LaMaquina",
            "#LigaMX",
            "#SangreAzul",
            "#Fichajes",
            "#FutbolMexicano",
        ],
    },
    "LA Lakers": {
        "id": "nba_lakers",
        "lang": "en-US",
        "league": "NBA",
        "badge": "BREAKING • NBA",
        "focus": "Los Angeles Lakers (NBA rumors, trades, roster drama, Laker Nation)",
        "primary_color": "#FDB927",
        "secondary_color": "#552583",
        "accent_color": "#FDB927",
        "keywords": [
            "lakers",
            "los angeles lakers",
            "lebron",
            "lebron james",
            "luka",
            "luka doncic",
            "austin reaves",
            "jj redick",
            "redick",
            "pelinka",
            "crypto.com arena",
            "purple and gold",
            "nba",
            "trade",
            "rumor",
            "injury",
        ],
        "rss_urls": [],
        "fallback_queries": [
            '"Los Angeles Lakers" game action court photo NBA',
            '"Crypto.com Arena" Lakers crowd photo NBA',
            '"Los Angeles Lakers" huddle team court photo NBA',
            '"Los Angeles Lakers" practice facility shootaround photo NBA',
            '"NBA" press conference microphone interview photo',
        ],
        "title_hashtags": ["#Lakers", "#NBA", "#Shorts"],
        "default_hashtags": [
            "#Lakers",
            "#LakerNation",
            "#NBA",
            "#NBARumors",
            "#PurpleAndGold",
            "#NBANews",
        ],
    },
    "Dallas Cowboys": {
        "id": "nfl_cowboys",
        "lang": "en-US",
        "league": "NFL",
        "badge": "BREAKING • NFL",
        "focus": "Dallas Cowboys (NFL rumors, contracts, locker room drama, Cowboys Nation)",
        "primary_color": "#38BDF8",
        "secondary_color": "#041E42",
        "accent_color": "#FACC15",
        "keywords": [
            "cowboys",
            "dallas cowboys",
            "dallas",
            "dak",
            "dak prescott",
            "ceedee lamb",
            "micah parsons",
            "jerry jones",
            "frisco",
            "at&t stadium",
            "nfc east",
            "nfl",
            "trade",
            "contract",
            "injury",
        ],
        "rss_urls": [],
        "fallback_queries": [
            '"Dallas Cowboys" stadium crowd photo NFL',
            '"AT&T Stadium" Cowboys night game photo NFL',
            '"Dallas Cowboys" players tunnel stadium photo NFL',
            '"Dallas Cowboys" practice field Frisco photo NFL',
            '"NFL" sideline stadium wide shot photo',
        ],
        "title_hashtags": ["#DallasCowboys", "#NFL", "#Shorts"],
        "default_hashtags": [
            "#DallasCowboys",
            "#CowboysNation",
            "#NFL",
            "#NFLNews",
            "#NFLRumors",
            "#AmericasTeam",
        ],
    },
    "Custom": {
        "id": "custom",
        "lang": "es-MX",
        "league": "DEPORTES",
        "badge": "ÚLTIMA HORA • DEPORTES",
        "focus": "Noticias y rumores deportivos",
        "primary_color": "#FACC15",
        "secondary_color": "#1D4ED8",
        "accent_color": "#FACC15",
        "keywords": [],
        "rss_urls": [],
        "fallback_queries": [],
        "title_hashtags": ["#Deportes", "#Shorts"],
        "default_hashtags": [
            "#Deportes",
            "#UltimaHora",
            "#Fichajes",
            "#Rumores",
            "#Futbol",
            "#Shorts",
        ],
    },
}

# Aliases de retrocompatibilidade para chamadas antigas / scripts
_PRESET_ALIASES: dict[str, str] = {
    "Liga MX — Club América (ES-MX)": "Club América",
    "Liga MX — Chivas / Cruz Azul (ES-MX)": "Chivas",
    "NFL / NBA — Rumors & Drama (EN-US)": "LA Lakers",
}

PRESET_NAMES = list(SPORTS_PRESETS.keys())

LOW_VALUE_TITLE_PATTERNS = (
    "how to watch",
    "where to watch",
    "live stream",
    "tv channel",
    "what channel",
    "donde ver",
    "a que hora",
    "quien transmite",
    "que canal transmite",
    "por que canal",
    "horario y canal",
    "horario y transmision",
    "horario y donde",
    "canal y horario",
    "canal y hora",
    "en vivo:",
    "en vivo hoy",
    "ver en vivo",
    "minuto a minuto",
    "momios",
    "apuestas",
    "pronostico",
    "odds",
    "betting",
    "fantasy start",
    "best bets",
    "parlay",
    "promo code",
)

VIRAL_BOOST_TOKENS = (
    "bomba",
    "bombazo",
    "fichaje",
    "refuerzo",
    "rumor",
    "traicion",
    "polemica",
    "escandalo",
    "salida",
    "adios",
    "despedido",
    "renuncia",
    "lesion",
    "millones",
    "oferta",
    "europa",
    "regreso",
    "trade",
    "blockbuster",
    "drama",
    "fired",
    "benched",
    "shocking",
    "massive",
    "contract",
    "extension",
    "feud",
    "suspended",
    "breaking",
    "deal",
)

# Blacklist rigorosa de domínios sujos (thumbnails YouTube/TikTok, bancos com marca d'água, Pinterest)
BLOCKED_IMAGE_DOMAINS = (
    "ytimg.com",
    "youtube.com",
    "youtu.be",
    "tiktokcdn",
    "tiktok.com",
    "shutterstock.com",
    "shutterstock.",
    "gettyimages.com",
    "gettyimages.",
    "alamy.com",
    "alamy.",
    "istockphoto.com",
    "istockphoto.",
    "123rf.com",
    "123rf.",
    "dreamstime.com",
    "dreamstime.",
    "depositphotos.com",
    "depositphotos.",
    "vecteezy.com",
    "vecteezy.",
    "pinterest.com",
    "pinterest.",
    "pinimg.com",
    "stock.adobe.com",
    "freepik.com",
    "agefotostock.",
    "bigstockphoto.",
    "canstockphoto.",
    "pond5.",
    "wireimage.",
    "megapixl.",
    "pngtree.com",
    "pngwing.com",
    "cleanpng.com",
    "seekpng.com",
    "klipartz.com",
    "clipart",
    "imgflip.com",
    "tenor.com",
    "giphy.com",
    "facebook.com",
    "instagram.com",
    "amazon.",
    "mercadolibre.",
    "ebay.",
    "etsy.",
    "aliexpress.",
    "walmart.",
    "redbubble.",
    "teepublic.",
    "blogspot.",
    "tumblr.com",
)

TRUSTED_SPORTS_DOMAINS = (
    "espncdn.com",
    "espn.com",
    "mediotiempo.com",
    "record.com.mx",
    "foxsports.com",
    "clarosports.com",
    "tvazteca.com",
    "marca.com",
    "as.com",
    "goal.com",
    "cbssports.com",
    "cbsistatic.com",
    "nba.com",
    "nfl.com",
    "static.www.nfl.com",
    "si.com",
    "bleacherreport.com",
    "usatoday.com",
    "gannett-cdn.com",
    "apnews.com",
    "reuters.com",
    "ligamx.net",
    "clubamerica.com.mx",
    "chivasdecorazon.com.mx",
    "cruzazulfc.com.mx",
    "sdpnoticias.com",
    "elfinanciero.com.mx",
    "milenio.com",
    "eluniversal.com.mx",
    "debate.com.mx",
    "soyfutbol.com",
    "bolavip.com",
    "juanfutbol.com",
)

BANNED_URL_TOKENS = (
    "logo",
    "icon",
    "favicon",
    "sprite",
    "avatar",
    "placeholder",
    "default-image",
    "escudo",
    "vector",
    "clipart",
    "jersey-for-sale",
    "playera-venta",
    "mockup",
    "badge",
    "1x1",
    "pixel.gif",
    "blank.",
    ".svg",
    "lh3.googleusercontent.com/j6_cofbogxhri",
    "googleusercontent.com/news",
    "painting",
    "portrait_of_",
    "holbein",
    "collage",
    "thumbnail",
    "miniatura",
    "meme",
    "flyer",
    "infografia",
    "cartel",
    "wallpapers",
    "wallpaper",
    "chatgpt-",
    "chatgpt_",
    "dall-e",
    "dalle-",
    "midjourney",
    "ideogram",
    "ai-generated",
    "generada-por-ia",
    "imagen-ia",
)

VALID_TRANSITIONS = ("whip_left", "whip_right", "zoom_punch", "flash_cut")

_WHISPER_MODEL_CACHE: Any = None


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def resolve_preset_config(
    preset_name: str,
    custom_topic: str = "",
    custom_lang: str = "es-MX",
) -> dict[str, Any]:
    """Resolve a configuração efetiva de um preset (incluindo Custom com time/liga livre)."""
    resolved_name = _PRESET_ALIASES.get(preset_name, preset_name)
    base = dict(SPORTS_PRESETS.get(resolved_name) or SPORTS_PRESETS[PRESET_NAMES[0]])
    if resolved_name != "Custom":
        return base

    topic = (custom_topic or "").strip() or "Club América Liga MX"
    lang = "en-US" if (custom_lang or "").lower().startswith("en") else "es-MX"
    q_enc = quote_plus(topic)
    if lang == "en-US":
        badge = f"BREAKING • {topic.upper()[:18]}"
        rss_urls = [
            (
                f"ESPN / CBS ({topic})",
                f"https://news.google.com/rss/search?q=(site:espn.com+OR+site:cbssports.com+OR+site:bleacherreport.com)+{q_enc}+when:5d&hl=en-US&gl=US&ceid=US:en",
            ),
            (
                f"Google News ({topic})",
                f"https://news.google.com/rss/search?q={q_enc}+sports+news+when:4d&hl=en-US&gl=US&ceid=US:en",
            ),
            ("ESPN Top Sports", "https://www.espn.com/espn/rss/news"),
        ]
        hashtags = [
            f"#{re.sub(r'[^A-Za-z0-9]', '', topic)[:18] or 'Sports'}",
            "#BreakingNews",
            "#SportsRumors",
            "#SportsTalk",
            "#TrendingSports",
            "#Highlights",
        ]
        fallbacks = [
            f'"{topic}" players game action photo',
            f'"{topic}" head coach press conference photo',
            f'"{topic}" fans stadium crowd photo',
            f'"{topic}" team celebration match photo',
            f'"{topic}" training practice photo',
            f'"{topic}" stadium night game crowd photo',
        ]
    else:
        badge = f"ÚLTIMA HORA • {topic.upper()[:16]}"
        rss_urls = [
            (
                f"Mediotiempo / Récord / ESPN MX ({topic})",
                f"https://news.google.com/rss/search?q=(site:mediotiempo.com+OR+site:record.com.mx+OR+site:espn.com.mx)+{q_enc}+when:5d&hl=es-419&gl=MX&ceid=MX:es-419",
            ),
            (
                f"Google News ({topic})",
                f"https://news.google.com/rss/search?q={q_enc}+noticias+futbol+when:4d&hl=es-419&gl=MX&ceid=MX:es-419",
            ),
            ("ESPN Deportes MX", "https://www.espn.com.mx/espn/rss/futbol/noticias"),
        ]
        tag_slug = re.sub(r"[^A-Za-z0-9]", "", normalize_text(topic).title())[:18] or "Deportes"
        hashtags = [f"#{tag_slug}", "#UltimaHora", "#Fichajes", "#Futbol", "#Rumores", "#TikTokDeportes"]
        fallbacks = [
            f'"{topic}" jugadores partido foto oficial',
            f'"{topic}" director tecnico conferencia prensa foto',
            f'"{topic}" estadio aficion partido noche foto',
            f'"{topic}" entrenamiento jugadores equipo foto',
            f'"{topic}" celebracion gol cancha foto',
            f'"{topic}" estadio lleno publico foto',
        ]

    base.update(
        {
            "id": f"custom_{slugify(topic)[:20]}",
            "lang": lang,
            "league": topic.upper()[:18],
            "badge": badge,
            "focus": topic,
            "keywords": [tok for tok in normalize_text(topic).split() if len(tok) >= 3],
            "rss_urls": rss_urls,
            "fallback_queries": fallbacks,
            "default_hashtags": hashtags,
        }
    )
    return base


# ==================== 1. COLETA DE NOTÍCIAS QUENTES (RSS REAL) ====================
def _parse_date_ts(raw_date: str) -> float:
    if not raw_date:
        return 0.0
    raw = raw_date.strip()
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


def _extract_rss_entry_image(entry: Any) -> str:
    for m in entry.get("media_content") or []:
        u = m.get("url")
        if isinstance(u, str) and u.startswith("http"):
            return u
    for m in entry.get("media_thumbnail") or []:
        u = m.get("url")
        if isinstance(u, str) and u.startswith("http"):
            return u
    for enc in entry.get("enclosures") or []:
        u = enc.get("href") or enc.get("url")
        if isinstance(u, str) and u.startswith("http") and ("image" in str(enc.get("type") or "image")):
            return u
    return ""


def fetch_hot_sports_news(
    preset_name: str,
    custom_topic: str = "",
    custom_lang: str = "es-MX",
    limit: int = 10,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Buscas 2.0: Busca até `limit` notícias esportivas recentes (Tier 1/2), com convergência de fontes,
    sinal de insiders/X, score viral v2, memória anti-repetição (4 dias) e Juiz Editorial LLM.
    """
    cfg = resolve_preset_config(preset_name, custom_topic=custom_topic, custom_lang=custom_lang)
    club_profile = resolve_club_profile(cfg, custom_topic=custom_topic)
    return fetch_trusted_sports_news(
        preset_cfg=cfg,
        club_profile=club_profile,
        limit=limit,
        is_blocked_img_fn=_is_blocked_image_url,
        config=config,
        log_cb=log_cb,
    )


def enrich_news_article(
    article: dict[str, Any],
    preset_cfg: dict[str, Any] | None = None,
    club_profile: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """Raspa texto editorial completo da matéria garantindo domínio confiável da whitelist."""
    lang = str((preset_cfg or {}).get("lang") or (club_profile or {}).get("language") or "es-MX")
    league = str((preset_cfg or {}).get("league") or (club_profile or {}).get("league") or "LIGA MX")
    allowed_domains = list(
        (club_profile or {}).get("trusted_domains")
        or get_league_trusted_domains(lang=lang, league=league)
    )
    return enrich_whitelisted_article(
        article=article,
        allowed_domains=allowed_domains,
        is_blocked_img_fn=_is_blocked_image_url,
        log_cb=log_cb,
    )


_SPANISH_DIACRITIC_CHARS = set("áéíóúüñÁÉÍÓÚÜÑ")

# Mapa determinístico de palavras inequívocas do espanhol esportivo que nunca existem sem tilde/ñ nesse sentido
_SPANISH_UNAMBIGUOUS_ACCENTS: dict[str, str] = {
    "futbol": "fútbol",
    "despues": "después",
    "tambien": "también",
    "todavia": "todavía",
    "ademas": "además",
    "segun": "según",
    "aqui": "aquí",
    "asi": "así",
    "tecnico": "técnico",
    "tecnicos": "técnicos",
    "mexico": "México",
    "maquina": "Máquina",
    "aficion": "afición",
    "decision": "decisión",
    "lesion": "lesión",
    "lesiones": "lesiones",
    "campeon": "campeón",
    "bicampeon": "bicampeón",
    "tricampeon": "tricampeón",
    "subcampeon": "subcampeón",
    "charrua": "charrúa",
    "rendiria": "rendiría",
    "podria": "podría",
    "deberia": "debería",
    "seria": "sería",
    "habia": "había",
    "estaria": "estaría",
    "volveria": "volvería",
    "llegaria": "llegaría",
    "saldria": "saldría",
    "tendria": "tendría",
    "ultimo": "último",
    "ultima": "última",
    "ultimos": "últimos",
    "ultimas": "últimas",
    "proximo": "próximo",
    "proxima": "próxima",
    "numero": "número",
    "dificil": "difícil",
    "facil": "fácil",
    "exito": "éxito",
    "polemica": "polémica",
    "polemico": "polémico",
    "clasico": "clásico",
    "olimpico": "olímpico",
    "historico": "histórico",
    "historica": "histórica",
    "tactico": "táctico",
    "tactica": "táctica",
    "fisico": "físico",
    "fisica": "física",
    "aereo": "aéreo",
    "area": "área",
    "periodo": "período",
    "vinculo": "vínculo",
    "opcion": "opción",
    "incorporacion": "incorporación",
    "temporada": "temporada",
    "anotacion": "anotación",
    "evaluacion": "evaluación",
    "renovacion": "renovación",
    "negociacion": "negociación",
    "situacion": "situación",
    "confirmacion": "confirmación",
    "atletico": "Atlético",
    "tucuman": "Tucumán",
    "penarol": "Peñarol",
    "raul": "Raúl",
    "gutierrez": "Gutiérrez",
    "gimenez": "Giménez",
    "martinez": "Martínez",
    "rodriguez": "Rodríguez",
    "hernandez": "Hernández",
    "fernandez": "Fernández",
    "sanchez": "Sánchez",
    "gonzalez": "González",
    "lopez": "López",
    "perez": "Pérez",
    "ramirez": "Ramírez",
    "vazquez": "Vázquez",
    "banos": "Baños",
    "azcarraga": "Azcárraga",
    "larcamon": "Larcamón",
    "sepulveda": "Sepúlveda",
    "malagon": "Malagón",
    "alvaro": "Álvaro",
    "angel": "Ángel",
    "martin": "Martín",
    "jose": "José",
    "andres": "Andrés",
    "nicolas": "Nicolás",
    "agustin": "Agustín",
    "sebastian": "Sebastián",
    "cesar": "César",
    "adrian": "Adrián",
    "ruben": "Rubén",
    "gibran": "Gibrán",
    "julian": "Julián",
    "diego": "Diego",
    "peru": "Perú",
    "ordenes": "órdenes",
    "mas": "más",
}

_MASCULINE_NOUNS_FOR_APOCOPE = (
    r"(?:a[ñn]os|goles|partidos|t[ií]tulos|meses|d[ií]as|millones|minutos|puntos|encuentros|torneos|clubes|jugadores|trofeos|campeonatos)"
)


def _match_case(src_tok: str, repl: str) -> str:
    if src_tok.isupper():
        return repl.upper()
    if src_tok[0].isupper():
        return repl[0].upper() + repl[1:]
    return repl


def _ensure_spanish_question_marks(text: str) -> str:
    """Garante `¿` inicial em qualquer frase/oração que termine com `?` em espanhol (ex.: 'Rendiría en su nuevo club?' -> '¿Rendiría en su nuevo club?')."""
    if "?" not in text:
        return text
    # Divide por fim de frase mantendo delimitadores
    parts = re.split(r"(?<=[.!])\s+", text)
    fixed_parts: list[str] = []
    for seg in parts:
        s = seg.strip()
        if s.endswith("?") and "¿" not in s:
            # Se houver dois pontos antes da pergunta (ex.: 'Afición celeste: creen que...?'), abre `¿` logo após os dois pontos
            if ":" in s:
                head, tail = s.rsplit(":", 1)
                tail_s = tail.strip()
                if tail_s and not tail_s.startswith("¿"):
                    s = f"{head}: ¿{tail_s}"
            else:
                s = f"¿{s}"
        fixed_parts.append(s)
    return " ".join(fixed_parts)


def _fix_spanish_orthography(text: str) -> str:
    """
    Corrige erros clássicos de ortografia espanhola (RAE: fue/fui/dio/vio sem acento,
    `anos` -> `años`, apócope `treinta y uno años` -> `treinta y un años`, `¿` ausente,
    gentílicos e palavras esportivas inequívocas sem tilde).
    """
    if not text:
        return text
    out = text
    replacements = [
        (r"\bFUÉ\b", "FUE"),
        (r"\bFué\b", "Fue"),
        (r"\bfué\b", "fue"),
        (r"\bFUÍ\b", "FUI"),
        (r"\bfuí\b", "fui"),
        (r"\bDIÓ\b", "DIO"),
        (r"\bDió\b", "Dio"),
        (r"\bdió\b", "dio"),
        (r"\bVIÓ\b", "VIO"),
        (r"\bVió\b", "Vio"),
        (r"\bvió\b", "vio"),
        (r"\bTÍ\b", "TI"),
        (r"\btí\b", "ti"),
    ]
    for pat, repl in replacements:
        out = re.sub(pat, repl, out)

    # Gentílicos e deformações conhecidas
    out = re.sub(r"\bCharr[uú]da\b", "Charrúa", out)
    out = re.sub(r"\bcharr[uú]da\b", "charrúa", out)
    out = re.sub(r"\bCHARR[UÚ]DA\b", "CHARRÚA", out)

    # `anos` sem ñ em contexto esportivo/idade -> `años`
    out = re.sub(r"\bANOS\b", "AÑOS", out)
    out = re.sub(r"\bAnos\b", "Años", out)
    out = re.sub(r"\banos\b", "años", out)

    # Concordância de gênero estrita para "La Máquina" (SEMPRE feminino em espanhol: bicampeona / tricampeona / campeona!)
    def _fem_campeona(m: re.Match[str]) -> str:
        prefix = m.group(1)
        word = m.group(2)
        if word.isupper():
            return prefix + re.sub(r"[OÓ]N$", "ONA", word)
        return prefix + re.sub(r"[oó]n$", "ona", word)

    out = re.sub(
        r"\b(La\s+M[aá]quina\s+)((?:bi|tri)?campe[oó]n)\b",
        _fem_campeona,
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"\b(La\s+M[aá]quina\b[^.!?]{0,140}?\b(?:como|es|fue|ser|siendo|consagrarse|coronarse|salir|llegar|mantenerse|actual|vigente)\s+)((?:bi|tri)?campe[oó]n)\b",
        _fem_campeona,
        out,
        flags=re.IGNORECASE,
    )

    # Apócope obrigatória em espanhol antes de substantivo masculino (`treinta y uno años` -> `treinta y un años`)
    out = re.sub(
        rf"\b(treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa)\s+y\s+uno(\s+{_MASCULINE_NOUNS_FOR_APOCOPE})\b",
        r"\1 y un\2",
        out,
        flags=re.IGNORECASE,
    )
    out = re.sub(
        rf"\bveintiuno(\s+{_MASCULINE_NOUNS_FOR_APOCOPE})\b",
        r"veintiún\1",
        out,
        flags=re.IGNORECASE,
    )

    # Restaura tildes/ñ em palavras inequívocas do espanhol esportivo (exceto `mas` que só acentuamos se não for conjunção adversativa rara)
    def _restore_word_accent(m: re.Match[str]) -> str:
        tok = m.group(0)
        low = tok.lower()
        if low == "mas":
            return _match_case(tok, "más")
        if low in _SPANISH_UNAMBIGUOUS_ACCENTS:
            target = _SPANISH_UNAMBIGUOUS_ACCENTS[low]
            # Se o dicionário indica nome próprio capitalizado (ex.: México, Atlético, Tucumán), preserva maiúscula
            if target[0].isupper() and not tok.isupper():
                return target
            return _match_case(tok, target)
        return tok

    out = re.sub(r"\b[A-Za-z]{3,}\b", _restore_word_accent, out)
    out = _ensure_spanish_question_marks(out)
    return out


def _spanish_diacritic_ratio(texts: list[str]) -> float:
    """Retorna a fração de palavras contendo diacríticos espanhóis (`áéíóúüñ`) no conjunto de textos."""
    words = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{2,}", " ".join(texts or []))
    if not words:
        return 0.0
    accented = sum(1 for w in words if any(ch in _SPANISH_DIACRITIC_CHARS for ch in w))
    return accented / float(len(words))


def _levenshtein_is_one(a: str, b: str) -> bool:
    """Retorna True se a distância de edição entre `a` e `b` for exatamente 1 (inserção/remoção/substituição)."""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    short, long = (a, b) if la < lb else (b, a)
    i = j = diffs = 0
    while i < len(short) and j < len(long):
        if short[i] == long[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _reconcile_script_with_article_spelling(
    beats: list[dict[str, Any]],
    article: dict[str, Any],
    log_cb: LogCallback | None = None,
) -> None:
    """
    Revisa grafia, acentos e nomes próprios nos beats contra o texto original da matéria antes do TTS:
    1) Restaura diacríticos exatos da matéria em palavras >= 4 letras (ex.: 'despues' -> 'después',
       'Atletico' -> 'Atlético', 'Tucuman' -> 'Tucumán', 'limito' -> 'limitó', 'consagro' -> 'consagró').
    2) Corrige nomes próprios deformados comparando pares capitalizados da matéria (ex.: 'Atletico Tucumanian' -> 'Atlético Tucumán').
    3) Corrige erros de 1 letra em gentílicos/nomes próprios da matéria (ex.: 'charrúda' -> 'charrúa').
    """
    source_blob = f"{article.get('title') or ''} {article.get('summary') or ''} {article.get('full_text') or ''}"
    src_words = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{4,}", source_blob)
    if not src_words:
        return

    # Palavras ambíguas que podem existir com ou sem acento dependendo do tempo verbal/função — só restauramos acento de palavras sem forma ambígua
    ambiguous_norms = {
        "esta", "este", "esto", "como", "cuando", "donde", "quien", "cual", "porque",
        "solo", "sobre", "entre", "para", "hacia", "hasta", "paso", "llevo", "llego",
        "gano", "jugo", "marco", "tomo", "dejo", "salio", "hablo", "entro", "busco",
        "quedo", "volvio", "sigue", "pudo", "hizo", "tuvo", "sera", "esta", "estara",
    }

    # Mapeia forma normalizada -> grafia oficial da matéria (priorizando versão acentuada/capitalizada)
    src_by_norm: dict[str, str] = {}
    src_has_unaccented: set[str] = set()
    for w in src_words:
        nw = normalize_text(w)
        has_dia = any(ch in _SPANISH_DIACRITIC_CHARS for ch in w)
        if not has_dia:
            src_has_unaccented.add(nw)
        if nw not in src_by_norm:
            src_by_norm[nw] = w
        else:
            prev = src_by_norm[nw]
            prev_dia = any(ch in _SPANISH_DIACRITIC_CHARS for ch in prev)
            if (has_dia and not prev_dia) or (w[0].isupper() and not prev[0].isupper() and has_dia == prev_dia):
                src_by_norm[nw] = w

    # Extrai bigramas de nomes próprios capitalizados da matéria (ex.: "Atlético Tucumán", "Pedro Troglio", "Diego Aguirre")
    proper_bigrams: list[tuple[str, str, str, str]] = []  # (norm1, norm2, orig1, orig2)
    seen_bg: set[tuple[str, str]] = set()
    for m_bg in re.finditer(r"\b([A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,})\s+([A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,})\b", source_blob):
        w1, w2 = m_bg.group(1), m_bg.group(2)
        n1, n2 = normalize_text(w1), normalize_text(w2)
        if (n1, n2) not in seen_bg:
            seen_bg.add((n1, n2))
            proper_bigrams.append((n1, n2, w1, w2))

    fixes_applied: list[str] = []

    for b in beats:
        txt = str(b.get("text") or "")
        if not txt:
            continue

        # Passo 1: repara nomes próprios compostos deformados (ex.: "Atletico Tucumanian" -> "Atlético Tucumán")
        def _fix_bigram_deform(s: str) -> str:
            for n1, n2, o1, o2 in proper_bigrams:
                # Procura o primeiro termo (com ou sem acento) seguido por palavra capitalizada parecida com o segundo
                pat_bg = re.compile(
                    r"\b([A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{3,})\s+([A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{4,})\b"
                )
                def _sub_bg(m: re.Match[str]) -> str:
                    a, b2 = m.group(1), m.group(2)
                    na, nb = normalize_text(a), normalize_text(b2)
                    if na == n1 and nb != n2 and len(n2) >= 5 and nb[:4] == n2[:4]:
                        sim = difflib.SequenceMatcher(None, nb, n2).ratio()
                        if sim >= 0.68:
                            fixes_applied.append(f"{a} {b2} -> {o1} {o2}")
                            return f"{o1} {o2}"
                    return m.group(0)
                s = pat_bg.sub(_sub_bg, s)
            return s

        txt = _fix_bigram_deform(txt)

        # Passo 2: restaura acentos exatos da matéria + corrige typos de 1 letra em nomes próprios/gentílicos
        def _fix_tok(m: re.Match[str]) -> str:
            tok = m.group(0)
            nt = normalize_text(tok)
            if len(nt) < 4:
                return tok

            # 2A) A palavra existe na matéria COM acento/ñ, e o roteiro perdeu o acento!
            if nt in src_by_norm:
                cand_orig = src_by_norm[nt]
                cand_has_dia = any(ch in _SPANISH_DIACRITIC_CHARS for ch in cand_orig)
                tok_has_dia = any(ch in _SPANISH_DIACRITIC_CHARS for ch in tok)
                if cand_has_dia and not tok_has_dia:
                    # Só restaura se a palavra NÃO apareceu sem acento na matéria (evita trocar 'paso' substantivo por 'pasó' verbo!)
                    if nt not in src_has_unaccented and nt not in ambiguous_norms:
                        repl = cand_orig if (cand_orig[0].isupper() and tok[0].isupper()) else (
                            cand_orig.upper() if tok.isupper() else (
                                cand_orig if (cand_orig[0].isupper() and nt in ("mexico", "atletico", "tucuman", "maquina", "penarol", "raul", "gutierrez", "peru")) else (
                                    cand_orig[0].upper() + cand_orig[1:] if tok[0].isupper() else cand_orig.lower()
                                )
                            )
                        )
                        if repl != tok:
                            fixes_applied.append(f"{tok} -> {repl}")
                            return repl
                return tok

            # 2B) Palavra deformada (>= 6 chars) a 1-2 chars de distância de um nome próprio / palavra acentuada da matéria
            if len(nt) < 6:
                return tok
            for cand_norm, cand_orig in src_by_norm.items():
                if cand_norm[:4] != nt[:4]:
                    continue
                is_distinctive = cand_orig[0].isupper() or any(ch in _SPANISH_DIACRITIC_CHARS for ch in cand_orig)
                if not is_distinctive:
                    continue
                if abs(len(cand_norm) - len(nt)) <= 1 and _levenshtein_is_one(nt, cand_norm):
                    repl = cand_orig if tok[0].isupper() else cand_orig.lower()
                    fixes_applied.append(f"{tok} -> {repl}")
                    return repl
                # Nomes próprios alongados/deformados (ex.: "Tucumanian" vs "Tucumán")
                if cand_orig[0].isupper() and tok[0].isupper() and len(cand_norm) >= 6:
                    if difflib.SequenceMatcher(None, nt, cand_norm).ratio() >= 0.76:
                        fixes_applied.append(f"{tok} -> {cand_orig}")
                        return cand_orig
            return tok

        b["text"] = re.sub(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{4,}", _fix_tok, txt)

    if fixes_applied:
        _log(log_cb, f"[Script] Revisão ortográfica contra matéria original: {', '.join(fixes_applied[:8])}")


def _validate_spanish_orthography(
    beats: list[dict[str, Any]],
    article: dict[str, Any],
    config: dict[str, Any],
    is_en: bool = False,
    log_cb: LogCallback | None = None,
) -> list[str]:
    """
    Trava determinística pré-TTS para espanhol mexicano (`UTF-8` preservando `á, é, í, ó, ú, ñ, ü, ¿, ¡`):
    1. Aplica correções determinísticas (`anos` -> `años`, `treinta y uno` -> `treinta y un`, `¿` inicial, tildes inequívocas).
    2. Reconcilia grafia e nomes próprios contra `article.full_text` (ex.: `Atletico Tucumanian` -> `Atlético Tucumán`).
    3. Mede densidade de diacríticos em espanhol; se houver queda brusca vs. a matéria original (ou problemas residuais),
       executa 1 chamada de restauração ortográfica UTF-8 usando o modelo Gemini principal (NUNCA lite) e só aceita se melhorar.
    """
    if is_en or not beats:
        return []

    issues_found: list[str] = []

    # 1) Correção determinística em todos os beats
    for i, b in enumerate(beats):
        orig = str(b.get("text") or "")
        if re.search(r"\banos\b", orig, flags=re.IGNORECASE):
            issues_found.append(f"B#{i + 1}: 'anos' sem ñ")
        if re.search(rf"\b(?:treinta|cuarenta|cincuenta|sesenta)\s+y\s+uno\s+{_MASCULINE_NOUNS_FOR_APOCOPE}\b", orig, flags=re.IGNORECASE):
            issues_found.append(f"B#{i + 1}: apócope 'uno' antes de substantivo masculino")
        if "?" in orig and "¿" not in orig:
            issues_found.append(f"B#{i + 1}: '?' sem '¿' inicial")
        fixed = _fix_spanish_orthography(orig)
        b["text"] = fixed

    # 2) Reconciliação de acentos e nomes próprios contra `article.full_text`
    _reconcile_script_with_article_spelling(beats, article, log_cb=log_cb)

    # 3) Checa proporção de acentos em espanhol nos beats vs. na matéria original
    beat_texts = [str(b.get("text") or "") for b in beats]
    beat_ratio = _spanish_diacritic_ratio(beat_texts)
    src_blob = f"{article.get('title') or ''} {article.get('full_text') or ''}"
    src_ratio = _spanish_diacritic_ratio([src_blob])

    # Queda brusca de acentos (espanhol natural tem ~6-12% das palavras acentuadas; < 3.5% indica perda de tildes!)
    if beat_ratio < 0.038 and (src_ratio >= 0.055 or len(" ".join(beat_texts).split()) >= 60):
        issues_found.append(f"queda de acentos ({beat_ratio:.1%} vs fonte {src_ratio:.1%})")
        _log(
            log_cb,
            f"[Orthography Guard] Densidade de acentos baixa em ES-MX ({beat_ratio:.1%} vs fonte {src_ratio:.1%}) -> restaurando ortografia UTF-8 com modelo principal...",
        )
        try:
            numbered = "\n".join(f"{i}: {t}" for i, t in enumerate(beat_texts))
            restore_prompt = (
                "You are a senior Mexican Spanish (ES-MX) copyeditor. Fix ONLY spelling, accents (á, é, í, ó, ú, ñ, ü), "
                "opening question/exclamation marks (¿, ¡), grammatical apócope ('31 años' or 'treinta y un años', NEVER 'treinta y uno anos'), "
                "and EXACT proper nouns (player/club/city names) matching the SOURCE ARTICLE below.\n"
                "STRICT RULES:\n"
                "- Keep the EXACT same number of beats, same facts, same tone and nearly identical word count.\n"
                "- NEVER invent facts or remove accents. NEVER write 'fue/fui/dio/vio' with an accent.\n"
                f"Return ONLY valid JSON: {{\"texts\": [\"beat 0\", ...]}} with EXACTLY {len(beat_texts)} UTF-8 Spanish strings.\n\n"
                f"SOURCE ARTICLE (EXACT PROPER NOUNS):\n{src_blob[:2200]}\n\n"
                f"BEATS TO RESTORE:\n{numbered}"
            )
            r_cfg = dict(config)
            r_cfg["provedor_ia"] = "gemini"
            r_cfg["gemini_api_key"] = load_gemini_api_key()
            r_raw = generate_text_llm(
                prompt=restore_prompt,
                config=r_cfg,
                expect_json=True,
                temperature=0.1,
                max_tokens=8192,
                timeout=45,
            )
            r_obj = _parse_json_strict(r_raw)
            r_texts = r_obj.get("texts") if isinstance(r_obj, dict) else None
            if isinstance(r_texts, list) and len(r_texts) == len(beats):
                cleaned_r = [_fix_spanish_orthography(re.sub(r"\s+", " ", str(t or "")).strip()) for t in r_texts]
                new_ratio = _spanish_diacritic_ratio(cleaned_r)
                if new_ratio > beat_ratio + 0.015 and all(len(t.split()) >= 3 for t in cleaned_r):
                    for i, nt in enumerate(cleaned_r):
                        if not re.search(r"[.!?]$", nt):
                            nt += "."
                        beats[i]["text"] = nt
                    _reconcile_script_with_article_spelling(beats, article, log_cb=log_cb)
                    _log(
                        log_cb,
                        f"[Orthography Guard] ✔ Ortografia ES-MX restaurada ({beat_ratio:.1%} -> {new_ratio:.1%} de palavras acentuadas).",
                    )
        except Exception as exc:
            _log(log_cb, f"[Orthography Guard] Aviso na restauração LLM ({exc}); mantendo correções determinísticas.")
    elif issues_found:
        _log(log_cb, f"[Orthography Guard] Correções determinísticas aplicadas: {', '.join(issues_found[:5])}")

    return issues_found


# ==================== 2. ROTEIRO VIRAL 18–24 BEATS (GEMINI FLASH) ====================
def _parse_json_strict(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s == -1 or e == -1:
        raise RuntimeError(f"Resposta do Gemini sem JSON válido: {cleaned[:240]}")
    snippet = cleaned[s : e + 1]
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", snippet)
        fixed = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", fixed)
        return json.loads(fixed)


BANNED_TITLE_CLICHE_PATTERNS: tuple[str, ...] = (
    r"^la\s+verdad\s+sobre\s+(?:el\s+futuro\s+de\s+)?",
    r"^esto\s+se\s+sabe\s+(?:de|sobre)\s+",
    r"^lo\s+último\s+(?:sobre|de)\s+",
    r"^lo\s+ultimo\s+(?:sobre|de)\s+",
    r"^the\s+truth\s+about\s+",
    r"^here'?s?\s+what\s+we\s+know\s+(?:about\s+)?",
    r"^latest\s+update\s+on\s+",
)

ANTI_CLUB_TITLE_PATTERNS: tuple[str, ...] = (
    r"\bfracas[oó]\s+en\b",
    r"\brid[ií]culo\s+(?:de|del|en)\b",
    r"\bhumillaci[oó]n\s+(?:de|del|celeste|azulcrema|rojiblanca)\b",
    r"\bverg[uü]enza\s+(?:en|de|del)\b",
    r"\bcruzazulead\w*\b",
    r"\botro\s+fracaso\s+(?:de|del|en)\b",
    r"\bse\s+derrumba\b",
    r"\btotal\s+failure\b",
    r"\blaughingstock\b",
    r"\bembarrassment\b",
)


def _has_anti_club_title_frame(raw_title: str, club_profile: dict[str, Any] | None = None) -> bool:
    """Detecta se o título contém manchete depreciativa/derrotista/anti-clube proibida pelo DNA Editorial."""
    low = (raw_title or "").strip().lower()
    if any(re.search(pat, low, flags=re.IGNORECASE) for pat in ANTI_CLUB_TITLE_PATTERNS):
        return True
    dna = (club_profile or {}).get("editorial_dna") or {}
    norm_t = normalize_text(raw_title or "")
    for banned in dna.get("banned_title_frames") or []:
        nb = normalize_text(str(banned or ""))
        if len(nb) >= 6 and nb in norm_t:
            return True
    return False


def _is_ex_player_story(article: dict[str, Any], club_profile: dict[str, Any] | None = None) -> bool:
    """Detecta se a matéria trata de um EX-JOGADOR / ex-técnico (ex.: 'tras su paso por', 'ex de Cruz Azul', 'reaparece')."""
    blob = normalize_text(f"{article.get('title') or ''} {article.get('summary') or ''} {str(article.get('full_text') or '')[:1200]}")
    club_norm = normalize_text(str((club_profile or {}).get("club_name") or ""))
    ex_signals = (
        "exjugador",
        "ex jugador",
        "exfutbolista",
        "ex futbolista",
        "exfigura",
        "ex figura",
        "ex delantero",
        "exdelantero",
        "ex tecnico",
        "extecnico",
        "paso fugaz",
        "tras su paso por",
        "tuvo un paso por",
        "no tuvo un gran paso",
        "recuerdas",
        "por donde anda",
        "reaparece en las canchas",
        "former ",
        "ex-",
    )
    if any(sig in blob for sig in ex_signals):
        return True
    if club_norm and (f"ex de {club_norm}" in blob or f"ex {club_norm}" in blob or f"paso por {club_norm}" in blob):
        return True
    # Jogador já saiu do clube em ano passado / temporada anterior e assinou por outro time agora
    if any(k in blob for k in ("salio en mayo de 2023", "salida en 2023", "salida en 2024", "despedirse del futbol mexicano", "le abrio la puerta de salida")):
        return True
    return False


def _build_dynamic_club_hashtags(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None,
    article: dict[str, Any],
    llm_suggested_tags: list[str] | None,
    is_en: bool,
) -> list[str]:
    """
    Gera 4 a 6 hashtags 100% coerentes com a pauta:
    - Mantém a base fixa do clube (ex.: `#CruzAzul #LaMaquina #LigaMX`);
    - Escolhe as outras 2–3 conforme o tema real:
      * Ex-jogador -> `#ExCruzAzul` + destino (ex.: `#FutbolArgentino`, `#MLS`, `#FutbolEuropeo`) — NUNCA `#Fichajes`!
      * Compra/venda/renovação ATUAL do clube -> `#Fichajes` + `#SangreAzul` + `#FutbolMexicano`;
      * Títulos/recordes/jogos -> `#SangreAzul` + `#FutbolMexicano` (+ `#Concacaf` se citado).
    """
    pid = str(preset_cfg.get("id") or "").lower()
    club_id = str((club_profile or {}).get("id") or pid).lower()
    blob = normalize_text(f"{article.get('title') or ''} {article.get('summary') or ''} {str(article.get('full_text') or '')[:1600]}")
    is_ex = _is_ex_player_story(article, club_profile)

    # 1) Base fixa por clube (3 tags âncora)
    core_map: dict[str, tuple[list[str], str, str]] = {
        "cruz_azul": (["#CruzAzul", "#LaMaquina", "#LigaMX"], "#ExCruzAzul", "#SangreAzul"),
        "ligamx_cruzazul": (["#CruzAzul", "#LaMaquina", "#LigaMX"], "#ExCruzAzul", "#SangreAzul"),
        "club_america": (["#ClubAmerica", "#Aguilas", "#LigaMX"], "#ExAmerica", "#Coapa"),
        "ligamx_america": (["#ClubAmerica", "#Aguilas", "#LigaMX"], "#ExAmerica", "#Coapa"),
        "chivas": (["#Chivas", "#RebanoSagrado", "#LigaMX"], "#ExChivas", "#Chivahermanos"),
        "ligamx_chivas": (["#Chivas", "#RebanoSagrado", "#LigaMX"], "#ExChivas", "#Chivahermanos"),
        "la_lakers": (["#Lakers", "#LakerNation", "#NBA"], "#FormerLaker", "#PurpleAndGold"),
        "nba_lakers": (["#Lakers", "#LakerNation", "#NBA"], "#FormerLaker", "#PurpleAndGold"),
        "dallas_cowboys": (["#DallasCowboys", "#CowboysNation", "#NFL"], "#FormerCowboy", "#AmericasTeam"),
        "nfl_cowboys": (["#DallasCowboys", "#CowboysNation", "#NFL"], "#FormerCowboy", "#AmericasTeam"),
    }
    if club_id in core_map:
        core_tags, ex_tag, identity_tag = core_map[club_id]
    elif pid in core_map:
        core_tags, ex_tag, identity_tag = core_map[pid]
    else:
        def_tags = list(preset_cfg.get("default_hashtags") or (["#Sports", "#BreakingNews", "#Shorts"] if is_en else ["#Deportes", "#LigaMX", "#FutbolMexicano"]))
        core_tags = def_tags[:3]
        club_slug_tag = re.sub(r"[^A-Za-z0-9]", "", normalize_text(str((club_profile or {}).get("club_name") or "Club")).title())[:16]
        ex_tag = f"#Former{club_slug_tag}" if is_en else f"#Ex{club_slug_tag}"
        identity_tag = "#SportsTalk" if is_en else "#FutbolMexicano"

    candidates: list[str] = list(core_tags)

    # 2) Tags dinâmicas conforme o tema real da matéria
    if is_ex:
        candidates.append(ex_tag)
        dest_map = (
            (("argentina", "argentino", "tucuman", "boca", "river", "racing", "independiente", "banfield", "san lorenzo", "talleres"), "#FutbolArgentino"),
            (("uruguay", "uruguayo", "montevideo", "penarol", "nacional"), "#FutbolUruguayo"),
            (("mls", "inter miami", "lafc", "galaxy", "estados unidos"), "#MLS"),
            (("europa", "espana", "laliga", "premier", "serie a", "portugal", "holanda", "eredivisie", "feyenoord"), "#FutbolEuropeo"),
            (("colombia", "colombiano"), "#FutbolColombiano"),
            (("brasil", "brasileirao"), "#Brasileirao"),
        )
        for toks, tag in dest_map:
            if any(t in blob for t in toks):
                candidates.append(tag)
                break
        if not is_en:
            candidates.append("#FutbolMexicano")
    else:
        is_current_transfer = any(
            k in blob
            for k in (
                "fichaje", "refuerzo", "oferta", "millones", "renovacion", "traspaso",
                "prestamo", "compra", "venta", "clausula", "trade", "signing", "contract", "extension",
            )
        )
        if is_current_transfer:
            candidates.append("#NBARumors" if ("nba" in pid or club_id == "la_lakers") else ("#NFLRumors" if ("nfl" in pid or club_id == "dallas_cowboys") else "#Fichajes"))
        if any(k in blob for k in ("concacaf", "concachampions", "champions cup")):
            candidates.append("#Concacaf")
        if any(k in blob for k in ("clasico", "america", "chivas", "pumas")) and not is_en:
            candidates.append(identity_tag)
        else:
            candidates.append(identity_tag)
        if not is_en:
            candidates.append("#FutbolMexicano")
        else:
            candidates.append("#NBANews" if club_id == "la_lakers" else ("#NFLNews" if club_id == "dallas_cowboys" else "#SportsNews"))

    # 3) Aceita até 1 tag temática extra sugerida pelo LLM (bloqueando #Fichajes em pautas de ex-jogador!)
    for raw_s in (llm_suggested_tags or []):
        clean_s = "#" + re.sub(r"[^A-Za-z0-9_]", "", normalize_text(str(raw_s).lstrip("#")).title().replace(" ", ""))
        if len(clean_s) < 4 or len(clean_s) > 22:
            continue
        low_s = clean_s.lower()
        if is_ex and low_s in ("#fichajes", "#fichaje", "#refuerzos", "#refuerzo"):
            continue
        if low_s in ("#shorts", "#short", "#fyp", "#viral", "#parati"):
            continue
        candidates.append(clean_s)

    # Normaliza, deduplica e limita rigorosamente a 4..6 tags limpas
    final_tags: list[str] = []
    seen_keys: set[str] = set()
    for raw_t in candidates:
        clean_t = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(raw_t).lstrip("#"))
        tk = clean_t.lower()
        if is_ex and tk in ("#fichajes", "#fichaje", "#refuerzos"):
            continue
        if len(clean_t) >= 3 and tk not in seen_keys:
            seen_keys.add(tk)
            final_tags.append(clean_t)
        if len(final_tags) >= 6:
            break
    return final_tags[:6]


def _load_recent_club_youtube_titles(club_slug: str, limit: int = 15) -> list[str]:
    """Lê os últimos `limit` `youtube_title` gerados para o clube (jobs em disco + fila SQLite) para evitar repetição de aberturas/estruturas."""
    import sqlite3 as _sqlite3

    target_key = re.sub(r"[^a-z0-9]", "", normalize_text(club_slug or ""))
    titles: list[tuple[float, str]] = []
    seen_norm: set[str] = set()

    def _push(raw_t: str, ts: float) -> None:
        clean = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(raw_t or "")).strip()
        clean = re.sub(r"\s+", " ", clean).strip()
        nt = normalize_text(clean)
        if len(clean) >= 8 and nt not in seen_norm:
            seen_norm.add(nt)
            titles.append((ts, clean))

    if SPORTS_OUTPUT_ROOT.exists():
        for jf in sorted(SPORTS_OUTPUT_ROOT.glob("*/sports_job_data.json"), reverse=True)[:80]:
            try:
                d = json.loads(jf.read_text(encoding="utf-8"))
                jk = re.sub(r"[^a-z0-9]", "", normalize_text(str(d.get("clubProfile") or d.get("preset") or "")))
                if target_key and jk and target_key not in jk and jk not in target_key:
                    continue
                yt = str(d.get("youtube_title") or (d.get("script") or {}).get("youtube_title") or "").strip()
                if yt:
                    _push(yt, jf.stat().st_mtime)
            except Exception:
                continue

    qdb = BASE_DIR / "assets" / "cache" / "schedule_queue.db"
    if qdb.exists():
        try:
            conn = _sqlite3.connect(str(qdb), timeout=5.0)
            try:
                rows = conn.execute(
                    "SELECT club_profile, youtube_title, created_at FROM queue_items WHERE youtube_title != '' ORDER BY id DESC LIMIT 60"
                ).fetchall()
            finally:
                conn.close()
            for cp, yt, ca in rows:
                jk = re.sub(r"[^a-z0-9]", "", normalize_text(str(cp or "")))
                if target_key and jk and target_key not in jk and jk not in target_key:
                    continue
                try:
                    ts = datetime.fromisoformat(str(ca)[:19]).timestamp()
                except Exception:
                    ts = 0.0
                _push(str(yt or ""), ts)
        except Exception:
            pass

    titles.sort(key=lambda x: x[0], reverse=True)
    return [t for _, t in titles[:limit]]


_DANGLING_TITLE_END_WORDS = {
    "de", "del", "al", "a", "en", "por", "para", "con", "sin", "sobre", "tras", "ante", "bajo",
    "hacia", "hasta", "entre", "desde", "contra", "segun", "según",
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "y", "e", "o", "u", "que", "su", "sus", "mi", "tu", "se", "le", "lo", "al",
    "the", "of", "to", "in", "for", "on", "at", "with", "by", "from", "and", "or", "an",
    "is", "are", "was", "were", "will", "about", "into", "after", "before",
}


def _truncate_youtube_title_safely(raw_hook: str, title_tags: list[str], max_total_len: int = 85) -> str:
    """
    Limita `youtube_title` a `max_total_len` (85 chars) JÁ incluindo `title_tags`, garantindo:
    - NUNCA corta deixando preposição/artigo/conjunção solta no fim (ex.: `para #CruzAzul`, `de #LigaMX`);
    - NUNCA deixa `¿` aberto sem `?` ou `¡` aberto sem `!` antes das hashtags!
    """
    title_suffix = " ".join(str(t).strip() for t in (title_tags or []) if str(t).strip()).strip()
    max_hook_len = max(18, max_total_len - (len(title_suffix) + 1 if title_suffix else 0))

    hook = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(raw_hook or "")).strip()
    hook = re.sub(r"\s+", " ", hook).strip(" ,;:-–—|/")

    def _clean_trailing_dangling(s: str) -> str:
        cur = s.rstrip(" ,;:-–—|/")
        while cur:
            parts = cur.split()
            if len(parts) <= 2:
                break
            last_norm = parts[-1].lower().strip(".,;:!?¿¡\"'()[]{}-–—")
            if last_norm in _DANGLING_TITLE_END_WORDS:
                cur = " ".join(parts[:-1]).rstrip(" ,;:-–—|/")
            else:
                break
        return cur

    def _fit_to_limit(s: str, limit: int) -> str:
        if len(s) <= limit:
            return _clean_trailing_dangling(s)
        # 1) Tenta cortar numa fronteira natural de frase/oração (?, !, ., —, :, ,) dentro do limite
        window = s[: limit + 1]
        best_cut = -1
        for sep_m in re.finditer(r"[?!.](?:\s|$)|[,:—–-]\s", window):
            pos = sep_m.start()
            end_char = window[pos]
            cand_end = pos + 1 if end_char in "?!." else pos
            if 18 <= cand_end <= limit:
                best_cut = cand_end
        if best_cut >= 18:
            cand = s[:best_cut].rstrip(" ,;:-–—|/")
            # Evita cortar deixando ¿ aberto se houver um corte limpo anterior sem ¿
            if not ("¿" in cand and "?" not in cand):
                return _clean_trailing_dangling(cand)
        # 2) Corte em fronteira de palavra + remoção iterativa de preposições/artigos soltos
        cut = window.rsplit(" ", 1)[0] if " " in window else s[:limit]
        return _clean_trailing_dangling(cut)

    hook = _fit_to_limit(hook, max_hook_len)

    # Fecha obrigatoriamente `¿` sem `?` (ou `¡` sem `!`) antes das hashtags!
    if "¿" in hook and "?" not in hook:
        if len(hook) + 1 > max_hook_len:
            hook = _fit_to_limit(hook, max_hook_len - 1)
        hook = hook.rstrip(".,;:-–—|/ ") + "?"
    if "¡" in hook and "!" not in hook:
        if len(hook) + 1 > max_hook_len:
            hook = _fit_to_limit(hook, max_hook_len - 1)
        hook = hook.rstrip(".,;:-–—|/ ") + "!"

    # Garantia final absoluta <= max_total_len sem quebrar o fechamento nem deixar preposição solta
    youtube_title = f"{hook} {title_suffix}".strip() if title_suffix else hook
    if len(youtube_title) > max_total_len:
        hook = _fit_to_limit(hook, max_hook_len - (1 if ("¿" in hook and "?" not in hook) else 0))
        if "¿" in hook and "?" not in hook:
            hook = hook.rstrip(".,;:-–—|/ ") + "?"
        youtube_title = f"{hook} {title_suffix}".strip() if title_suffix else hook
    return youtube_title


def _strip_banned_title_cliches(raw_title: str) -> str:
    txt = (raw_title or "").strip()
    for pat in BANNED_TITLE_CLICHE_PATTERNS:
        cleaned = re.sub(pat, "", txt, flags=re.IGNORECASE).strip(" :–—-")
        if len(cleaned) >= 10:
            txt = cleaned[0].upper() + cleaned[1:]
    return txt


def _detect_sentence_pleonasms(beats: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """Detecta pleonasmos ou repetições óbvias de mesma raiz na mesma frase (ex.: 'la exigencia... exige')."""
    findings: list[tuple[int, str]] = []
    explicit_pairs = (
        (r"\bexigenc\w*\b", r"\bexig\w*\b"),
        (r"\bdecisi[oó]n\w*\b", r"\bdecid\w*\b"),
        (r"\bsalid\w*\b", r"\bsalir\w*\b"),
        (r"\bganad\w*\b", r"\bganar\w*\b"),
        (r"\bdemands?\b", r"\bdemanding\b"),
        (r"\bsubir\s+arriba\b", r""),
        (r"\bbajar\s+abajo\b", r""),
        (r"\bvolver\s+a\s+repetir\b", r""),
        (r"\bsalir\s+afuera\b", r""),
    )
    stopwords_root = {
        "cruz", "azul", "club", "liga", "equipo", "partido", "torneo", "futbol", "mexico",
        "america", "chivas", "lakers", "cowboys", "noria", "coapa", "para", "como", "pero",
        "sobre", "entre", "desde", "hasta", "todos", "todas", "tiene", "puede", "estos",
        "estas", "aquel", "cuando", "donde", "quien", "porque", "aunque", "tambien",
    }
    for i, b in enumerate(beats):
        txt = normalize_text(str(b.get("text") or ""))
        if not txt:
            continue
        matched_label = ""
        for p1, p2 in explicit_pairs:
            if p2:
                m1 = re.search(p1, txt)
                m2 = re.search(p2, txt)
                if m1 and m2 and m1.span() != m2.span():
                    matched_label = f"{m1.group(0)} / {m2.group(0)}"
                    break
            else:
                m1 = re.search(p1, txt)
                if m1:
                    matched_label = m1.group(0)
                    break
        if not matched_label:
            # Mesma raiz >= 5 letras repetida na mesma frase (ex.: exigencia/exige, presion/presiona)
            toks = [t for t in re.findall(r"[a-z]{5,}", txt) if t not in stopwords_root]
            seen_stems: dict[str, str] = {}
            for tok in toks:
                stem = tok[:5]
                if stem in seen_stems and seen_stems[stem] != tok:
                    # Evita falsos positivos como 'primer'/'primera' ou nomes próprios distintos
                    if not (tok.startswith(seen_stems[stem][:6]) and abs(len(tok) - len(seen_stems[stem])) <= 1):
                        matched_label = f"{seen_stems[stem]} / {tok}"
                        break
                elif stem not in seen_stems:
                    seen_stems[stem] = tok
        if matched_label:
            findings.append((i, matched_label))
    return findings


def sanitize_single_story_list_markers(beats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Higiene do Motor v1 (pauta única): proíbe `list_marker` órfão (ex.: `01 · DOMINIO` sem `02` e `03`).
    Se houver menos de 2 marcadores sequenciais (`01` e `02`), remove qualquer `list_marker` órfão!
    """
    lm_indices: list[int] = []
    lm_nums: set[int] = set()
    for i, b in enumerate(beats):
        vc = b.get("visual_callout")
        if isinstance(vc, dict) and str(vc.get("type") or "").strip().lower() == "list_marker":
            lm_indices.append(i)
            m_num = re.match(r"^\s*0?(\d+)", str(vc.get("text") or ""))
            if m_num:
                lm_nums.add(int(m_num.group(1)))
    # Só mantém `list_marker` em vídeo de pauta única se for lista real (>=2 itens começando em 01 e 02)
    is_valid_list = len(lm_indices) >= 2 and 1 in lm_nums and 2 in lm_nums
    if not is_valid_list:
        for i in lm_indices:
            beats[i]["visual_callout"] = None
    return beats


def generate_sports_viral_script(
    article: dict[str, Any],
    preset_cfg: dict[str, Any],
    config: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Reescreve a notícia com duração adaptativa e ZERO alucinação:
    - Se `full_text` < 1.200 chars -> Short compacto e direto (**12–15 beats / 38–50s / 105–138 palavras**).
    - Se `full_text` >= 1.200 chars -> Short completo (**18–22 beats / 62–68s / 165–192 palavras**).
    Injeta cultura do clube (`config/club_profiles.json`), proíbe fatos inventados e pleonasmos,
    e limita `subject_name` a no máximo 4–5 personagens principais por vídeo.
    """
    lang = str(preset_cfg.get("lang") or "es-MX")
    is_en = lang.lower().startswith("en")
    focus = str(preset_cfg.get("focus") or "Liga MX")
    league = str(preset_cfg.get("league") or "LIGA MX")

    profile = club_profile or resolve_club_profile(preset_cfg, article=article)
    club_culture_block = format_club_profile_for_script_prompt(profile)
    club_slug_for_titles = str(profile.get("id") or preset_cfg.get("id") or "club")
    recent_club_titles = _load_recent_club_youtube_titles(club_slug_for_titles, limit=15)
    recent_titles_block = (
        "    - RECENT TITLES ALREADY USED ON THIS CHANNEL (DO NOT REPEAT THESE OPENINGS OR STRUCTURES!):\n"
        + "\n".join(f"      * {t}" for t in recent_club_titles)
        + "\n"
        if recent_club_titles
        else ""
    )

    title = str(article.get("title") or "").strip()
    summary = str(article.get("summary") or "").strip()
    full_text = str(article.get("full_text") or "").strip()
    source = str(article.get("source") or "Plantão Esportivo").strip()

    # Duração adaptativa: matérias curtas (< 1.200 chars) geram Short enxuto (12–15 beats / 38–50s) sem encher linguiça!
    source_chars = len(full_text) if full_text else len(summary)
    is_short_adaptive = source_chars < 1200
    if is_short_adaptive:
        target_beats_ideal = 13
        min_beats_guard, max_beats_guard = 12, 15
        prompt_word_ideal, prompt_word_min, prompt_word_max = 122, 108, 134
        guard_word_min, guard_word_max, guard_word_ideal = 105, 138, 122
        target_dur_label = "38 to 50 seconds"
        vc_max_beat_hint = 9
        adaptive_mode = "compact_38_50s"
        _log(
            log_cb,
            f"[Script] Modo Adaptativo Curto ativado (matéria com {source_chars} chars < 1.200) -> alvo 12–15 beats / 38–50s (zero enchimento).",
        )
    else:
        target_beats_ideal = 20
        min_beats_guard, max_beats_guard = 18, 24
        prompt_word_ideal, prompt_word_min, prompt_word_max = 182, 172, 192
        guard_word_min, guard_word_max, guard_word_ideal = 165, 192, 178
        target_dur_label = "62 to 68 seconds"
        vc_max_beat_hint = 12
        adaptive_mode = "standard_65s"

    news_context = f"HEADLINE: {title}\nSOURCE: {source}\n"
    if summary:
        news_context += f"SUMMARY: {summary}\n"
    if full_text:
        news_context += f"ARTICLE DETAILS:\n{full_text[:2800]}\n"

    if is_en:
        lang_rules = (
            "LANGUAGE: 100% sharp, punchy American English (EN-US) fan-stand storytelling tone with real opinion & edge (NEVER a polite dry newspaper summary, NEVER sounding like a rival hater).\n"
            "0–2.5s TENSION HOOK (BEAT #01 — CRITICAL FOR RETENTION): Open IMMEDIATELY with a real conflict, hard impact number, concrete dilemma, or sharp direct question from the article (6–9 words max so it lands inside 2.5 seconds — e.g., '3 reasons nobody can stop this roster' or 'Did the Lakers just lose a key starter?'). STRICTLY FORBIDDEN: poetic openings, greetings ('Hey guys'), or news-summary intros ('Today we're talking about...', 'Recently...', 'In the wake of...').\n"
            "STANDS RHYTHM & PRO-CLUB VOICE (STRICTLY GROUNDED): Write short, direct sentences with a rhythm/energy shift every 2–3 beats (tension -> hard fact -> fan stake -> pivot), keeping 100% strict fidelity to the facts in the article — NEVER invent fake controversies!\n"
            "CLOSING (final 1-2 beats, ~4-5s): Direct fan-to-fan question grounded in the article's real dilemma to ignite healthy comments.\n"
            "HEADLINE BANNER EXAMPLE: '3 REASONS WHY' or 'KEY PIECE OUT?'.\n"
            "VERSUS CARD QUESTION EXAMPLE: 'WHO WINS?' or 'WORTH IT?'."
        )
    else:
        lang_rules = (
            "IDIOMA: 100% Español Mexicano impecable (ES-MX, UTF-8 con TODOS los acentos á, é, í, ó, ú, ñ, ü y signos ¿ ¡ obligatorios!), con ritmo y opinión de grada/afición — frases cortas, directas y con pulso real (PROHIBIDO sonar como resumen educado de noticiero, NUNCA sonar como rival ni atacar gratuitamente al club ni copiar titulares derrotistas como 'Fracasó en...').\n"
            "GANCHO DE TENSIÓN 0–2.5s (BEAT #01 — CLAVE DE RETENCIÓN): Abre DIRECTO con un conflicto real, número de impacto, dilema concreto o pregunta directa sacada de la nota (6 a 9 palabras para golpear en <=2.5s — ej.: '¿Cruz Azul pierde a una pieza clave antes del Clausura?' o '3 motivos por los que nadie frena a La Máquina'). PROHIBIDO abrir con frases poéticas, genéricas o de resumen periodístico ('El eco del bicampeonato...', 'Hoy hablaremos de...', 'Hoy te contamos...', 'En las últimas horas...', 'Hola', 'Amigos').\n"
            "RITMO DE GRADA Y PULSO DE LA AFICIÓN (100% ANCLADO A LA FUENTE): Cambia el ritmo cada 2–3 beats (tensión -> dato duro -> impacto en la afición -> giro) con frases cortas y contundentes, manteniendo fidelidad ABSOLUTA a los hechos del texto fuente — NUNCA inventes burlas de rivales ni polémicas ausentes en la nota.\n"
            "CIERRE (últimos 1-2 beats, ~4-5s): Pregunta directa de aficionado a aficionado (con `¿` inicial y `?` final) sobre el tema real de la noticia.\n"
            "EJEMPLO DE HEADLINE BANNER: '¿PIEZA CLAVE FUERA?' o '3 CLAVES CELESTES'.\n"
            "EJEMPLO DE VERSUS CARD QUESTION: '¿ACIERTO O ERROR?' o '¿LO TRAERÍAS?'."
        )

    prompt = f"""You are the head producer of a high-retention vertical sports YouTube Shorts / TikTok fan channel using REAL MOVING VIDEO CLIPS (training, fans in the stands, stadium atmosphere, press conferences) + Vision-verified portraits of key figures + fast 2.5–3.5s cuts.

CHANNEL FOCUS: {focus} ({league})
{lang_rules}

{club_culture_block}

REAL VERIFIED NEWS SOURCE TO TRANSFORM INTO A TIGHT, PRO-CLUB, 100% FACTUAL STORY:
{news_context}

STRICT REQUIREMENTS:
1. TOTAL WORD COUNT (HARD GUARD): Aim for **{prompt_word_ideal} spoken words** (STRICTLY between **{prompt_word_min} and {prompt_word_max} words total** across ALL beats combined) so the single-take narration lands squarely within **{target_dur_label}**. Count your words carefully before responding!
2. BEATS COUNT: Write {target_beats_ideal} visual beats (STRICTLY between {min_beats_guard} and {max_beats_guard} beats, ~8 to 10 words per beat — razor-sharp, high-tension pacing, ZERO filler!).
3. ZERO HALLUCINATION & STRICT SOURCE GROUNDING (ABSOLUTE RULE — VIOLATION = INSTANT REJECTION):
   - EVERY SINGLE fact, name, number, date, transfer value, quote, injury, competition, historical title, and controversy MUST come EXPLICITLY from `REAL VERIFIED NEWS SOURCE` above!
   - STRICTLY FORBIDDEN to invent or extrapolate narratives, historical titles, or rival reactions that are NOT in the source text! Examples of FORBIDDEN fabrications if absent from the article: `"La Décima"`, `"falta de jerarquía"`, `"revancha en Liguilla"`, `"el americanismo se burló"`, `"los rivales se ríen"`, invented transfer fees, or invented locker-room fights.
   - Beat 0 (0–2.5s): Sharp tension hook (6–9 words max!) opening IMMEDIATELY with a conflict, real number, dilemma, or direct question from the article — STRICTLY FORBIDDEN poetic/summary intros (`"El eco de..."`, `"Hoy hablaremos de..."`, `"En las últimas horas..."`, `"Today we talk about..."`), NO greeting, NO anti-club/defeatist tone.
   - Middle Beats: Opinionated fan-stand rhythm (short punchy sentences with a pace/angle turn every 2–3 beats), sticking strictly to the real details in the source article — ZERO filler and ZERO dry newspaper summary tone!
   - EXACT STATS, PROPER NOUNS & SPELLING FIDELITY:
     * Preserve EXACT numbers and natural digits from the article (e.g., write `31 años`, `3,290 minutos`, `7 meses` — NEVER write `'treinta y uno anos'` and NEVER round `3,290` down to `3000`!).
     * COPY EVERY PROPER NOUN (player names, coach names, club names, cities) CHARACTER-FOR-CHARACTER from `REAL VERIFIED NEWS SOURCE` (e.g., `Atlético Tucumán`, `Peñarol`, `Raúl Gutiérrez`, `charrúa` — NEVER deform club names like `'Atletico Tucumanian'` or `'charrúda'`!).
     * TOURNAMENT COHERENCE (CRITICAL): NEVER confuse league titles with continental titles. Match the EXACT tournament and title number stated in the article — and DO NOT mention any title number not present in the article!
     * NATURAL LOCAL VOCABULARY: Avoid awkward or Spain-Spanish slang like `"planazo"`, `"flipar"`, `"mola"`, `"tío"` in ES-MX — sound 100% like authentic Mexican sports journalism.
   - Final Beat (~4–5s): Direct fan-to-fan question strictly about the real subject of the article.
4. IMPECCABLE SPANISH ORTHOGRAPHY, ZERO PLEONASMS & PERFECT UTF-8:
   - EVERY Spanish word MUST keep ALL diacritics (`á, é, í, ó, ú, ñ, ü`) and opening punctuation (`¿`, `¡`) — e.g. `31 años` (NEVER `anos`), `¿Rendiría en su nuevo club?` (NEVER `Rendiria en su nuevo club?`), `fútbol`, `después`, `Atlético Tucumán`!
   - ZERO PLEONASMS OR SAME-ROOT REPETITIONS IN THE SAME SENTENCE (HARD RULE): NEVER repeat the same word or root inside one sentence/beat — e.g. NEVER write `"la exigencia... exige"`, `"decidió tomar la decisión"`, `"volver a repetir"`, `"subir arriba"`, or `"the demand demands"`.
   - Write `text` in natural sentence case (NOT ALL CAPS) ending each beat with natural punctuation (period or question mark). NO stage directions, NO emojis, NO brackets, NO ellipsis (`...`). NEVER end a beat on a dangling preposition/article.
   - SPANISH RAE SPELLING & GENDER AGREEMENT CHECK (if ES-MX): Monosyllables `fue`, `fui`, `dio`, `vio`, `ti` NEVER take an accent mark (`¿SE FUE?`, NEVER `¿SE FUÉ?`!). `"La Máquina"` is ALWAYS FEMININE — ALWAYS write `"La Máquina bicampeona"`, `"La Máquina campeona"`, `"La Máquina tricampeona"` (NEVER `"La Máquina bicampeón"`!).
5. `headline_banner`: 3 to 5 punchy UPPERCASE words for the Beat #1 opening hook (pro-club curious tone, NEVER deprecatory).
6. `broll_queries`: 5 SAFE YouTube video search queries focused ONLY on pure behind-the-scenes sports footage (`entrenamiento`, `aficion tribuna banderas`, `estadio`, `conferencia de prensa`, `calentamiento` — NEVER TV talk shows, NEVER debates, NEVER "highlights"/"resumen", NEVER Selección Mexicana!).
   - IMPORTANT CONTEXTUAL B-ROLL RULE: If the article centers on an external star, external club, rival, or specific tournament/venue (e.g., `Lionel Messi`, `Inter Miami`, `Campeones Cup`, `Boca Juniors`, `Estadio Tamaulipas`), put **2 to 3 specific B-roll queries for those external entities/tournaments** alongside 2 to 3 club queries — NEVER fill all 5 slots only with generic club B-roll when the story is about an external star or opponent!
   - NEVER put player names in `image_query` or `subject_name` that do NOT appear explicitly in `REAL VERIFIED NEWS SOURCE`!
7. `subject_name` LIMIT (STRICT MAX 4 TO 5 UNIQUE PEOPLE PER VIDEO!):
   - Put an exact real person's full name in `subject_name` ONLY on **3 to 5 key beats** (max 4–5 distinct main characters ACTUALLY NAMED in the article).
   - Leave `subject_name: ""` on ALL other beats so they showcase dynamic moving B-Roll of `fans`, `training`, `stadium`, or `press_or_arrival`!
   - Also set `scene_hint` on every beat to one of: `"person"` (when `subject_name` is set), `"fans"`, `"training"`, `"stadium"`, or `"press_or_arrival"`.
8. `pointer_overlay`: Put `pointer_overlay` ONLY on **2 fixed spots**:
   - Beat 0 (opening): `{{"type": "arrow_red", "target_side": "left", "label": "¡MIRA ESTO!"}}` (or `"LOOK CLOSE!"` for EN-US)
   - Final Beat (closing debate): `{{"type": "question_marks", "target_side": "center", "label": "..."}}` — short 1–3 UPPERCASE words (RAE spelling checked!) that DIRECTLY match the final question's meaning.
   - Set `pointer_overlay: null` on ALL middle beats!
8b. `visual_callout` (DYNAMIC ON-SCREEN GRAPHICS — OPTIONAL, MAX 2 TO 4 KEY MOMENTS PER VIDEO):
   - Use `visual_callout` on ONLY **2 to 4 high-value middle beats** (NEVER on Beat 0, NEVER on the `versus_card` beat, NEVER on the final beat, NEVER on consecutive beats, and set `null` on all other beats so the screen stays ultra-clean!).
   - Supported types:
     * `"stat_badge"` → short animated upper-third stat/fact card with a REAL number or concrete fact from the article (e.g., `{{"type": "stat_badge", "text": "3 RAZONES", "sublabel": "CLAVE"}}`, `{{"type": "stat_badge", "text": "100 AÑOS", "sublabel": "CENTENARIO"}}`, `{{"type": "stat_badge", "text": "2 TÍTULOS SEGUIDOS", "sublabel": "HISTORIA"}}`).
     * `"list_marker"` → fast numbered marker when the script enters a list/point breakdown (e.g., `{{"type": "list_marker", "text": "01 · NÓMINA", "sublabel": "CLAVE"}}`, `{{"type": "list_marker", "text": "02 · BASE", "sublabel": "CLAVE"}}`, `{{"type": "list_marker", "text": "03 · FICHAJES", "sublabel": "CLAVE"}}`).
   - Keep `text` <= 24 chars UPPERCASE (with proper Spanish accents!) and EVERY number/fact 100% grounded in `REAL VERIFIED NEWS SOURCE`.
9. `versus_card`: Split-screen confrontation setup — ONLY use if there is a GENUINE debate/confrontation in the story (e.g. two competing players, an active signing/renewal decision, or a real rival match). For nostalgic/ex-player "where are they now" stories with NO real conflict, set `"enabled": false`!
   - `enabled`: true or false
   - `beat_index`: integer between 3 and {vc_max_beat_hint}
   - `left_label`: short 1-2 word UPPERCASE label (main protagonist)
   - `right_label`: short 1-2 word UPPERCASE label (rival person/club ACTUALLY NAMED in the article OR `"AFICIÓN"` / `"ESTADIO"`)
   - `left_subject_name`: exact full name of the left person (or `""`)
   - `right_subject_name`: exact full name of the right person (or `""`)
   - `question`: short 2-3 word UPPERCASE giant yellow debate question
   - `left_image_query` / `right_image_query`: clean press photo queries.
10. `youtube_title` (READY-TO-PUBLISH, PRO-CLUB, HIGH-CLICK & ZERO CLICHÉS — max 55 chars, NO hashtags — they will be appended automatically):
    - Write in impeccable {'English' if is_en else 'Mexican Spanish (with accents, ñ, ¿?)'}.
    - MUST obey the PRO-CLUB EDITORIAL DNA: NEVER copy deprecatory/defeatist press headlines like `"Fracasó en Cruz Azul..."` or attack the club! On ex-player stories, use a proud/curious fan hook like `¿Lo recuerdas? Ex de Cruz Azul vuelve tras 7 meses y jugará en Argentina`.
    - Anchor on the SINGLE most concrete, intriguing fact from THIS article (numbers, money, comeback timeline, destination, rival named, quote).
    - STRICTLY BANNED CLICHÉ OPENINGS: `"La verdad sobre el futuro de..."`, `"Esto se sabe de..."`, `"Lo último sobre..."`, `"Fracasó en..."`, `"The truth about..."`, `"Here is what we know..."`.
    - Rotate archetypes across consecutive videos — NEVER repeat openings/patterns listed below!
{recent_titles_block}11. `youtube_description`: EXACTLY 2 crisp, natural lines in impeccable {'English' if is_en else 'Mexican Spanish (with ALL accents, ñ and ¿?)'} (max 210 chars total, NO hashtags — they are appended automatically):
    - Line 1: Engaging summary of the real hook with natural keywords (exact player name, clubs mentioned, real context).
    - Line 2: Short fan-to-fan engagement question.
12. `topic_hashtags`: 1 to 2 optional topic-specific hashtags (e.g. `["#ExCruzAzul", "#FutbolArgentino"]` for an ex-player moving to Argentina, or `["#Fichajes"]` ONLY if it is an active signing/sale/renewal of the current club!).
13. `pinned_comment`: short, warm, fan-to-fan pinned-comment question in impeccable {'English' if is_en else 'Mexican Spanish (with accents, ñ, ¿?)'} (max 120 chars + 1 emoji at the end, e.g. `👇`) sparking healthy fanbase debate without ever attacking the club (NO hashtags).

Respond ONLY with valid JSON:
{{
  "headline_banner": "¿LO RECUERDAS?",
  "youtube_title": "¿Lo recuerdas? Ex de Cruz Azul vuelve tras 7 meses en Argentina",
  "youtube_description": "Gonzalo Carneiro vuelve a las canchas tras siete meses y ficha por Atlético Tucumán mientras La Máquina brilla como bicampeona.\\n¿Cómo recuerdas su paso por La Noria, afición celeste?",
  "topic_hashtags": ["#ExCruzAzul", "#FutbolArgentino"],
  "broll_queries": [
    "Cruz Azul entrenamiento La Noria",
    "aficion Cruz Azul Sangre Azul tribuna banderas",
    "Cruz Azul calentamiento cancha estadio",
    "Cruz Azul conferencia de prensa La Noria",
    "Estadio Ciudad de los Deportes Cruz Azul aficion"
  ],
  "versus_card": {{
    "enabled": false,
    "beat_index": 7,
    "left_label": "PROTAGONISTA",
    "right_label": "AFICIÓN",
    "left_subject_name": "",
    "right_subject_name": "",
    "question": "¿ACIERTO O ERROR?",
    "left_image_query": "",
    "right_image_query": ""
  }},
  "beats": [
    {{
      "text": "¿Cruz Azul pierde a una pieza clave antes del Clausura?",
      "subject_name": "Gonzalo Carneiro",
      "scene_hint": "person",
      "image_query": "\\"Gonzalo Carneiro\\" Cruz Azul delantero partido foto",
      "transition": "zoom_punch",
      "pointer_overlay": {{"type": "arrow_red", "target_side": "left", "label": "¡MIRA ESTO!"}},
      "visual_callout": null
    }},
    {{
      "text": "Siete meses después, el delantero vuelve a las canchas en Argentina.",
      "subject_name": "",
      "scene_hint": "stadium",
      "image_query": "Cruz Azul estadio aficion tribuna",
      "transition": "whip_left",
      "pointer_overlay": null,
      "visual_callout": {{"type": "stat_badge", "text": "7 MESES FUERA", "sublabel": "REGRESO"}}
    }}
  ],
  "pinned_comment": "Afición celeste: ¿qué recuerdo te dejó Carneiro en su paso por La Noria? 👇"
}}"""

    cfg = dict(config)
    cfg["provedor_ia"] = "gemini"
    cfg["gemini_api_key"] = load_gemini_api_key()

    data: dict[str, Any] | None = None
    last_err: Exception | None = None
    for attempt in range(3):
        attempt_cfg = dict(cfg)
        if attempt >= 2:
            attempt_cfg["gemini_modelo"] = "gemini-flash-latest"
        raw = generate_text_llm(
            prompt=prompt,
            config=attempt_cfg,
            expect_json=True,
            temperature=0.62 if attempt == 0 else 0.38,
            max_tokens=8192,
            timeout=65,
        )
        try:
            data = _parse_json_strict(raw)
            if isinstance(data.get("beats"), list) and len(data["beats"]) >= 10:
                break
        except Exception as exc:
            last_err = exc
            _log(log_cb, f"[Script] JSON inválido tentativa {attempt + 1} ({exc}); tentando novamente...")

    if not data or not isinstance(data.get("beats"), list):
        raise RuntimeError(f"Falha ao gerar roteiro viral esportivo: {last_err}")

    valid_hints = ("person", "fans", "training", "stadium", "press_or_arrival")
    cleaned_beats: list[dict[str, Any]] = []
    fallbacks = list(preset_cfg.get("fallback_queries") or [f'"{focus}" photo match'])
    for idx, b in enumerate(data["beats"]):
        if not isinstance(b, dict):
            continue
        txt = re.sub(r"\[.*?\]|\(.*?\)", "", str(b.get("text") or "")).strip()
        txt = re.sub(r"\.{2,}", ".", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        if not txt:
            continue
        if not re.search(r"[.!?]$", txt):
            txt += "."
        txt = _fix_spanish_orthography(txt)
        q = re.sub(r"\s+", " ", str(b.get("image_query") or "")).strip()
        if len(q) < 6:
            q = fallbacks[idx % len(fallbacks)]
        subj = re.sub(r"\s+", " ", str(b.get("subject_name") or "")).strip()[:48]
        # Ignora nomes genéricos que não são pessoas reais
        if normalize_text(subj) in ("aficion", "estadio", "equipo", "directiva", "fans", "stadium", "team", "club", "club america", "chivas", "cruz azul", "lakers", "cowboys"):
            subj = ""
        scene_hint = str(b.get("scene_hint") or "").strip().lower()
        if scene_hint not in valid_hints:
            scene_hint = "person" if subj else "stadium"
        tr = str(b.get("transition") or "").strip().lower()
        if tr not in VALID_TRANSITIONS:
            tr = VALID_TRANSITIONS[idx % len(VALID_TRANSITIONS)]
        po_raw = b.get("pointer_overlay")
        pointer_overlay: dict[str, str] | None = None
        if isinstance(po_raw, dict):
            p_type = str(po_raw.get("type") or "").strip().lower()
            if p_type in ("arrow_red", "arrow_yellow", "question_marks"):
                p_side = str(po_raw.get("target_side") or "center").strip().lower()
                if p_side not in ("left", "right", "center"):
                    p_side = "center"
                p_lbl = _fix_spanish_orthography(str(po_raw.get("label") or "").strip().upper())[:18]
                pointer_overlay = {"type": p_type, "target_side": p_side, "label": p_lbl}
        vc_raw = b.get("visual_callout")
        visual_callout: dict[str, str] | None = None
        if isinstance(vc_raw, dict):
            vc_type = str(vc_raw.get("type") or "").strip().lower()
            if vc_type in ("stat_badge", "list_marker"):
                vc_txt = _fix_spanish_orthography(re.sub(r"\s+", " ", str(vc_raw.get("text") or "")).strip().upper())[:26]
                vc_sub = _fix_spanish_orthography(re.sub(r"\s+", " ", str(vc_raw.get("sublabel") or "")).strip().upper())[:18]
                if len(vc_txt) >= 3:
                    visual_callout = {"type": vc_type, "text": vc_txt}
                    if vc_sub:
                        visual_callout["sublabel"] = vc_sub
        cleaned_beats.append(
            {
                "text": txt,
                "subject_name": subj,
                "scene_hint": scene_hint,
                "image_query": q,
                "transition": tr,
                "pointer_overlay": pointer_overlay,
                "visual_callout": visual_callout,
            }
        )

    # Garante faixa adaptativa de beats (12–15 p/ matérias <1200 chars; 18–24 p/ matérias longas) sem quebrar Beat 0 nem terminar em preposição
    guard = 0
    while len(cleaned_beats) < min_beats_guard and guard < 24:
        guard += 1
        cand_indices = list(range(1, len(cleaned_beats))) if len(cleaned_beats) > 1 else [0]
        longest_i = max(cand_indices, key=lambda i: len(cleaned_beats[i]["text"].split()))
        words_list = cleaned_beats[longest_i]["text"].split()
        if len(words_list) < 10:
            break
        mid = len(words_list) // 2
        dangling = {
            "de", "del", "en", "a", "el", "la", "los", "las", "y", "que",
            "con", "por", "para", "of", "the", "to", "in", "and",
        }
        if mid > 3 and words_list[mid - 1].lower().strip(",.") in dangling:
            mid -= 1
        left_txt = " ".join(words_list[:mid]).strip()
        right_txt = " ".join(words_list[mid:]).strip()
        base_q = cleaned_beats[longest_i]["image_query"]
        alt_q = fallbacks[(longest_i + guard) % len(fallbacks)]
        cleaned_beats[longest_i]["text"] = left_txt
        cleaned_beats.insert(
            longest_i + 1,
            {
                "text": right_txt,
                "subject_name": "",
                "scene_hint": "stadium",
                "image_query": alt_q if alt_q.lower() != base_q.lower() else f"{base_q} photo",
                "transition": VALID_TRANSITIONS[(longest_i + 1) % len(VALID_TRANSITIONS)],
                "pointer_overlay": None,
                "visual_callout": None,
            },
        )

    while len(cleaned_beats) > max_beats_guard:
        pair_i = min(
            range(len(cleaned_beats) - 1),
            key=lambda i: len(cleaned_beats[i]["text"].split()) + len(cleaned_beats[i + 1]["text"].split()),
        )
        cleaned_beats[pair_i]["text"] = f"{cleaned_beats[pair_i]['text']} {cleaned_beats[pair_i + 1]['text']}".strip()
        cleaned_beats.pop(pair_i + 1)

    for i in range(1, len(cleaned_beats)):
        if cleaned_beats[i]["transition"] == cleaned_beats[i - 1]["transition"]:
            choices = [t for t in VALID_TRANSITIONS if t != cleaned_beats[i - 1]["transition"]]
            cleaned_beats[i]["transition"] = choices[i % len(choices)]

    cleaned_beats[0]["text"] = re.sub(
        r"^(?:hola(?:\s+a\s+todos|\s+amigos)?|qu[eé]\s+tal|hey\s+guys|what'?s\s+up|welcome\s+back)[,!.\s]+",
        "",
        cleaned_beats[0]["text"],
        flags=re.IGNORECASE,
    ).strip()

    # Sanitizador anti-injeção: PROÍBE qualquer beat de injetar jogador não citado no `article.full_text` (em `subject_name` ou `image_query`)!
    source_ground_norm = normalize_text(f"{title} {summary} {full_text}")
    _KNOWN_ROSTER_NAMES_FOR_SANITIZE = (
        "Angel Sepulveda", "Kevin Mier", "Carlos Rodriguez", "Erik Lira", "Rodolfo Rotondi",
        "Willer Ditta", "Gonzalo Piovi", "Ignacio Rivero", "Jorge Sanchez", "Lorenzo Faravelli",
        "Henry Martin", "Luis Malagon", "Alvaro Fidalgo", "Alejandro Zendejas", "Andre Jardine",
        "Roberto Alvarado", "Raul Rangel", "Javier Hernandez", "LeBron James", "Luka Doncic",
        "Austin Reaves", "JJ Redick", "Dak Prescott", "CeeDee Lamb", "Micah Parsons",
    )
    club_neutral_q = f'"{profile.get("club_name") or focus}" stadium pitch crowd photo {league}'
    for b_san in cleaned_beats:
        subj_san = str(b_san.get("subject_name") or "").strip()
        if subj_san:
            s_parts = [p for p in normalize_text(subj_san).split() if len(p) >= 4]
            if s_parts and not any(sp in source_ground_norm for sp in s_parts):
                b_san["subject_name"] = ""
                if b_san.get("scene_hint") == "person":
                    b_san["scene_hint"] = "stadium"
        iq_san = str(b_san.get("image_query") or "")
        iq_norm = normalize_text(iq_san)
        for kn in _KNOWN_ROSTER_NAMES_FOR_SANITIZE:
            kn_norm = normalize_text(kn)
            kn_surname = kn_norm.split()[-1]
            if kn_norm in iq_norm and kn_surname not in source_ground_norm:
                b_san["image_query"] = club_neutral_q
                break

    # Sincronia exata de `subject_name` com o texto falado de cada beat (nunca coloca foto 1 beat antes do nome ser citado!)
    cleaned_beats = align_beat_subjects_to_text(cleaned_beats)

    # Higiene Motor v1: proíbe `list_marker` órfão (`01 · ...` sem `02`/`03`) em vídeos de pauta única!
    cleaned_beats = sanitize_single_story_list_markers(cleaned_beats)

    # Garante pergunta final em espanhol começando com `¿` (sem perder o sinal de abertura)
    if not is_en and cleaned_beats:
        cleaned_beats[-1]["text"] = _ensure_spanish_question_marks(cleaned_beats[-1]["text"])

    # Trava rigorosa de no MÁXIMO 5 personagens distintos por vídeo (`subject_name: ""` nos demais beats!)
    allowed_subjects: list[str] = []
    allowed_keys: set[str] = set()
    for b in cleaned_beats:
        s = b.get("subject_name") or ""
        sk = normalize_text(s)
        if not s:
            continue
        if sk in allowed_keys:
            continue
        if len(allowed_subjects) < 5:
            allowed_subjects.append(s)
            allowed_keys.add(sk)
        else:
            b["subject_name"] = ""
            if b.get("scene_hint") == "person":
                b["scene_hint"] = "stadium"

    vc_raw = data.get("versus_card") if isinstance(data.get("versus_card"), dict) else {}
    vc_beat = int(vc_raw.get("beat_index") or 6)
    vc_beat = max(2, min(len(cleaned_beats) - 2, vc_beat))
    vc_left_subj = re.sub(r"\s+", " ", str(vc_raw.get("left_subject_name") or "")).strip()[:48]
    vc_right_subj = re.sub(r"\s+", " ", str(vc_raw.get("right_subject_name") or "")).strip()[:48]
    if not vc_left_subj and cleaned_beats and cleaned_beats[0].get("subject_name"):
        vc_left_subj = cleaned_beats[0]["subject_name"]
    vc_right_label_raw = str(vc_raw.get("right_label") or ("FANS" if is_en else "AFICIÓN")).strip().upper()[:18]

    # Alinha `versus_card.beat_index` com um beat intermediário cuja fala realmente cite o rival/conflito do card!
    rival_match_tokens = [
        tok for tok in normalize_text(f"{vc_right_label_raw} {vc_right_subj}").split()
        if len(tok) >= 4 and tok not in ("aficion", "estadio", "grada", "fans", "arena", "nueva", "rival")
    ]
    if rival_match_tokens and 0 <= vc_beat < len(cleaned_beats):
        cur_txt = normalize_text(cleaned_beats[vc_beat]["text"])
        if not any(rt in cur_txt for rt in rival_match_tokens):
            for cand_i in range(2, len(cleaned_beats) - 2):
                if any(rt in normalize_text(cleaned_beats[cand_i]["text"]) for rt in rival_match_tokens):
                    vc_beat = cand_i
                    break

    versus_card = {
        "enabled": bool(vc_raw.get("enabled", True)),
        "beat_index": vc_beat,
        "left_label": str(vc_raw.get("left_label") or ("YES" if is_en else str(profile.get("club_name") or "CLUB"))).strip().upper()[:18],
        "right_label": vc_right_label_raw,
        "left_subject_name": vc_left_subj,
        "right_subject_name": vc_right_subj,
        "question": str(vc_raw.get("question") or ("WHO WINS?" if is_en else "¿ACIERTO O ERROR?")).strip().upper()[:24],
        "left_image_query": str(vc_raw.get("left_image_query") or cleaned_beats[0]["image_query"]).strip(),
        "right_image_query": str(
            vc_raw.get("right_image_query") or cleaned_beats[min(vc_beat, len(cleaned_beats) - 1)]["image_query"]
        ).strip(),
    }

    headline_banner = _fix_spanish_orthography(
        str(data.get("headline_banner") or ("BREAKING NEWS" if is_en else "NOVEDAD EN EL CLUB")).strip().upper()[:38]
    )
    versus_card["question"] = _fix_spanish_orthography(versus_card["question"])
    versus_card["left_label"] = _fix_spanish_orthography(versus_card["left_label"])
    versus_card["right_label"] = _fix_spanish_orthography(versus_card["right_label"])

    # Descrição pronta em 2 linhas naturais (com acentos e ¿?) + sem hashtags inline
    raw_desc = str(data.get("youtube_description") or data.get("tiktok_caption") or "").strip()
    desc_lines = [
        _fix_spanish_orthography(
            re.sub(r"\s+", " ", re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", ln)).strip()
        )
        for ln in raw_desc.replace("\\n", "\n").splitlines()
        if ln.strip()
    ]
    caption = "\n".join(desc_lines[:2]).strip()
    if not caption:
        fallback_line = _fix_spanish_orthography(title[:130].strip())
        if _has_anti_club_title_frame(fallback_line, profile):
            fallback_line = (
                f"Lo más reciente sobre {profile.get('club_name', 'el club')} y su entorno."
                if not is_en
                else f"The latest update around {profile.get('club_name', 'the club')}."
            )
        caption = fallback_line

    # Hashtags dinâmicas (4 a 6 tags coerentes com a pauta: base fixa do clube + tema real, bloqueando #Fichajes em ex-jogadores!)
    preset_id = str(preset_cfg.get("id") or "").lower()
    if preset_id == "custom" and is_en:
        title_tags = ["#Sports", "#Shorts"]
    else:
        default_tags_tmp = list(preset_cfg.get("default_hashtags") or ["#Deportes", "#LigaMX"])
        title_tags = list(preset_cfg.get("title_hashtags") or (default_tags_tmp[:2] + ["#Shorts"]))

    llm_topic_tags = data.get("topic_hashtags") if isinstance(data.get("topic_hashtags"), list) else []
    hashtags = _build_dynamic_club_hashtags(
        preset_cfg=preset_cfg,
        club_profile=profile,
        article=article,
        llm_suggested_tags=[str(x) for x in llm_topic_tags if str(x).strip()],
        is_en=is_en,
    )

    # Monta `youtube_title` (<= 85 chars JÁ incluindo hashtags finais + bloqueio de clichês e tom anti-clube!)
    raw_yt_hook = _fix_spanish_orthography(str(data.get("youtube_title") or "").strip())
    raw_yt_hook = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw_yt_hook).strip()
    raw_yt_hook = _strip_banned_title_cliches(re.sub(r"\s+", " ", raw_yt_hook).strip(" -–—|:"))
    if _has_anti_club_title_frame(raw_yt_hook, profile):
        _log(log_cb, f"[Editorial DNA] Título depreciativo/anti-clube bloqueado ('{raw_yt_hook}') -> reescrevendo no tom pró-clube...")
        if _is_ex_player_story(article, profile) and not is_en:
            p_name = str(cleaned_beats[0].get("subject_name") or "").strip()
            club_nm = str(profile.get("club_name") or "Cruz Azul")
            raw_yt_hook = f"¿Lo recuerdas? Ex de {club_nm} ({p_name}) vuelve a las canchas" if p_name else f"¿Lo recuerdas? Ex de {club_nm} tiene nuevo destino"
        elif not is_en:
            raw_yt_hook = f"{headline_banner.capitalize()} — lo último en {profile.get('training_ground') or profile.get('club_name')}"
        else:
            raw_yt_hook = f"{headline_banner.title()} — latest around {profile.get('club_name')}"
    if len(raw_yt_hook) < 10:
        cand_t = _fix_spanish_orthography(re.sub(r"\s*[-|]\s*[^-|]{2,32}$", "", title).strip())
        raw_yt_hook = cand_t if not _has_anti_club_title_frame(cand_t, profile) else headline_banner.capitalize()
    if len(raw_yt_hook) < 8:
        raw_yt_hook = headline_banner.title()

    youtube_title = _truncate_youtube_title_safely(raw_yt_hook, title_tags, max_total_len=85)

    youtube_description = f"{caption}\n\n{' '.join(hashtags)}".strip()

    # Normaliza `pinned_comment` (pergunta direta máx. 120 chars + 1 emoji no final, ex.: 👇)
    raw_pinned = _fix_spanish_orthography(str(data.get("pinned_comment") or "").strip())
    raw_pinned = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw_pinned).strip()
    raw_pinned = re.sub(r"\s+", " ", raw_pinned).strip()
    if len(raw_pinned) < 12:
        last_beat_txt = cleaned_beats[-1]["text"] if cleaned_beats else ""
        if "?" in last_beat_txt:
            raw_pinned = last_beat_txt
        elif is_en:
            raw_pinned = f"Be honest: do you back this move for {profile.get('club_name', 'the team')} or is it a huge mistake?"
        else:
            raw_pinned = f"Sin rodeos: ¿acierto o error esta decisión en {profile.get('club_name', 'el club')}?"
    # Separa eventual emoji final (1 único emoji no final) e limita o texto a <= 120 chars
    m_emoji = re.search(r"([\U0001F300-\U0001FAFF\u2600-\u27BF]+)\s*$", raw_pinned)
    end_emoji = m_emoji.group(1)[0] if m_emoji else "👇"
    pin_body = raw_pinned[: m_emoji.start()].strip() if m_emoji else raw_pinned
    # Remove emojis duplicados no meio do texto para manter 1 emoji limpo no final
    pin_body = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", pin_body).strip()
    pin_body = re.sub(r"\s+", " ", pin_body).strip()
    if len(pin_body) > 120:
        cut = pin_body[:120]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        pin_body = cut.rstrip(" ,;:-–—/")
        if not pin_body.endswith("?"):
            pin_body = pin_body.rstrip(".!") + "?"
    pinned_comment = f"{pin_body} {end_emoji}".strip()

    # Regra V1.0: `pointer_overlay` SOMENTE nos 2 lugares fixos (abertura + fechamento)
    n_cb = len(cleaned_beats)
    if n_cb >= 2:
        open_lbl = _fix_spanish_orthography(
            str((cleaned_beats[0].get("pointer_overlay") or {}).get("label") or ("LOOK CLOSE!" if is_en else "¡MIRA ESTO!")).upper()[:16]
        )
        close_lbl = _fix_spanish_orthography(
            str((cleaned_beats[-1].get("pointer_overlay") or {}).get("label") or ("YOUR CALL?" if is_en else "¿TÚ QUÉ OPINAS?")).upper()[:18]
        )
        # Coerência do selo final: se a última frase pergunta sobre futuro/possibilidade, evita '¿ACIERTO O ERROR?' genérico!
        final_q_norm = normalize_text(cleaned_beats[-1]["text"])
        if normalize_text(close_lbl) in ("acierto o error", "¿acierto o error?"):
            if any(k in final_q_norm for k in ("lograra", "ganara", "podra", "conquistara", "llegara", "sera", "octav", "decim", "campeon", "titulo")):
                if "octav" in final_q_norm:
                    close_lbl = "¿LA OCTAVA?"
                elif "decim" in final_q_norm:
                    close_lbl = "¿LA DÉCIMA?"
                else:
                    close_lbl = "¿LO LOGRARÁ?"
        for i in range(n_cb):
            cleaned_beats[i]["pointer_overlay"] = None
        cleaned_beats[0]["pointer_overlay"] = {
            "type": "arrow_red",
            "target_side": "left",
            "label": open_lbl,
        }
        cleaned_beats[-1]["pointer_overlay"] = {
            "type": "question_marks",
            "target_side": "center",
            "label": close_lbl,
        }

    # Higiene de `visual_callout`: máximo 4 por vídeo, nunca no Beat #0, nunca no beat do versus_card,
    # nunca no beat final (onde entra question_marks) e nunca em 2 beats consecutivos (espaçamento >= 2)!
    vc_reserved_idx = int(versus_card.get("beat_index", -1)) if versus_card.get("enabled") else -1
    kept_callouts = 0
    last_callout_idx = -99
    for bi_c, b_obj in enumerate(cleaned_beats):
        co = b_obj.get("visual_callout")
        if not isinstance(co, dict):
            b_obj["visual_callout"] = None
            continue
        if (
            bi_c == 0
            or bi_c == len(cleaned_beats) - 1
            or bi_c == vc_reserved_idx
            or kept_callouts >= 4
            or (bi_c - last_callout_idx) < 2
        ):
            b_obj["visual_callout"] = None
            continue
        kept_callouts += 1
        last_callout_idx = bi_c
    if kept_callouts:
        _log(
            log_cb,
            f"[Script] Visual Callouts ativos ({kept_callouts}): "
            + ", ".join(
                f"#{i + 1} [{b['visual_callout']['type']}: {b['visual_callout']['text']}]"
                for i, b in enumerate(cleaned_beats)
                if b.get("visual_callout")
            ),
        )

    broll_queries = [str(q).strip() for q in (data.get("broll_queries") or []) if str(q).strip()][:5]

    # GUARD ADAPTATIVO DE PALAVRAS (105–138 p/ modo curto 38–50s; 165–192 p/ modo padrão 62–68s)
    # IMPORTANTE: usa o modelo principal configurado (NUNCA lite) + trava anti-perda de acentos/ñ/¿!
    wc = sum(len(b["text"].split()) for b in cleaned_beats)
    for adj_try in range(4):
        if guard_word_min <= wc <= guard_word_max:
            break
        delta = abs(wc - guard_word_ideal)
        direction = f"REMOVE approximately {delta} words total" if wc > guard_word_max else f"ADD approximately {delta} words total"
        per_beat_max = max(8, min(10, int(round(float(guard_word_ideal) / max(1, len(cleaned_beats))))))
        _log(
            log_cb,
            f"[Script] Guard {guard_word_min}–{guard_word_max} palavras ({adaptive_mode}, atual={wc}, ajuste #{adj_try + 1}): {direction} preservando UTF-8 e fatos...",
        )
        try:
            cur_beat_texts = [b["text"] for b in cleaned_beats]
            pre_accent_ratio = _spanish_diacritic_ratio(cur_beat_texts) if not is_en else 0.0
            numbered = "\n".join(f"{i} ({len(b['text'].split())}w): {b['text']}" for i, b in enumerate(cleaned_beats))
            adjust_prompt = (
                f"You MUST {direction} across these {len(cleaned_beats)} spoken sports video beats so the COMBINED word count "
                f"is STRICTLY between **{guard_word_min + 2} and {guard_word_max - 2} words** (NEVER below {guard_word_min} words! Currently {wc} words; target ~{guard_word_ideal} words total, ~{per_beat_max} words per beat).\n"
                f"STRICT RULES:\n"
                f"- PRESERVE ALL UTF-8 DIACRITICS & PUNCTUATION: Keep EVERY Spanish accent (á, é, í, ó, ú, ñ, ü) and opening `¿` / `¡` intact! NEVER strip accents, NEVER write `anos` instead of `años`, NEVER spell out digits awkwardly (keep `31 años`, NOT `treinta y uno anos`)!\n"
                f"- EXACT PROPER NOUNS: Copy every club/player/coach name character-for-character from SOURCE ARTICLE (e.g. `Atlético Tucumán`, NEVER deform it!).\n"
                f"- ZERO HALLUCINATION: Use ONLY real facts present in SOURCE ARTICLE below — NEVER invent titles, rival mocking, or filler controversies!\n"
                f"- ZERO PLEONASMS: Never repeat the same word or root inside a single sentence (e.g. NEVER 'la exigencia... exige').\n"
                f"- Keep exact numbers (NEVER round), natural punctuation, zero greetings, "
                f"perfect {'English' if is_en else 'Mexican Spanish RAE spelling (no accent on fue/fui/dio/vio)'}.\n"
                f"Return ONLY valid JSON: {{\"texts\": [\"beat 0\", \"beat 1\", ...]}} with EXACTLY {len(cleaned_beats)} UTF-8 strings.\n\n"
                f"SOURCE ARTICLE (GROUND TRUTH):\n{news_context[:1800]}\n\n"
                f"INPUT BEATS:\n{numbered}"
            )
            c_cfg = dict(cfg)
            # Mantém o modelo principal (NUNCA baixa para lite no ajuste de espanhol, pois lite removia tildes e ñ!)
            c_raw = generate_text_llm(
                prompt=adjust_prompt,
                config=c_cfg,
                expect_json=True,
                temperature=0.22,
                max_tokens=8192,
                timeout=50,
            )
            c_data = _parse_json_strict(c_raw)
            c_texts = c_data.get("texts") if isinstance(c_data, dict) else None
            if isinstance(c_texts, list) and len(c_texts) == len(cleaned_beats):
                cand_list = [re.sub(r"\s+", " ", str(t or "")).strip() for t in c_texts]
                new_wc = sum(len(t.split()) for t in cand_list)
                # Trava anti-perda de acentos em espanhol: rejeita reescrita se derrubou diacríticos!
                if not is_en and pre_accent_ratio >= 0.04:
                    post_accent_ratio = _spanish_diacritic_ratio(cand_list)
                    if post_accent_ratio < pre_accent_ratio * 0.45:
                        _log(
                            log_cb,
                            f"[Script] Reescrita de ajuste rejeitada por perda de acentos ({pre_accent_ratio:.1%} -> {post_accent_ratio:.1%}); preservando texto original.",
                        )
                        continue
                floor_ok = max(95, guard_word_min - 3)
                valid_move = (guard_word_min <= new_wc <= guard_word_max) or (
                    new_wc >= floor_ok and abs(new_wc - guard_word_ideal) < abs(wc - guard_word_ideal)
                ) or (wc < guard_word_min and new_wc > wc)
                if valid_move:
                    for i, nt in enumerate(cand_list):
                        if nt:
                            if not re.search(r"[.!?]$", nt):
                                nt += "."
                            cleaned_beats[i]["text"] = _fix_spanish_orthography(nt) if not is_en else nt
                    wc = sum(len(b["text"].split()) for b in cleaned_beats)
                    _log(log_cb, f"[Script] Ajustado para {wc} palavras (alvo {guard_word_min}–{guard_word_max}).")
        except Exception as c_exc:
            _log(log_cb, f"[Script] Aviso no guard de palavras ({c_exc}); seguindo com {wc} palavras.")
            break

    # Revisão linguística automática contra pleonasmos / repetições de mesma raiz na mesma frase (ex.: 'la exigencia... exige')
    pleonasm_hits = _detect_sentence_pleonasms(cleaned_beats)
    if pleonasm_hits:
        _log(
            log_cb,
            f"[Script] Pleonasmo/repetição detectada em {len(pleonasm_hits)} beat(s): "
            + ", ".join(f"B#{idx + 1} ({lbl})" for idx, lbl in pleonasm_hits[:4])
            + " -> corrigindo frase...",
        )
        try:
            fix_lines = "\n".join(f"{idx}: {cleaned_beats[idx]['text']}" for idx, _ in pleonasm_hits)
            pleo_prompt = (
                f"Rewrite ONLY these {len(pleonasm_hits)} sports narration sentence(s) in natural {'English' if is_en else 'Mexican Spanish (UTF-8 preserving ALL accents áéíóúñü and ¿¡)'} "
                f"to eliminate pleonasms and same-root word repetitions (e.g. 'la exigencia... exige' -> 'la presión... obliga'), "
                f"keeping the EXACT same facts, exact proper names, numbers and similar word count (ZERO invented facts, ZERO accent loss!).\n"
                f"Respond ONLY JSON: {{\"fixes\": {{\"<index>\": \"clean rewritten sentence\"}}}}\n\n"
                f"SENTENCES TO POLISH:\n{fix_lines}"
            )
            p_cfg = dict(cfg)
            # Mantém o modelo principal para nunca perder acentos espanhóis!
            p_raw = generate_text_llm(
                prompt=pleo_prompt,
                config=p_cfg,
                expect_json=True,
                temperature=0.2,
                max_tokens=1024,
                timeout=35,
            )
            p_obj = _parse_json_strict(p_raw)
            fixes_map = p_obj.get("fixes") if isinstance(p_obj, dict) else None
            if isinstance(fixes_map, dict):
                for idx, _ in pleonasm_hits:
                    cand = fixes_map.get(str(idx)) or fixes_map.get(idx)
                    if isinstance(cand, str) and len(cand.strip().split()) >= 4:
                        nt = re.sub(r"\s+", " ", cand).strip()
                        if not re.search(r"[.!?]$", nt):
                            nt += "."
                        cleaned_beats[idx]["text"] = _fix_spanish_orthography(nt) if not is_en else nt
                wc = sum(len(b["text"].split()) for b in cleaned_beats)
        except Exception:
            pass

    # Trava determinística pré-TTS de ortografia espanhola (`áéíóúñü¿¡`, apócope, `anos`->`años`, nomes próprios da matéria!)
    _validate_spanish_orthography(cleaned_beats, article, config=cfg, is_en=is_en, log_cb=log_cb)
    wc = sum(len(b["text"].split()) for b in cleaned_beats)

    subj_unique = len({normalize_text(b["subject_name"]) for b in cleaned_beats if b.get("subject_name")})
    _log(
        log_cb,
        f"[Script] Roteiro V1.0 pronto (perfil '{profile.get('club_name')}' • {adaptive_mode}): {wc} palavras • {len(cleaned_beats)} beats • "
        f"{subj_unique} personagem(ns) único(s) • Versus #{vc_beat + 1} ('{versus_card['left_label']}' vs '{versus_card['right_label']}').",
    )

    return {
        "headline_banner": headline_banner,
        "youtube_title": youtube_title,
        "youtube_description": youtube_description,
        "pinned_comment": pinned_comment,
        "broll_queries": broll_queries,
        "versus_card": versus_card,
        "beats": cleaned_beats,
        "word_count": wc,
        "adaptive_mode": adaptive_mode,
        "source_text_chars": source_chars,
        "target_dur_min": 38.0 if is_short_adaptive else 61.5,
        "target_dur_max": 50.0 if is_short_adaptive else 66.5,
        "target_dur_ideal": 44.0 if is_short_adaptive else 63.0,
        "tiktok_caption": caption,
        "hashtags": hashtags,
    }


# ==================== 3. FILTRO RIGOROSO + NITIDEZ OPENCV + DETECÇÃO FACIAL ====================
def _is_blocked_image_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith("http"):
        return True
    parsed = urlparse(low)
    host = parsed.netloc
    if any(dom in host or dom in low for dom in BLOCKED_IMAGE_DOMAINS):
        return True
    if any(tok in low for tok in BANNED_URL_TOKENS):
        return True
    return False


def _domain_priority(url: str) -> int:
    host = urlparse((url or "").lower()).netloc
    if any(dom in host for dom in TRUSTED_SPORTS_DOMAINS):
        return 2
    return 1


def _compute_dhash(img: Image.Image) -> int:
    gray = img.convert("L").resize((9, 8), Image.Resampling.BILINEAR)
    px = list(gray.getdata())
    bits = 0
    for row in range(8):
        row_start = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if px[row_start + col] > px[row_start + col + 1] else 0)
    return bits


def _is_duplicate_hash(candidate_hash: int, seen_hashes: list[int], threshold: int = 7) -> bool:
    for h in seen_hashes:
        if (candidate_hash ^ h).bit_count() <= threshold:
            return True
    return False


def _ensure_yunet_model() -> Path | None:
    """Garante presença do modelo leve ONNX YuNet (~232 KB) do OpenCV Zoo para detecção facial precisa."""
    if YUNET_MODEL_PATH.exists() and YUNET_MODEL_PATH.stat().st_size > 100_000:
        return YUNET_MODEL_PATH
    try:
        YUNET_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        r = requests.get(YUNET_MODEL_URL, headers=HTTP_HEADERS, timeout=15)
        if r.status_code == 200 and len(r.content) > 100_000:
            YUNET_MODEL_PATH.write_bytes(r.content)
            return YUNET_MODEL_PATH
    except Exception:
        pass
    return None


def _analyze_image_opencv(rgb_pil: Image.Image) -> dict[str, Any]:
    """
    Calcula nitidez real via variância do Laplaciano (OpenCV) e detecta rostos via
    `cv2.FaceDetectorYN` (YuNet) ou `cv2.CascadeClassifier` (OpenCV 4.x fallback).
    Retorna: sharpness, hasFace, focusX (0..100), focusY (0..100).
    """
    rgb_np = np.asarray(rgb_pil, dtype=np.uint8)
    bgr = cv2.cvtColor(rgb_np, cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]

    # 1) Score de nitidez anti-borrão (variância do Laplaciano na resolução real, cap em 1280px p/ comparabilidade justa)
    if max(w, h) > 1280:
        scale_s = 1280.0 / float(max(w, h))
        bgr_sharp = cv2.resize(bgr, (int(w * scale_s), int(h * scale_s)), interpolation=cv2.INTER_AREA)
    else:
        bgr_sharp = bgr
    gray_sharp = cv2.cvtColor(bgr_sharp, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray_sharp, cv2.CV_64F).var())

    # 2) Detecção facial (escala para max 640px p/ velocidade de ~15ms/foto)
    det_scale = min(1.0, 640.0 / float(max(w, h)))
    dw, dh = max(32, int(round(w * det_scale))), max(32, int(round(h * det_scale)))
    bgr_det = cv2.resize(bgr, (dw, dh), interpolation=cv2.INTER_AREA) if det_scale < 1.0 else bgr

    faces_xywh: list[tuple[float, float, float, float, float]] = []

    if hasattr(cv2, "FaceDetectorYN"):
        model_p = _ensure_yunet_model()
        if model_p:
            try:
                detector = cv2.FaceDetectorYN.create(str(model_p), "", (dw, dh), 0.62, 0.3, 5000)
                _, dets = detector.detect(bgr_det)
                if dets is not None and len(dets) > 0:
                    for row in dets:
                        fx, fy, fw, fh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
                        conf = float(row[14]) if len(row) > 14 else 0.8
                        if fw >= dw * 0.04 and fh >= dh * 0.05:
                            faces_xywh.append((fx / dw, fy / dh, fw / dw, fh / dh, conf))
            except Exception:
                pass
    elif hasattr(cv2, "CascadeClassifier"):
        try:
            haar_xml = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
            if os.path.exists(haar_xml):
                clf = cv2.CascadeClassifier(haar_xml)
                gray_det = cv2.cvtColor(bgr_det, cv2.COLOR_BGR2GRAY)
                rects = clf.detectMultiScale(gray_det, scaleFactor=1.1, minNeighbors=5, minSize=(28, 28))
                for fx, fy, fw, fh in rects:
                    faces_xywh.append((fx / dw, fy / dh, fw / dw, fh / dh, 0.85))
        except Exception:
            pass

    if faces_xywh:
        # Prioriza o rosto principal (maior área ponderada por confiança e proximidade do terço superior)
        faces_xywh.sort(key=lambda f: (f[2] * f[3]) * f[4], reverse=True)
        fx, fy, fw, fh, _ = faces_xywh[0]
        cx_pct = (fx + fw * 0.5) * 100.0
        # Prioriza o topo da cabeça/olhos (35% acima do centro do rosto, travado em 18..42%)
        head_top_pct = (fy + fh * 0.28) * 100.0
        focus_x = round(max(18.0, min(82.0, cx_pct)), 1)
        focus_y = round(max(16.0, min(42.0, head_top_pct)), 1)
        has_face = True
    else:
        has_face = False
        focus_x = 50.0
        focus_y = 32.0

    aspect = round(w / float(max(1, h)), 3)
    # Regra estrita de layoutMode:
    # - `fullscreen_face`: APENAS foto vertical/quadrada (AR <= 1.25) OU altíssima resolução (H >= 1200) com rosto bem centralizado.
    # - `framed_cinema`: OBRIGATÓRIO para fotos horizontais 16:9 / grupo / estádio (nunca esticar 3x!).
    is_fullscreen = (aspect <= 1.25) or (h >= 1200 and has_face and 28.0 <= focus_x <= 72.0)
    layout_mode = "fullscreen_face" if is_fullscreen else "framed_cinema"

    return {
        "width": w,
        "height": h,
        "aspectRatio": aspect,
        "sharpness": round(sharpness, 1),
        "hasFace": has_face,
        "focusX": focus_x,
        "focusY": focus_y,
        "layoutMode": layout_mode,
    }


def _search_ddgs_images(
    query: str,
    max_results: int = 18,
    region: str = "mx-es",
    required_context_tokens: list[str] | None = None,
) -> list[str]:
    if DDGS is None:
        return []
    # Adiciona termos negativos para evitar thumbnails YouTube, memes e logos
    clean_query = f"{query} {NEGATIVE_SEARCH_SUFFIX}".strip()
    scored: list[tuple[int, str]] = []
    q_tokens = [tok for tok in normalize_text(query).split() if len(tok) >= 3]
    ctx_tokens = [normalize_text(t) for t in (required_context_tokens or []) if len(t) >= 3]
    try:
        with DDGS() as ddgs:
            if _DDGS_NEW_API:
                res = ddgs.images(
                    query=clean_query,
                    region=region,
                    size="Large",
                    type_image="photo",
                    max_results=max_results,
                    safesearch="moderate",
                )
            else:
                res = ddgs.images(
                    keywords=clean_query,
                    region=region,
                    size="Large",
                    type_image="photo",
                    max_results=max_results,
                    safesearch="moderate",
                )
            for item in res or []:
                u = str(item.get("image") or "").strip()
                title = normalize_text(str(item.get("title") or ""))
                w = int(item.get("width") or 0)
                h = int(item.get("height") or 0)
                if not u or _is_blocked_image_url(u):
                    continue
                # Pré-filtro de resolução mínima obrigatória (>= 1000x650) quando reportado pelo DDGS
                if w and h and (w < MIN_IMG_WIDTH or h < MIN_IMG_HEIGHT):
                    continue
                if w and h:
                    ar = w / float(h)
                    if ar < MIN_ASPECT_RATIO or ar > MAX_ASPECT_RATIO:
                        continue
                blob = f"{title} {u.lower()}"
                if any(
                    bad in blob
                    for bad in (
                        "andes",
                        "santiago-chile",
                        "santiago de chile",
                        "luis miguel",
                        "escudo nacional",
                        "coat of arms",
                        "bandera de mexico",
                        "wikipedia",
                        "painting",
                        "holbein",
                        "map of",
                        "infografia",
                        "clipart",
                        "youtube",
                        "tiktok",
                        "thumbnail",
                        "miniatura",
                        "meme",
                        "tudn-en-vivo",
                        "ver-en-vivo",
                        "donde-ver",
                    )
                ):
                    continue
                sc = _domain_priority(u) * 10
                sc += sum(4 for tok in q_tokens if tok in blob)
                sc += sum(5 for tok in ctx_tokens if tok in blob)
                if w >= 1400 and h >= 900:
                    sc += 8
                elif w >= 1000 and h >= 650:
                    sc += 4
                scored.append((sc, u))
    except Exception:
        pass
    scored.sort(key=lambda x: x[0], reverse=True)
    return [u for _, u in scored]


def _download_and_validate_hd_photo(
    url: str,
    out_jpg: Path,
) -> dict[str, Any] | None:
    """
    Baixa foto real preservando o aspect ratio original (ZERO esticamento 16:9->9:16!),
    valida:
      - Resolução mínima obrigatória: width >= 1000px E height >= 650px
      - Proporção saudável (0.42 <= AR <= 2.35)
      - Variância de cor (sem fundos vazios)
      - Nitidez OpenCV (Laplaciano >= 60.0)
      - Detecção facial YuNet (`hasFace`, `focusX`, `focusY`, `layoutMode`)
    """
    try:
        r = requests.get(url, headers=IMAGE_HEADERS, timeout=11, stream=True)
        if r.status_code != 200:
            return None
        ctype = (r.headers.get("Content-Type") or "").lower()
        if ctype and "image" not in ctype and "octet-stream" not in ctype:
            return None
        content = r.content
        if len(content) < 28_000 or len(content) > 16_000_000:
            return None

        with Image.open(io.BytesIO(content)) as raw_im:
            raw_im.load()
            raw_im = ImageOps.exif_transpose(raw_im)
            w, h = raw_im.size
            # Regra 1: Resolução mínima obrigatória >= 1000x650
            if w < MIN_IMG_WIDTH or h < MIN_IMG_HEIGHT:
                return None
            aspect = w / float(h)
            if aspect < MIN_ASPECT_RATIO or aspect > MAX_ASPECT_RATIO:
                return None

            rgb = raw_im.convert("RGB")
            # Rejeita imagens chapadas/brancas/vazias
            stat = ImageStat.Stat(rgb.resize((64, 64)))
            if sum(stat.stddev) / 3.0 < 18.0:
                return None

            # Análise OpenCV: nitidez (Laplaciano) + detecção facial + layoutMode
            meta = _analyze_image_opencv(rgb)
            if meta["sharpness"] < MIN_SHARPNESS_LAPLACIAN:
                return None

            dhash = _compute_dhash(rgb)

            # Preserva proporção original (cap leve em 1920px no maior lado p/ render rápido sem perder nitidez!)
            save_im = rgb
            if max(w, h) > 1920:
                scale = 1920.0 / float(max(w, h))
                save_im = rgb.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)

            # Leve grade editorial de contraste/cor mantendo fidelidade fotográfica
            save_im = ImageEnhance.Contrast(save_im).enhance(1.05)
            save_im = ImageEnhance.Color(save_im).enhance(1.06)
            save_im = ImageEnhance.Sharpness(save_im).enhance(1.08)

            out_jpg.parent.mkdir(parents=True, exist_ok=True)
            save_im.save(out_jpg, format="JPEG", quality=92, optimize=True)

            meta["path"] = out_jpg
            meta["dhash"] = dhash
            meta["sourceUrl"] = url
            return meta
    except Exception:
        return None


def _query_image_candidates(
    query: str,
    league_anchor: str = "",
    region: str = "mx-es",
    context_tokens: list[str] | None = None,
) -> list[str]:
    """Busca URLs esportivas HD editoriais via DDGS Images com filtros negativos e pré-filtro de tamanho."""
    clean_q = re.sub(r"\s+", " ", (query or "").strip())
    words = clean_q.split()
    short_q = " ".join(words[:6])
    if league_anchor and normalize_text(league_anchor) not in normalize_text(short_q):
        short_q = f"{short_q} {league_anchor}".strip()

    cands = _search_ddgs_images(
        short_q,
        max_results=18,
        region=region,
        required_context_tokens=context_tokens,
    )
    if len(cands) < 6 and short_q.lower() != clean_q.lower():
        cands.extend(
            _search_ddgs_images(
                clean_q,
                max_results=14,
                region=region,
                required_context_tokens=context_tokens,
            )
        )

    dedup: list[str] = []
    seen: set[str] = set()
    for u in cands:
        if u not in seen and not _is_blocked_image_url(u):
            seen.add(u)
            dedup.append(u)
    return dedup


def _build_contact_sheet_b64(
    slot_items: list[tuple[int, Path]],
    save_debug_path: Path | None = None,
) -> str:
    """
    Monta em memória uma imagem-grade (até 5 colunas) com cada foto numerada (`#00`, `#01`, ...)
    preservando a imagem inteira (contain) para o Gemini Vision enxergar bordas, barras borradas,
    marcas d'água, emojis e manchetes sobrepostas.
    """
    if not slot_items:
        return ""
    cols = min(5, max(1, len(slot_items)))
    rows = max(1, math.ceil(len(slot_items) / cols))
    tile_w, tile_h = 320, 210
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), color=(11, 15, 25))
    draw = ImageDraw.Draw(sheet)

    try:
        font = ImageFont.truetype("arialbd.ttf", 24)
    except Exception:
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 24)
        except Exception:
            font = ImageFont.load_default()

    for pos_i, (slot_idx, img_path) in enumerate(slot_items):
        r = pos_i // cols
        c = pos_i % cols
        x0, y0 = c * tile_w, r * tile_h
        try:
            with Image.open(img_path) as im:
                rgb = im.convert("RGB")
                contained = ImageOps.contain(rgb, (tile_w - 6, tile_h - 6), method=Image.Resampling.BILINEAR)
                ox = x0 + (tile_w - contained.width) // 2
                oy = y0 + (tile_h - contained.height) // 2
                sheet.paste(contained, (ox, oy))
        except Exception:
            pass

        # Moldura discreta + etiqueta numerada de alto contraste (#00, #01, ...)
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(52, 66, 92), width=2)
        tag = f"#{slot_idx:02d}"
        draw.rectangle([x0 + 4, y0 + 4, x0 + 68, y0 + 36], fill=(250, 204, 21), outline=(0, 0, 0), width=2)
        draw.text((x0 + 11, y0 + 6), tag, fill=(5, 7, 12), font=font)

    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=84, optimize=True)
    raw_bytes = buf.getvalue()
    if save_debug_path:
        try:
            save_debug_path.write_bytes(raw_bytes)
        except Exception:
            pass
    return base64.b64encode(raw_bytes).decode("ascii")


def _audit_contact_sheet_gemini_vision(
    slot_items: list[tuple[int, Path]],
    club_sport_focus: str,
    article_title: str,
    config: dict[str, Any] | None = None,
    save_debug_path: Path | None = None,
    log_cb: LogCallback | None = None,
) -> dict[int, str]:
    """
    Envia a grade 5x5 em UMA ÚNICA chamada ao `gemini-3-flash-preview` para auditar todas as fotos de uma vez.
    Retorna dict `{slot_idx: motivo_rejeicao}` apenas para fotos sujas ou fora de contexto.
    """
    if not slot_items:
        return {}
    cfg = config or {}
    api_key = str(cfg.get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        _log(log_cb, "[Vision] Sem chave Gemini API configurada; pulando auditoria Contact Sheet.")
        return {}

    sheet_b64 = _build_contact_sheet_b64(slot_items, save_debug_path=save_debug_path)
    if not sheet_b64:
        return {}

    valid_ids = {idx for idx, _ in slot_items}
    ids_label = ", ".join(f"#{idx:02d}" for idx, _ in slot_items)

    prompt = f"""You are a strict sports broadcast photo editor auditing a contact sheet of candidate photos for a vertical sports news video.

TARGET CLUB / SPORT: {club_sport_focus}
NEWS STORY CONTEXT: {article_title}
NUMBERED TILES PRESENT: {ids_label}

Inspect EVERY numbered tile carefully (ignore our small yellow '#00'..'#21' corner index tag!).
Flag a tile index in `rejected` ONLY if it fails ANY of these 3 quality/relevance rules:
(a) TEXT / ART / THUMBNAIL OVERLAY: Has large overlaid headline text, newspaper cover text, emojis, red arrows, red circles, clickbait YouTube thumbnail graphics, split-screen collage art, or promotional poster text stamped over the image. (Small natural stadium ad boards, jersey sponsors, or tiny unobtrusive photographer credits are OK — DO NOT reject normal match photos because of jersey logos or stadium boards!)
(b) WATERMARK OR BLURRED SIDEBARS: Has a visible stock agency watermark across the photo (Getty/Shutterstock/Alamy/etc.) OR baked-in blurred vertical pillarbox bars on the left/right sides.
(c) OFF-TOPIC / WRONG SUBJECT: Clearly unrelated to this sport or club — e.g., tourist cityscapes, churches, mountains, non-sports celebrities, cartoons/clipart, or a stadium/jersey that clearly belongs to a completely unrelated team not involved in the story.

Return ONLY valid JSON:
{{
  "rejected": [
    {{"index": 3, "reason": "Big headline text and emoji overlay on cover"}},
    {{"index": 11, "reason": "Tourist church building, unrelated to sports"}}
  ]
}}
If ALL tiles are clean real sports photos matching the context, return {{"rejected": []}}."""

    try:
        raw = call_gemini_vision(
            prompt=prompt,
            api_key=api_key,
            images_b64=[sheet_b64],
            expect_json=True,
            temperature=0.1,
            max_tokens=4096,
            timeout=55,
        )
        parsed = _parse_json_strict(raw)
        rejected_map: dict[int, str] = {}
        for item in parsed.get("rejected") or []:
            if isinstance(item, dict):
                raw_idx = item.get("index")
                reason = str(item.get("reason") or "Failed visual quality audit").strip()[:140]
            elif isinstance(item, int):
                raw_idx = item
                reason = "Failed visual quality audit"
            else:
                continue
            try:
                idx_int = int(str(raw_idx).replace("#", "").strip())
            except Exception:
                continue
            if idx_int in valid_ids:
                rejected_map[idx_int] = reason
        return rejected_map
    except Exception as exc:
        _log(log_cb, f"[Vision] Aviso: auditoria Contact Sheet ignorada ({exc}).")
        return {}


def collect_sports_photos(
    article: dict[str, Any],
    beats: list[dict[str, Any]],
    versus_card: dict[str, Any],
    preset_cfg: dict[str, Any],
    photos_dir: Path,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """
    Coleta 20+ fotos reais únicas (width>=1000, height>=650, sharpness>=60) com detecção facial OpenCV
    e Auditoria Visual em 1 chamada via Contact Sheet 5x5 no Gemini 2.5 Flash (+ máx 1 rechecagem).
    Retorna: (lista_meta_beats, meta_versus_left, meta_versus_right).
    """
    photos_dir.mkdir(parents=True, exist_ok=True)
    n_beats = len(beats)
    league = str(preset_cfg.get("league") or "sports")
    lang = str(preset_cfg.get("lang") or "es-MX")
    ddgs_region = "us-en" if lang.lower().startswith("en") else "mx-es"
    ctx_tokens = list(preset_cfg.get("keywords") or [])[:12] + [league]
    fallbacks = list(preset_cfg.get("fallback_queries") or [f'"{preset_cfg.get("focus", "sports")}" photo match'])

    _log(
        log_cb,
        f"[Photos] Buscando {n_beats + 2} fotos editoriais HD (>={MIN_IMG_WIDTH}x{MIN_IMG_HEIGHT}, Laplaciano>={MIN_SHARPNESS_LAPLACIAN:.0f}, OpenCV Face YuNet)...",
    )

    queries: list[str] = []
    for b in beats:
        q = str(b.get("image_query") or "").strip()
        if len(q.split()) <= 2:
            q = f"{q} {league} photo match"
        queries.append(q)
    queries.append(str(versus_card.get("left_image_query") or queries[0]))
    queries.append(str(versus_card.get("right_image_query") or queries[min(1, len(queries) - 1)]))

    candidate_lists: list[list[str]] = [[] for _ in queries]

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        fut_map = {
            ex.submit(_query_image_candidates, q, league, ddgs_region, ctx_tokens): idx
            for idx, q in enumerate(queries)
        }
        done_n = 0
        for fut in concurrent.futures.as_completed(fut_map):
            idx = fut_map[fut]
            try:
                candidate_lists[idx] = fut.result()
            except Exception:
                candidate_lists[idx] = []
            done_n += 1
            if progress_cb and done_n % 4 == 0:
                progress_cb(0.16 + 0.14 * (done_n / len(queries)), f"Buscando fotos HD ({done_n}/{len(queries)})...")

    # Injeta og:image e fotos oficiais da matéria no início se passarem pelo filtro rigoroso
    article_imgs: list[str] = []
    if article.get("og_image") and not _is_blocked_image_url(str(article["og_image"])):
        article_imgs.append(str(article["og_image"]))
    for u in article.get("article_images") or []:
        if u not in article_imgs and not _is_blocked_image_url(u):
            article_imgs.append(u)
    for ai, u in enumerate(article_imgs[: min(3, n_beats)]):
        candidate_lists[ai].insert(0, u)

    global_pool: list[str] = []
    for cl in candidate_lists:
        global_pool.extend(cl[2:10])

    used_urls: set[str] = set()
    used_hashes: list[int] = []
    slot_metas: list[dict[str, Any] | None] = [None] * (n_beats + 2)
    rejected_count = 0

    def _try_fill_slot(slot_idx: int, urls: list[str], filename: str) -> bool:
        nonlocal rejected_count
        for u in urls:
            if u in used_urls:
                continue
            used_urls.add(u)
            meta = _download_and_validate_hd_photo(u, photos_dir / filename)
            if not meta:
                rejected_count += 1
                continue
            if _is_duplicate_hash(meta["dhash"], used_hashes):
                Path(meta["path"]).unlink(missing_ok=True)
                continue
            used_hashes.append(meta["dhash"])
            slot_metas[slot_idx] = meta
            return True
        return False

    for idx in range(n_beats + 2):
        fname = (
            "versus_left.jpg"
            if idx == n_beats
            else ("versus_right.jpg" if idx == n_beats + 1 else f"beat_{idx:02d}.jpg")
        )
        ok = _try_fill_slot(idx, candidate_lists[idx], fname)
        if not ok and global_pool:
            ok = _try_fill_slot(idx, global_pool, fname)
        if progress_cb and (idx + 1) % 3 == 0:
            progress_cb(
                0.30 + 0.16 * ((idx + 1) / (n_beats + 2)),
                f"Validando nitidez & rostos ({idx + 1}/{n_beats + 2})...",
            )

    # Busca extra com queries editoriais de fallback do preset se faltou algum slot
    fb_pool: list[str] = []
    missing = [i for i, m in enumerate(slot_metas) if m is None]
    if missing:
        _log(log_cb, f"[Photos] Buscando fotos editoriais extras para {len(missing)} slot(s) restante(s)...")
        random.shuffle(fallbacks)
        for fq in fallbacks[: max(6, len(missing) + 3)]:
            fb_pool.extend(_query_image_candidates(fq, league, ddgs_region, ctx_tokens))
        for idx in missing:
            fname = (
                "versus_left.jpg"
                if idx == n_beats
                else ("versus_right.jpg" if idx == n_beats + 1 else f"beat_{idx:02d}.jpg")
            )
            _try_fill_slot(idx, fb_pool, fname)

    # ===== AUDITORIA VISUAL EM 1 CHAMADA (GEMINI 2.5 FLASH VISION CONTACT SHEET 5x5) =====
    club_sport_focus = f"{preset_cfg.get('focus', '')} ({league})".strip()
    article_title = str(article.get("title") or "")
    approved_slots: set[int] = set()

    initial_items = [
        (idx, Path(m["path"]))
        for idx, m in enumerate(slot_metas)
        if m is not None and Path(m["path"]).exists()
    ]
    if initial_items:
        if progress_cb:
            progress_cb(0.42, "Auditoria Visual Contact Sheet 5x5 (Gemini 3 Flash)...")
        _log(
            log_cb,
            f"[Vision] Auditando {len(initial_items)} fotos em 1 chamada (Contact Sheet 5x5 • gemini-3-flash-preview)...",
        )
        rejected_r1 = _audit_contact_sheet_gemini_vision(
            slot_items=initial_items,
            club_sport_focus=club_sport_focus,
            article_title=article_title,
            config=config,
            save_debug_path=photos_dir / "_contact_sheet_r1.jpg",
            log_cb=log_cb,
        )
        approved_slots = {idx for idx, _ in initial_items if idx not in rejected_r1}

        if not rejected_r1:
            _log(log_cb, f"[Vision] 100% APROVADO na 1ª rodada! Nenhuma imagem suja ou fora de contexto detectada.")
        else:
            _log(log_cb, f"[Vision] {len(rejected_r1)} foto(s) rejeitada(s) na 1ª rodada — substituindo automaticamente:")
            for r_idx in sorted(rejected_r1):
                _log(log_cb, f"  ✖ #{r_idx:02d} REJEITADA: {rejected_r1[r_idx]}")
                old_m = slot_metas[r_idx]
                if old_m:
                    Path(old_m["path"]).unlink(missing_ok=True)
                slot_metas[r_idx] = None

            # Prepara pool de fallback se necessário
            if not fb_pool:
                random.shuffle(fallbacks)
                for fq in fallbacks[: max(5, len(rejected_r1) + 2)]:
                    fb_pool.extend(_query_image_candidates(fq, league, ddgs_region, ctx_tokens))

            replaced_items: list[tuple[int, Path]] = []
            for r_idx in sorted(rejected_r1):
                fname = (
                    "versus_left.jpg"
                    if r_idx == n_beats
                    else ("versus_right.jpg" if r_idx == n_beats + 1 else f"beat_{r_idx:02d}.jpg")
                )
                ok = _try_fill_slot(r_idx, candidate_lists[r_idx], fname)
                if not ok and global_pool:
                    ok = _try_fill_slot(r_idx, global_pool, fname)
                if not ok and fb_pool:
                    ok = _try_fill_slot(r_idx, fb_pool, fname)
                if ok and slot_metas[r_idx] is not None:
                    replaced_items.append((r_idx, Path(slot_metas[r_idx]["path"])))

            # Máximo 1 rodada de rechecagem apenas nas fotos recém-substituídas
            if replaced_items:
                if progress_cb:
                    progress_cb(0.46, f"Rechecagem Vision em {len(replaced_items)} substituta(s)...")
                rejected_r2 = _audit_contact_sheet_gemini_vision(
                    slot_items=replaced_items,
                    club_sport_focus=club_sport_focus,
                    article_title=article_title,
                    config=config,
                    save_debug_path=photos_dir / "_contact_sheet_r2.jpg",
                    log_cb=log_cb,
                )
                for r_idx, _ in replaced_items:
                    if r_idx in rejected_r2:
                        _log(
                            log_cb,
                            f"  ✖ #{r_idx:02d} substituta também rejeitada ({rejected_r2[r_idx]}); usando foto limpa já aprovada não adjacente.",
                        )
                        if slot_metas[r_idx]:
                            Path(slot_metas[r_idx]["path"]).unlink(missing_ok=True)
                        slot_metas[r_idx] = None
                    else:
                        approved_slots.add(r_idx)
                        rm = slot_metas[r_idx]
                        if rm:
                            _log(
                                log_cb,
                                f"  ✔ #{r_idx:02d} SUBSTITUÍDA E APROVADA: {rm['width']}x{rm['height']} | sharp={rm['sharpness']:.1f} | {rm['layoutMode']}",
                            )

    valid_existing = [
        m
        for idx, m in enumerate(slot_metas)
        if m is not None and Path(m["path"]).exists() and (not approved_slots or idx in approved_slots)
    ] or [m for m in slot_metas if m is not None and Path(m["path"]).exists()]
    if not valid_existing:
        raise RuntimeError(
            "Nenhuma foto atingiu o critério mínimo HD (>=1000x650 e Laplaciano >= 60). Verifique a conexão ou o termo de busca."
        )

    final_beats: list[dict[str, Any]] = []
    for i in range(n_beats):
        m = slot_metas[i]
        if m is not None and Path(m["path"]).exists():
            final_beats.append(m)
        else:
            prev_p = final_beats[-1]["path"] if final_beats else None
            next_p = slot_metas[i + 1]["path"] if (i + 1 < n_beats and slot_metas[i + 1]) else None
            cands = [vm for vm in valid_existing if vm["path"] not in (prev_p, next_p)] or [
                vm for vm in valid_existing if vm["path"] != prev_p
            ] or valid_existing
            pick = dict(cands[i % len(cands)])
            clone = photos_dir / f"beat_{i:02d}_alt.jpg"
            with Image.open(pick["path"]) as im:
                ImageOps.mirror(im).save(clone, format="JPEG", quality=92)
            pick["path"] = clone
            pick["focusX"] = round(100.0 - float(pick.get("focusX", 50.0)), 1)
            final_beats.append(pick)

    v_left = (
        slot_metas[n_beats]
        if (slot_metas[n_beats] and Path(slot_metas[n_beats]["path"]).exists())
        else final_beats[0]
    )
    v_right = (
        slot_metas[n_beats + 1]
        if (slot_metas[n_beats + 1] and Path(slot_metas[n_beats + 1]["path"]).exists())
        else final_beats[min(2, len(final_beats) - 1)]
    )

    # Relatório completo por beat no log (resolução WxH, nitidez Laplaciano, rosto e layoutMode!)
    unique_count = sum(1 for m in final_beats if "_alt" not in Path(m["path"]).name)
    fc_n = sum(1 for m in final_beats if m["layoutMode"] == "framed_cinema")
    ff_n = sum(1 for m in final_beats if m["layoutMode"] == "fullscreen_face")
    _log(
        log_cb,
        f"[Photos] {unique_count}/{n_beats} fotos HD únicas aprovadas ({rejected_count} rejeitadas por baixa res/borrão) • framed_cinema={fc_n}, fullscreen_face={ff_n}:",
    )
    for bi, m in enumerate(final_beats, 1):
        face_str = f"YES ({m['focusX']:.0f}%,{m['focusY']:.0f}%)" if m["hasFace"] else "NO"
        _log(
            log_cb,
            f"  Beat #{bi:02d} | {m['width']}x{m['height']} (AR {m['aspectRatio']:.2f}) | Sharp: {m['sharpness']:6.1f} | Face: {face_str:14s} | Mode: {m['layoutMode']}",
        )
    _log(
        log_cb,
        f"  Versus L | {v_left['width']}x{v_left['height']} | Sharp: {v_left['sharpness']:6.1f} | Focus: ({v_left['focusX']:.0f}%,{v_left['focusY']:.0f}%)\n"
        f"  Versus R | {v_right['width']}x{v_right['height']} | Sharp: {v_right['sharpness']:6.1f} | Focus: ({v_right['focusX']:.0f}%,{v_right['focusY']:.0f}%)",
    )

    return final_beats, v_left, v_right


# ==================== 4. VOZ ÚNICA (1 CHAMADA GEMINI TTS) + ALINHAMENTO FASTER-WHISPER ====================
def _wav_duration_sec(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        rate = wf.getframerate() or 24000
        return wf.getnframes() / float(rate)


def _write_silence_wav(wav_path: Path, duration_sec: float, sample_rate: int = 24000) -> Path:
    nframes = max(1, int(round(max(0.02, duration_sec) * sample_rate)))
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)
    return wav_path


def _detect_silence_midpoints(
    wav_path: Path,
    ffmpeg: str,
    cancel_token: CancellationToken | None = None,
) -> list[float]:
    try:
        proc = run_cancellable_subprocess(
            [ffmpeg, "-i", str(wav_path), "-af", "silencedetect=noise=-34dB:d=0.08", "-f", "null", "-"],
            cancel_token=cancel_token,
            capture_output=True,
            text=True,
            timeout=25,
        )
        stderr = proc.stderr or ""
        starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", stderr)]
        ends = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", stderr)]
        return [(s + e) / 2.0 for s, e in zip(starts, ends) if e > s]
    except JobCancelledError:
        raise
    except Exception:
        return []


def _process_single_narration_wav(
    raw_audio: Path,
    dst_wav: Path,
    speed: float,
    tail_pad: float,
    ffmpeg: str,
    cancel_token: CancellationToken | None = None,
) -> float:
    """Padroniza 24kHz mono PCM, remove silêncio morto com folga segura nas pontas (65ms inicial + pad final) para nunca cortar a 1ª ou última sílaba."""
    sp = max(0.95, min(1.20, float(speed)))
    safe_tail = max(0.45, float(tail_pad))
    pad_filter = f",apad=pad_dur={safe_tail:.3f}"
    af = (
        f"silenceremove=start_periods=1:start_duration=0.02:start_threshold=-48dB,"
        f"areverse,silenceremove=start_periods=1:start_duration=0.04:start_threshold=-48dB,areverse,"
        f"atempo={sp:.4f},"
        f"acompressor=threshold=-16dB:ratio=2.8:attack=5:release=60,"
        f"adelay=65|65"
        f"{pad_filter}"
    )
    run_cancellable_subprocess(
        [ffmpeg, "-y", "-i", str(raw_audio), "-af", af, "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(dst_wav)],
        cancel_token=cancel_token,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=40,
    )
    return _wav_duration_sec(dst_wav)


def _load_wav_as_float32_16k(wav_path: Path) -> np.ndarray:
    """Lê WAV PCM mono 16-bit direto via stdlib `wave` + `numpy` e reamostra para 16kHz float32 (evita bug do PyAV 19)."""
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        nch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if nch > 1:
        pcm = pcm.reshape(-1, nch).mean(axis=1)
    if sr != 16000 and len(pcm) > 1:
        target_len = int(round(len(pcm) * 16000.0 / float(sr)))
        x_old = np.linspace(0.0, 1.0, len(pcm), endpoint=False)
        x_new = np.linspace(0.0, 1.0, target_len, endpoint=False)
        pcm = np.interp(x_new, x_old, pcm).astype(np.float32)
    return pcm


def _transcribe_words_faster_whisper(
    wav_path: Path,
    lang: str,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """Extrai timestamps reais palavra-por-palavra usando `faster-whisper` modelo `base` em CPU (~4s)."""
    global _WHISPER_MODEL_CACHE
    from faster_whisper import WhisperModel

    lang_code = "en" if lang.lower().startswith("en") else "es"
    if _WHISPER_MODEL_CACHE is None:
        _log(log_cb, "[Whisper] Carregando faster-whisper modelo 'base' (CPU int8)...")
        _WHISPER_MODEL_CACHE = WhisperModel("base", device="cpu", compute_type="int8")

    audio_16k = _load_wav_as_float32_16k(wav_path)
    segments, _ = _WHISPER_MODEL_CACHE.transcribe(
        audio_16k,
        language=lang_code,
        word_timestamps=True,
        vad_filter=False,
        beam_size=1,
    )
    out: list[dict[str, Any]] = []
    for seg in segments:
        for w in seg.words or []:
            txt = (w.word or "").strip()
            if txt:
                out.append(
                    {
                        "text": txt,
                        "norm": re.sub(r"[^a-z0-9]", "", normalize_text(txt)),
                        "start": float(w.start),
                        "end": float(w.end),
                    }
                )
    _log(log_cb, f"[Whisper] Alinhamento real concluído: {len(out)} palavras com timestamp exato!")
    return out


def _align_script_words_to_whisper(
    beat_texts: list[str],
    whisper_words: list[dict[str, Any]],
    total_dur: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Mapeia os timestamps exatos do Whisper sobre as palavras oficiais do roteiro (preservando ortografia,
    acentos e pontuação perfeitos!) e calcula `startSec`/`endSec` exatos de cada beat.
    """
    # Achata palavras do roteiro mantendo o índice do beat dono de cada palavra
    script_tokens: list[dict[str, Any]] = []
    for b_idx, b_txt in enumerate(beat_texts):
        for tok in re.findall(r"[^\s]+", b_txt):
            script_tokens.append(
                {
                    "beat": b_idx,
                    "text": tok,
                    "norm": re.sub(r"[^a-z0-9]", "", normalize_text(tok)),
                }
            )

    n_s = len(script_tokens)
    n_w = len(whisper_words)
    if n_s == 0:
        return [], []

    s_norms = [t["norm"] for t in script_tokens]
    w_norms = [w["norm"] for w in whisper_words]

    # Alinhamento monotônico SequenceMatcher: atribui timestamps âncora exatos onde há match
    anchors: list[tuple[float, float] | None] = [None] * n_s
    matcher = difflib.SequenceMatcher(None, s_norms, w_norms, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                ww = whisper_words[j1 + k]
                anchors[i1 + k] = (ww["start"], ww["end"])
        elif tag == "replace" and (i2 - i1) > 0 and (j2 - j1) > 0:
            # Interpola dentro do span exato do Whisper para trechos com grafia ligeiramente diferente
            span_s = whisper_words[j1]["start"]
            span_e = whisper_words[j2 - 1]["end"]
            sub_cnt = i2 - i1
            step = max(0.05, (span_e - span_s) / sub_cnt)
            for k in range(sub_cnt):
                anchors[i1 + k] = (span_s + k * step, span_s + (k + 1) * step)

    # Preenche eventuais palavras sem âncora por interpolação linear entre os vizinhos ancorados
    speech_end = max(1.0, whisper_words[-1]["end"] if n_w else total_dur - 0.5)
    idx = 0
    while idx < n_s:
        if anchors[idx] is not None:
            idx += 1
            continue
        run_start = idx
        while idx < n_s and anchors[idx] is None:
            idx += 1
        run_end = idx
        t_left = anchors[run_start - 1][1] if run_start > 0 and anchors[run_start - 1] else 0.04
        t_right = anchors[run_end][0] if run_end < n_s and anchors[run_end] else speech_end
        t_right = max(t_left + 0.08 * (run_end - run_start), t_right)
        step = (t_right - t_left) / (run_end - run_start)
        for k in range(run_end - run_start):
            anchors[run_start + k] = (t_left + k * step, t_left + (k + 1) * step)

    # Monta `words` finais ordenados e sem overlaps
    all_words: list[dict[str, Any]] = []
    beat_word_spans: dict[int, list[tuple[float, float]]] = {i: [] for i in range(len(beat_texts))}
    prev_end = 0.0
    for st, anc in zip(script_tokens, anchors):
        s_t, e_t = anc if anc else (prev_end, prev_end + 0.25)
        s_t = max(prev_end, min(total_dur - 0.06, s_t))
        e_t = max(s_t + 0.06, min(total_dur, e_t))
        prev_end = e_t
        all_words.append({"text": st["text"], "start": round(s_t, 3), "end": round(e_t, 3)})
        beat_word_spans[st["beat"]].append((s_t, e_t))

    # Constrói `beatTimings` contínuos (zero buraco preto entre cortes!)
    raw_starts: list[float] = []
    for b_idx in range(len(beat_texts)):
        spans = beat_word_spans.get(b_idx) or []
        if spans:
            raw_starts.append(spans[0][0])
        else:
            raw_starts.append(raw_starts[-1] + 2.0 if raw_starts else 0.0)
    if raw_starts:
        raw_starts[0] = 0.0

    beat_timings: list[dict[str, Any]] = []
    for b_idx, b_txt in enumerate(beat_texts):
        s_sec = raw_starts[b_idx]
        e_sec = raw_starts[b_idx + 1] if b_idx + 1 < len(beat_texts) else total_dur
        if e_sec <= s_sec + 0.4:
            e_sec = min(total_dur, s_sec + 0.5)
        beat_timings.append(
            {
                "index": b_idx,
                "startSec": round(s_sec, 3),
                "endSec": round(e_sec, 3),
                "text": b_txt,
            }
        )
    if beat_timings:
        beat_timings[-1]["endSec"] = round(total_dur, 3)
    return beat_timings, all_words


def _fallback_align_by_pauses(
    beat_texts: list[str],
    speech_dur: float,
    total_dur: float,
    silence_mids: list[float],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fallback de alinhamento proporcional encaixado em pausas reais caso faster-whisper falhe."""
    k = len(beat_texts)
    weights = [max(4.0, float(len(re.sub(r"\s+", "", t)))) + 3.0 for t in beat_texts]
    total_w = sum(weights) or 1.0
    expected_cuts: list[float] = []
    acc = 0.0
    for w in weights[:-1]:
        acc += w
        expected_cuts.append(speech_dur * (acc / total_w))

    snapped: list[float] = []
    prev_c = 0.5
    for idx, exp_t in enumerate(expected_cuts):
        max_allow = speech_dur - 0.6 * (len(expected_cuts) - idx)
        best_t = exp_t
        best_dist = 0.55
        for sm in silence_mids:
            if prev_c + 0.8 <= sm <= max_allow:
                d = abs(sm - exp_t)
                if d < best_dist:
                    best_dist = d
                    best_t = sm
        best_t = max(prev_c + 0.8, min(max_allow, best_t))
        snapped.append(best_t)
        prev_c = best_t

    beat_timings: list[dict[str, Any]] = []
    all_words: list[dict[str, Any]] = []
    cur = 0.0
    for b_idx, b_txt in enumerate(beat_texts):
        nxt = snapped[b_idx] if b_idx < k - 1 else total_dur
        talk_end = snapped[b_idx] if b_idx < k - 1 else speech_dur
        beat_timings.append(
            {"index": b_idx, "startSec": round(cur, 3), "endSec": round(nxt, 3), "text": b_txt}
        )
        for wt in _estimate_word_timings(b_txt, max(0.35, talk_end - cur)):
            all_words.append({"text": wt.text, "start": round(cur + wt.start, 3), "end": round(cur + wt.end, 3)})
        cur = nxt
    return beat_timings, all_words


def _sanitize_subtitle_alignment(
    beat_timings: list[dict[str, Any]],
    all_words: list[dict[str, Any]],
    total_dur: float,
    speech_dur: float,
    log_cb: LogCallback | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Trava de sanidade nas legendas / `faster-whisper`:
    - Detecta qualquer gap sem legenda > 1.2s entre beats consecutivos OU qualquer beat comprimido
      com taxa irreal (> 6.5 palavras/seg ou duração < 1.2s para frases com >= 7 palavras), ou cauda
      final descompassada (> 1.8s antes do fim real da fala).
    - Recalcula apenas os trechos anômalos (agrupando beats afetados contíguos) distribuindo o intervalo
      real de áudio proporcionalmente por peso de palavras/caracteres via `_estimate_word_timings`.
    """
    if not beat_timings or not all_words:
        return beat_timings, all_words

    n_beats = len(beat_timings)
    beat_word_ranges: list[tuple[int, int]] = []
    cursor = 0
    for bt in beat_timings:
        w_cnt = len(str(bt.get("text") or "").split())
        end_c = min(len(all_words), cursor + w_cnt)
        beat_word_ranges.append((cursor, end_c))
        cursor = end_c
    if cursor != len(all_words):
        beat_word_ranges = []
        for bt in beat_timings:
            s_b, e_b = float(bt["startSec"]), float(bt["endSec"])
            idxs = [i for i, w in enumerate(all_words) if s_b - 0.05 <= float(w["start"]) < e_b + 0.02]
            beat_word_ranges.append((idxs[0], idxs[-1] + 1) if idxs else (0, 0))

    anomalous: set[int] = set()
    reasons: list[str] = []

    for i, bt in enumerate(beat_timings):
        w_cnt = len(str(bt.get("text") or "").split())
        ws_idx, we_idx = beat_word_ranges[i]
        b_words = all_words[ws_idx:we_idx] if we_idx > ws_idx else []
        if b_words:
            b_start = float(b_words[0]["start"])
            b_end = float(b_words[-1]["end"])
        else:
            b_start = float(bt["startSec"])
            b_end = float(bt["endSec"])
        dur = max(0.05, b_end - b_start)
        wps = w_cnt / dur

        if wps > 6.5:
            anomalous.add(i)
            reasons.append(f"B#{i + 1:02d} {wps:.1f}w/s")
        elif w_cnt >= 7 and dur < 1.2:
            anomalous.add(i)
            reasons.append(f"B#{i + 1:02d} {w_cnt}w em {dur:.2f}s")

        if i + 1 < n_beats:
            ns_idx, ne_idx = beat_word_ranges[i + 1]
            nxt_words = all_words[ns_idx:ne_idx] if ne_idx > ns_idx else []
            nxt_start = float(nxt_words[0]["start"]) if nxt_words else float(beat_timings[i + 1]["startSec"])
            gap = nxt_start - b_end
            if gap > 1.2:
                anomalous.add(i)
                anomalous.add(i + 1)
                reasons.append(f"gap B#{i + 1:02d}->B#{i + 2:02d} ({gap:.2f}s)")

    if all_words and speech_dur > 5.0:
        last_w_end = float(all_words[-1]["end"])
        if speech_dur - last_w_end > 1.8:
            anomalous.add(n_beats - 1)
            if n_beats >= 2:
                anomalous.add(n_beats - 2)
            reasons.append(f"cauda final ({speech_dur - last_w_end:.2f}s antes do fim da fala)")

    if not anomalous:
        return beat_timings, all_words

    sorted_anom = sorted(anomalous)
    spans: list[tuple[int, int]] = []
    cur_s = sorted_anom[0]
    cur_e = sorted_anom[0]
    for bi in sorted_anom[1:]:
        if bi <= cur_e + 1:
            cur_e = bi
        else:
            spans.append((cur_s, cur_e))
            cur_s = cur_e = bi
    spans.append((cur_s, cur_e))

    expanded_spans: list[tuple[int, int]] = []
    for s_i, e_i in spans:
        if s_i == e_i:
            if s_i > 0:
                s_i -= 1
            elif e_i + 1 < n_beats:
                e_i += 1
        if expanded_spans and s_i <= expanded_spans[-1][1] + 1:
            expanded_spans[-1] = (expanded_spans[-1][0], max(expanded_spans[-1][1], e_i))
        else:
            expanded_spans.append((s_i, e_i))

    fixed_beats = [dict(b) for b in beat_timings]
    fixed_words = [dict(w) for w in all_words]

    for s_i, e_i in expanded_spans:
        if s_i == 0:
            win_start = 0.0
        else:
            p_ws, p_we = beat_word_ranges[s_i - 1]
            win_start = float(fixed_words[p_we - 1]["end"]) + 0.06 if p_we > p_ws else float(fixed_beats[s_i]["startSec"])

        if e_i >= n_beats - 1:
            win_end = max(win_start + 1.0, min(total_dur - 0.15, max(speech_dur, float(fixed_beats[-1]["endSec"]) - 1.25)))
        else:
            n_ws, n_we = beat_word_ranges[e_i + 1]
            win_end = float(fixed_words[n_ws]["start"]) - 0.05 if n_we > n_ws else float(fixed_beats[e_i + 1]["startSec"])

        if win_end <= win_start + 0.4:
            continue

        weights = [max(5.0, float(len(re.sub(r"\s+", "", str(fixed_beats[bi]["text"]))))) + 3.0 for bi in range(s_i, e_i + 1)]
        tot_w = sum(weights) or 1.0
        span_dur = win_end - win_start
        cur_t = win_start
        for offset, bi in enumerate(range(s_i, e_i + 1)):
            b_dur = span_dur * (weights[offset] / tot_w)
            b_end_t = cur_t + b_dur
            fixed_beats[bi]["startSec"] = round(0.0 if bi == 0 else cur_t, 3)
            fixed_beats[bi]["endSec"] = round(total_dur if bi == n_beats - 1 else b_end_t, 3)

            ws_idx, we_idx = beat_word_ranges[bi]
            est_w = _estimate_word_timings(str(fixed_beats[bi]["text"]), max(0.35, b_dur - 0.04))
            if we_idx > ws_idx and len(est_w) == (we_idx - ws_idx):
                for k, wt in enumerate(est_w):
                    fixed_words[ws_idx + k]["start"] = round(cur_t + wt.start, 3)
                    fixed_words[ws_idx + k]["end"] = round(cur_t + wt.end, 3)
            cur_t = b_end_t

    if fixed_beats:
        fixed_beats[0]["startSec"] = 0.0
        for i in range(len(fixed_beats) - 1):
            fixed_beats[i]["endSec"] = fixed_beats[i + 1]["startSec"]
        fixed_beats[-1]["endSec"] = round(total_dur, 3)

    _log(
        log_cb,
        f"[Subtitle Sanity] Anomalia corrigida automaticamente em {len(anomalous)} beat(s) ({', '.join(reasons[:5])}) -> timestamps recalculados proporcionalmente!",
    )
    return fixed_beats, fixed_words


def build_synced_sports_audio(
    beats: list[dict[str, Any]],
    preset_cfg: dict[str, Any],
    voice_choice: str,
    audio_dir: Path,
    config: dict[str, Any],
    target_dur_min: float = 61.5,
    target_dur_max: float = 66.5,
    target_dur_ideal: float = 63.0,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> dict[str, Any]:
    """
    VOZ 100% CONSISTENTE (ZERO TROCA DE TIMBRE):
    1. Envia o texto contínuo completo dos 18–24 beats em UMA ÚNICA chamada ao Gemini Flash TTS.
    2. Aplica FFmpeg `atempo` suave (1.04x–1.15x) + pad final discreto para travar entre 62.5s e 67.5s.
    3. Alinha cada palavra e corte de beat com `faster-whisper` (`base` CPU) — fallback por pausas se falhar.
    """
    check_cancelled(cancel_token)
    audio_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    lang = str(preset_cfg.get("lang") or "es-MX")
    is_en = lang.lower().startswith("en")

    beat_texts = [normalize_text_for_tts(str(b["text"]), idioma=lang) for b in beats]
    full_script_text = " ".join(beat_texts)

    tts_cfg = dict(config)
    tts_cfg["idioma"] = lang
    tts_cfg["provedor_voz"] = "auto"
    tts_cfg["tts_voz"] = (
        ("en-US-AndrewNeural" if "puck" in voice_choice.lower() else "en-US-BrianNeural")
        if is_en
        else ("es-MX-JorgeNeural" if "puck" in voice_choice.lower() else "es-MX-LibertoNeural")
    )
    tts_cfg["tts_velocidade"] = "+10%"
    tts_cfg["gemini_api_key"] = load_gemini_api_key()

    if progress_cb:
        progress_cb(0.49, "Sintetizando narração única (1 chamada Gemini TTS)...")
    _log(log_cb, f"[Audio] Gerando narração contínua em UMA ÚNICA chamada ({len(full_script_text.split())} palavras)...")

    raw_audio, raw_dur, _ = synthesize_pro_voice(
        text=full_script_text,
        work_dir=audio_dir / "single_take",
        config=tts_cfg,
        provider="auto",
        voice_style=voice_choice,
        log_cb=log_cb,
    )

    # Passo 1: mede duração limpa a 1.08x e ajusta `atempo` dentro de [0.96x, 1.16x] p/ faixa alvo adaptativa (38–50s ou 62–68s)
    check_cancelled(cancel_token)
    probe_wav = audio_dir / "probe_108.wav"
    dur_at_108 = _process_single_narration_wav(
        raw_audio, probe_wav, speed=1.08, tail_pad=0.0, ffmpeg=ffmpeg, cancel_token=cancel_token
    )
    raw_trimmed_est = dur_at_108 * 1.08

    target_speed = 1.08
    tail_pad = 1.40  # Corte exato ~1.4s após o fim real da fala — NUNCA deixa tela congelada em silêncio!
    est_total = dur_at_108 + tail_pad

    if est_total > target_dur_max or est_total < target_dur_min:
        desired_speech = max(25.0, target_dur_ideal - tail_pad)
        target_speed = max(0.96, min(1.16, raw_trimmed_est / desired_speech))

    final_wav = audio_dir / "narration_sports_65s.wav"
    speech_dur = _process_single_narration_wav(
        raw_audio, final_wav, speed=target_speed, tail_pad=0.0, ffmpeg=ffmpeg, cancel_token=cancel_token
    )

    # Trava rígida anti-congelamento: NUNCA adiciona mais de 1.5s de respiro após o fim da narração!
    tail_pad = 1.45
    real_total = round(
        _process_single_narration_wav(
            raw_audio, final_wav, speed=target_speed, tail_pad=tail_pad, ffmpeg=ffmpeg, cancel_token=cancel_token
        ),
        2,
    )
    total_words = len(full_script_text.split())
    wpm = int(round((total_words / max(1.0, speech_dur)) * 60))
    _log(
        log_cb,
        f"[Audio] Voz única pronta ({target_speed:.2f}x • {wpm} WPM • timbre 100% constante): {total_words} palavras em {real_total:.2f}s (fala={speech_dur:.2f}s + {tail_pad:.2f}s)!",
    )

    # Passo 2: alinhamento palavra-a-palavra via `faster-whisper` (`base` CPU)
    check_cancelled(cancel_token)
    if progress_cb:
        progress_cb(0.60, "Alinhando cortes e legendas com faster-whisper...")

    beat_timings: list[dict[str, Any]]
    all_words: list[dict[str, Any]]
    try:
        whisper_words = _transcribe_words_faster_whisper(final_wav, lang=lang, log_cb=log_cb)
        check_cancelled(cancel_token)
        if len(whisper_words) >= max(20, int(total_words * 0.55)):
            # Se o Whisper detectar que a última palavra terminou muito antes de `real_total`, corta o áudio exatamente em `last_word + 1.5s`!
            last_w_end = max(w["end"] for w in whisper_words)
            if real_total - last_w_end > 2.0:
                trimmed_total = round(last_w_end + 1.5, 2)
                trim_tmp = audio_dir / "narration_trimmed.wav"
                run_cancellable_subprocess(
                    [ffmpeg, "-y", "-i", str(final_wav), "-t", f"{trimmed_total:.3f}", "-c:a", "pcm_s16le", str(trim_tmp)],
                    cancel_token=cancel_token,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=25,
                )
                shutil.move(str(trim_tmp), str(final_wav))
                _log(log_cb, f"[Audio] Anti-congelamento: cauda silenciosa removida -> corte exato em {trimmed_total:.2f}s (1.5s após a última palavra @ {last_w_end:.2f}s).")
                real_total = trimmed_total
            beat_timings, all_words = _align_script_words_to_whisper(beat_texts, whisper_words, real_total)
            beat_timings, all_words = _sanitize_subtitle_alignment(
                beat_timings,
                all_words,
                total_dur=real_total,
                speech_dur=speech_dur,
                log_cb=log_cb,
            )
        else:
            raise RuntimeError(f"Poucas palavras retornadas pelo Whisper ({len(whisper_words)})")
    except JobCancelledError:
        raise
    except Exception as exc:
        _log(log_cb, f"[Whisper] Fallback para alinhamento por pausas ({exc})...")
        sil_mids = _detect_silence_midpoints(final_wav, ffmpeg, cancel_token=cancel_token)
        beat_timings, all_words = _fallback_align_by_pauses(beat_texts, speech_dur, real_total, sil_mids)

    return {
        "narrationPath": str(final_wav),
        "totalDurationSec": real_total,
        "speedFactor": round(target_speed, 2),
        "beatTimings": beat_timings,
        "words": all_words,
    }


def _format_srt_ts(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000.0)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _export_synced_srt(
    words: list[dict[str, Any]],
    beat_timings: list[dict[str, Any]],
    srt_path: Path,
    log_cb: LogCallback | None = None,
) -> Path:
    """
    Exporta arquivo `.srt` sincronizado usando os timestamps de palavras do `faster-whisper`
    (agrupados em blocos curtos e legíveis) ou `beatTimings` como fallback.
    """
    cues: list[tuple[float, float, str]] = []
    if words:
        buf_words: list[str] = []
        cue_start: float | None = None
        cue_end: float = 0.0

        def _flush() -> None:
            nonlocal buf_words, cue_start, cue_end
            if buf_words and cue_start is not None:
                s = max(0.0, cue_start)
                e = max(s + 0.25, cue_end)
                cues.append((s, e, " ".join(buf_words).strip()))
            buf_words = []
            cue_start = None
            cue_end = 0.0

        for w in words:
            txt = str(w.get("text") or "").strip()
            if not txt:
                continue
            ws = float(w.get("start") or 0.0)
            we = max(ws + 0.08, float(w.get("end") or (ws + 0.2)))
            if cue_start is not None:
                gap = ws - cue_end
                projected_len = len(" ".join(buf_words)) + 1 + len(txt)
                if gap >= 0.45 or len(buf_words) >= 6 or projected_len > 38:
                    _flush()
            if cue_start is None:
                cue_start = ws
            buf_words.append(txt)
            cue_end = we
            if re.search(r"[.!?]$", txt) and len(buf_words) >= 2:
                _flush()
        _flush()
    elif beat_timings:
        for bt in beat_timings:
            txt = str(bt.get("text") or "").strip()
            if not txt:
                continue
            s = max(0.0, float(bt.get("startSec") or 0.0))
            e = max(s + 0.35, float(bt.get("endSec") or (s + 1.5)))
            cues.append((s, e, txt))

    # Garante timestamps estritamente crescentes e sem sobreposição
    cleaned_cues: list[tuple[float, float, str]] = []
    prev_end = 0.0
    for s, e, txt in cues:
        ns = max(prev_end, s)
        ne = max(ns + 0.22, e)
        cleaned_cues.append((ns, ne, txt))
        prev_end = ne

    blocks: list[str] = []
    for idx, (s, e, txt) in enumerate(cleaned_cues, 1):
        blocks.append(f"{idx}\n{_format_srt_ts(s)} --> {_format_srt_ts(e)}\n{txt}\n")

    srt_path.write_text("\n".join(blocks), encoding="utf-8")
    _log(log_cb, f"[SRT] Legenda sincronizada exportada: {srt_path.name} ({len(cleaned_cues)} blocos).")
    return srt_path


# ==================== 5. STAGE & RENDER REMOTION `SportsViral65s` ====================
def _load_media_preview_frame(meta: dict[str, Any]) -> Image.Image | None:
    """Carrega 1 frame PIL RGB de um beat (imagem direta ou keyframe do clipe de vídeo)."""
    if not meta:
        return None
    is_vid = meta.get("mediaType") == "video"
    if is_vid:
        thumb = meta.get("thumbPath")
        if thumb and Path(thumb).exists():
            try:
                with Image.open(thumb) as im:
                    return im.convert("RGB")
            except Exception:
                pass
        vid_p = Path(meta.get("path") or "")
        if vid_p.exists():
            try:
                cap = cv2.VideoCapture(str(vid_p))
                if cap.isOpened():
                    n_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, n_f // 2))
                    ok, frm = cap.read()
                    cap.release()
                    if ok and frm is not None:
                        return Image.fromarray(cv2.cvtColor(frm, cv2.COLOR_BGR2RGB))
                cap.release()
            except Exception:
                pass
        return None
    img_p = Path(meta.get("path") or "")
    if img_p.exists():
        try:
            with Image.open(img_p) as im:
                return im.convert("RGB")
        except Exception:
            pass
    return None


def _fit_cover_with_focus(im: Image.Image, target_w: int, target_h: int, focus_x: float = 50.0, focus_y: float = 30.0) -> Image.Image:
    """Recorta e redimensiona mantendo proporção (cover) guiado por (focusX, focusY)."""
    w, h = im.size
    if w <= 0 or h <= 0:
        return Image.new("RGB", (target_w, target_h), color=(15, 17, 21))
    scale = max(target_w / float(w), target_h / float(h))
    nw, nh = max(target_w, int(round(w * scale))), max(target_h, int(round(h * scale)))
    resized = im.resize((nw, nh), Image.Resampling.BILINEAR)
    cx = int(round((focus_x / 100.0) * nw))
    cy = int(round((focus_y / 100.0) * nh))
    x0 = max(0, min(nw - target_w, cx - target_w // 2))
    y0 = max(0, min(nh - target_h, cy - target_h // 2))
    return resized.crop((x0, y0, x0 + target_w, y0 + target_h))


def _generate_preview_grid_jpg(
    beats: list[dict[str, Any]],
    final_beat_metas: list[dict[str, Any]],
    open_left_meta: dict[str, Any],
    open_right_meta: dict[str, Any],
    versus_card: dict[str, Any],
    versus_enabled: bool,
    v_left_meta: dict[str, Any],
    v_right_meta: dict[str, Any],
    out_path: Path,
    header_title: str = "",
    opening_split_enabled: bool = True,
    log_cb: LogCallback | None = None,
) -> Path | None:
    """
    Gera `preview_grid.jpg` (grade 5x4 numerada) com 1 frame de cada beat usado no vídeo final
    para conferência visual completa em 5 segundos!
    """
    n_beats = len(final_beat_metas)
    if n_beats == 0:
        return None

    cols = 5
    rows = max(3, math.ceil(n_beats / cols))
    tile_w, tile_h = 240, 340
    header_h = 46
    pad = 10
    canvas_w = cols * tile_w + (cols + 1) * pad
    canvas_h = header_h + rows * tile_h + (rows + 1) * pad

    grid = Image.new("RGB", (canvas_w, canvas_h), color=(15, 17, 21))
    draw = ImageDraw.Draw(grid)

    try:
        font_hdr = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 18)
        font_tag = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 14)
        font_sub = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 12)
    except Exception:
        font_hdr = ImageFont.load_default()
        font_tag = font_hdr
        font_sub = font_hdr

    # Barra superior limpa e sóbria
    draw.rectangle([0, 0, canvas_w, header_h], fill=(22, 25, 32))
    draw.line([(0, header_h - 1), (canvas_w, header_h - 1)], fill=(38, 42, 52), width=1)
    hdr_txt = header_title[:95] if header_title else f"Preview Grid ({n_beats} beats)"
    draw.text((pad + 4, 12), hdr_txt, fill=(243, 244, 246), font=font_hdr)

    vs_idx = int(versus_card.get("beat_index", -1)) if versus_enabled else -1
    img_top_h = 26
    img_bot_h = 30
    frame_h = tile_h - img_top_h - img_bot_h

    for bi in range(n_beats):
        r = bi // cols
        c = bi % cols
        x0 = pad + c * (tile_w + pad)
        y0 = header_h + pad + r * (tile_h + pad)
        pm = final_beat_metas[bi]
        beat_txt = str(beats[bi].get("text") or "").strip() if bi < len(beats) else ""

        # Verifica se este quadrinho traz uma foto de personagem NOVA no cache (destaque em borda amarela!)
        is_new_entity_face = False
        if bi == 0 and opening_split_enabled:
            is_new_entity_face = (
                open_left_meta.get("mediaType") == "image"
                and bool(open_left_meta.get("subjectName"))
                and not bool(open_left_meta.get("fromCache", False))
            )
        elif bi == vs_idx:
            is_new_entity_face = (
                (
                    v_left_meta.get("mediaType") == "image"
                    and bool(v_left_meta.get("subjectName"))
                    and not bool(v_left_meta.get("fromCache", False))
                )
                or (
                    v_right_meta.get("mediaType") == "image"
                    and bool(v_right_meta.get("subjectName"))
                    and not bool(v_right_meta.get("fromCache", False))
                )
            )
        else:
            is_new_entity_face = (
                pm.get("mediaType") == "image"
                and bool(pm.get("subjectName"))
                and not bool(pm.get("fromCache", False))
            )

        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], fill=(22, 25, 32), outline=(42, 47, 58), width=1)

        # Renderiza mídia do beat (Split abertura apenas quando ativo, Split Versus, ou frame único)
        bottom_id_label = f"#{bi + 1:02d} | broll"
        bottom_id_color = (226, 232, 240)
        if bi == 0 and opening_split_enabled:
            im_l = _load_media_preview_frame(open_left_meta)
            im_r = _load_media_preview_frame(open_right_meta)
            half_w = tile_w // 2
            if im_l:
                grid.paste(
                    _fit_cover_with_focus(im_l, half_w - 1, frame_h, float(open_left_meta.get("focusX", 50)), float(open_left_meta.get("focusY", 28))),
                    (x0, y0 + img_top_h),
                )
            if im_r:
                grid.paste(
                    _fit_cover_with_focus(im_r, tile_w - half_w - 1, frame_h, float(open_right_meta.get("focusX", 50)), float(open_right_meta.get("focusY", 30))),
                    (x0 + half_w + 1, y0 + img_top_h),
                )
            draw.line([(x0 + half_w, y0 + img_top_h), (x0 + half_w, y0 + img_top_h + frame_h)], fill=(59, 130, 246), width=2)
            tag_label = f"#{bi + 1:02d}  OPEN SPLIT" + (" · NEW" if is_new_entity_face else "")
            tag_color = (250, 204, 21) if is_new_entity_face else (59, 130, 246)
            open_id = str(open_left_meta.get("subjectName") or open_left_meta.get("sceneCategory") or "open")
            bottom_id_label = f"#{bi + 1:02d} | {open_id}"
            bottom_id_color = (250, 204, 21) if is_new_entity_face else (147, 197, 253)
        elif bi == vs_idx:
            im_l = _load_media_preview_frame(v_left_meta)
            im_r = _load_media_preview_frame(v_right_meta)
            half_w = tile_w // 2
            if im_l:
                grid.paste(
                    _fit_cover_with_focus(im_l, half_w - 1, frame_h, float(v_left_meta.get("focusX", 50)), float(v_left_meta.get("focusY", 28))),
                    (x0, y0 + img_top_h),
                )
            if im_r:
                grid.paste(
                    _fit_cover_with_focus(im_r, tile_w - half_w - 1, frame_h, float(v_right_meta.get("focusX", 50)), float(v_right_meta.get("focusY", 30))),
                    (x0 + half_w + 1, y0 + img_top_h),
                )
            draw.line([(x0 + half_w, y0 + img_top_h), (x0 + half_w, y0 + img_top_h + frame_h)], fill=(250, 204, 21), width=2)
            tag_label = f"#{bi + 1:02d}  VERSUS" + (" · NEW" if is_new_entity_face else "")
            tag_color = (250, 204, 21)
            vl_name = str(v_left_meta.get("subjectName") or versus_card.get("left_label") or "")[:12]
            vr_name = str(v_right_meta.get("subjectName") or v_right_meta.get("sceneCategory") or versus_card.get("right_label") or "")[:11]
            bottom_id_label = f"#{bi + 1:02d} | {vl_name} vs {vr_name}"
            bottom_id_color = (250, 204, 21)
        else:
            im = _load_media_preview_frame(pm)
            if im:
                grid.paste(
                    _fit_cover_with_focus(im, tile_w - 2, frame_h, float(pm.get("focusX", 50)), float(pm.get("focusY", 30))),
                    (x0 + 1, y0 + img_top_h),
                )
            if pm.get("mediaType") == "video":
                cat = str(pm.get("sceneCategory") or "broll")
                src_tag = "CACHE" if pm.get("fromCache") else "NEW"
                short_txt = (beat_txt[:22] + "…") if len(beat_txt) > 23 else beat_txt
                tag_label = f"{short_txt} ({src_tag})" if short_txt else f"VID ({src_tag})"
                tag_color = (148, 163, 184)
                bottom_id_label = f"#{bi + 1:02d} | {cat}"
                bottom_id_color = (203, 213, 225)
            else:
                sname = str(pm.get("subjectName") or "foto")
                tag_label = "NEW FACE · VERIFICAR" if is_new_entity_face else "ROSTO EM CACHE"
                tag_color = (250, 204, 21) if is_new_entity_face else (52, 211, 153)
                bottom_id_label = f"#{bi + 1:02d} | {sname}"
                bottom_id_color = (250, 204, 21) if is_new_entity_face else (52, 211, 153)

        # Cabeçalho discreto do tile
        draw.rectangle([x0 + 1, y0 + 1, x0 + tile_w - 2, y0 + img_top_h - 1], fill=(18, 21, 28))
        draw.text((x0 + 8, y0 + 5), tag_label[:30], fill=tag_color, font=font_sub)

        # Faixa discreta na base: `#NN | [Nome do Personagem]` ou `#NN | [categoria]`
        draw.rectangle([x0 + 1, y0 + tile_h - img_bot_h, x0 + tile_w - 2, y0 + tile_h - 2], fill=(13, 15, 20))
        draw.text((x0 + 8, y0 + tile_h - img_bot_h + 6), bottom_id_label[:30], fill=bottom_id_color, font=font_tag)

        # Destaque visual em borda amarela apenas para rostos NOVOS no cache (conferência em 5 segundos!)
        if is_new_entity_face:
            draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(250, 204, 21), width=4)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    grid.save(out_path, format="JPEG", quality=90, optimize=True)
    _log(log_cb, f"[Preview] Cartela 5x4 de conferência rápida salva: {out_path.name} ({canvas_w}x{canvas_h})")
    return out_path


def _stage_file(src: Path, dst_dir: Path, dst_name: str) -> str:
    dst = dst_dir / dst_name
    shutil.copy2(src, dst)
    return f"jobs/{dst_dir.name}/{dst_name}"


def compute_sports_duration_in_frames(
    audio_duration_sec: float,
    fps: int = 30,
    tail_pad_sec: float = 0.45,
) -> int:
    """Calcula `durationInFrames = ceil((audioDurationSec + 0.45) * fps)` sem jamais esticar vídeos curtos para 60s."""
    audio_s = max(5.0, float(audio_duration_sec or 0.0))
    return int(math.ceil((audio_s + float(tail_pad_sec)) * max(1, int(fps))))


def _render_remotion_sports65s(
    props: dict[str, Any],
    output_mp4: Path,
    job_id: str,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> Path:
    check_cancelled(cancel_token)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    fps = int(props.get("fps") or 30)
    audio_sec = float(props.get("audioDurationSec") or props.get("durationSec") or 0.0)
    dur_frames = int(props.get("durationInFrames") or compute_sports_duration_in_frames(audio_sec, fps=fps))
    props["fps"] = fps
    props["audioDurationSec"] = audio_sec
    props["durationInFrames"] = dur_frames
    props_file = REMOTION_DIR / f"props_{job_id}.json"
    props_file.write_text(json.dumps(props, ensure_ascii=False, indent=2), encoding="utf-8")

    npx_bin = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
    cmd = [
        npx_bin,
        "remotion",
        "render",
        "src/index.ts",
        "SportsViral65s",
        str(output_mp4),
        f"--props={props_file}",
        "--codec=h264",
        "--pixel-format=yuv420p",
        "--concurrency=4",
    ]
    _log(
        log_cb,
        f"[Remotion] Renderizando 'SportsViral65s' (áudio={audio_sec:.2f}s -> {dur_frames} frames / {dur_frames / fps:.2f}s @ {fps}fps) -> {output_mp4.name}...",
    )
    if progress_cb:
        progress_cb(0.70, "Renderizando SportsViral65s (Remotion 9:16)...")

    env = os.environ.copy()
    env.setdefault("CI", "1")
    proc = subprocess.Popen(
        cmd,
        cwd=str(REMOTION_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if cancel_token is not None:
        cancel_token.register_process(proc)

    tail: list[str] = []
    last_pct = 0.70
    rc = -1
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_token is not None and cancel_token.is_cancelled:
                kill_process_tree(proc)
                break
            line = raw_line.strip()
            if not line:
                continue
            tail.append(line)
            if len(tail) > 45:
                tail.pop(0)
            m_r = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", line, re.IGNORECASE)
            if m_r and progress_cb:
                cur_f, tot_f = int(m_r.group(1)), max(1, int(m_r.group(2)))
                p = 0.72 + 0.18 * (cur_f / tot_f)
                if p - last_pct >= 0.03 or cur_f == tot_f:
                    last_pct = p
                    progress_cb(p, f"Renderizando SportsViral65s ({cur_f}/{tot_f})...")

        if cancel_token is not None and cancel_token.is_cancelled:
            kill_process_tree(proc)
            try:
                output_mp4.unlink(missing_ok=True)
            except Exception:
                pass
            raise JobCancelledError("Geração interrompida pelo usuário.")
        rc = proc.wait()
    finally:
        if cancel_token is not None:
            cancel_token.unregister_process(proc)
        try:
            props_file.unlink(missing_ok=True)
            shutil.rmtree(REMOTION_PUBLIC_JOBS / job_id, ignore_errors=True)
        except Exception:
            pass

    if cancel_token is not None and cancel_token.is_cancelled:
        raise JobCancelledError("Geração interrompida pelo usuário.")
    if rc != 0 or not output_mp4.exists():
        raise RuntimeError("Erro ao renderizar SportsViral65s no Remotion:\n" + "\n".join(tail[-20:]))

    mb = output_mp4.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[Remotion] Vídeo pronto! {output_mp4.name} ({mb:.1f} MB)")
    if progress_cb:
        progress_cb(0.91, f"Renderização Remotion concluída ({mb:.1f} MB)...")
    return output_mp4


def _beat_mentions_subject(beat_text: str, subject_name: str) -> bool:
    """Retorna True SOMENTE se o texto falado do beat mencionar explicitamente o nome ou sobrenome do personagem."""
    bt = normalize_text(beat_text or "")
    sn = normalize_text(subject_name or "")
    if not bt or len(sn) < 3:
        return False
    if re.search(rf"(?<![a-z0-9]){re.escape(sn)}(?![a-z0-9])", bt):
        return True
    parts = [p for p in sn.split() if len(p) >= 4 and p not in ("club", "cruz", "azul", "jose", "juan", "luis", "carlos", "diego", "angel", "miguel", "jesus", "victor", "david")]
    surname = sn.split()[-1] if sn.split() else ""
    if len(surname) >= 4 and re.search(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", bt):
        return True
    return any(re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", bt) for p in parts)


def align_beat_subjects_to_text(beats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Sincronia exata de `subject_name`: garante que a foto de uma personalidade (`Joel Huiqui`, `José Paradela`, etc.)
    seja atribuída APENAS ao beat cujo texto falado realmente cita o nome ou sobrenome dela (nunca 1 beat antes!).
    Se um beat carrega `subject_name` sem citar a pessoa, limpa-o e (se necessário) transfere para o beat exato que a cita.
    """
    if not beats:
        return beats
    out = [dict(b) for b in beats]
    n = len(out)

    misplaced: list[tuple[int, str]] = []
    for i, b in enumerate(out):
        subj = str(b.get("subject_name") or "").strip()
        if not subj:
            continue
        if not _beat_mentions_subject(str(b.get("text") or ""), subj):
            misplaced.append((i, subj))
            out[i]["subject_name"] = ""
            if out[i].get("scene_hint") == "person":
                out[i]["scene_hint"] = "stadium"

    for orig_i, subj in misplaced:
        subj_k = normalize_text(subj)
        already_aligned = any(
            normalize_text(str(b.get("subject_name") or "")) == subj_k
            and _beat_mentions_subject(str(b.get("text") or ""), subj)
            for b in out
        )
        if already_aligned:
            continue
        cand_order = sorted(range(n), key=lambda j: (0 if j == orig_i + 1 else (1 if j == orig_i - 1 else 2), abs(j - orig_i)))
        for j in cand_order:
            if not str(out[j].get("subject_name") or "").strip() and _beat_mentions_subject(str(out[j].get("text") or ""), subj):
                out[j]["subject_name"] = subj
                out[j]["scene_hint"] = "person"
                break
    return out


# ==================== 6. MATCHING SEMÂNTICO & PIPELINE COMPLETO END-TO-END ====================
def _infer_beat_desired_scene_category(
    beat: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
    is_final_beat: bool = False,
) -> str:
    """Infere a categoria ideal de B-Roll (`fans`, `training`, `stadium`, `press_or_arrival`) para o beat."""
    if is_final_beat:
        return "fans"
    txt = normalize_text(str(beat.get("text") or ""))
    hint = str(beat.get("scene_hint") or "").strip().lower()

    # Palavras-sinal fortes no texto falado têm prioridade imediata
    fan_tokens = [
        "aficion", "americanismo", "monumental", "kaoz", "tribuna", "grada", "porra",
        "hinchada", "abucheo", "aplauso", "redes", "comentarios", "chivahermanos",
        "sangre azul", "irreverente", "fans", "crowd", "laker nation", "cowboys nation",
        "supporters", "stands", "boos",
    ]
    if club_profile:
        for fn in ((club_profile.get("fanbase") or {}).get("names") or []):
            nf = normalize_text(str(fn))
            if len(nf) >= 4:
                fan_tokens.append(nf)

    training_tokens = (
        "entrenamiento", "coapa", "nido", "vestidor", "practica", "calentamiento",
        "cancha", "tactico", "plantel", "verde valle", "la noria", "practice",
        "training", "locker room", "shootaround", "warmups", "frisco", "el segundo",
    )
    press_tokens = (
        "conferencia", "prensa", "declaro", "dijo", "directiva", "presidente",
        "salida", "despido", "renuncia", "oficina", "contrato", "negociacion",
        "millones", "llegada", "press", "front office", "trade", "fired", "owner",
        "general manager", "interview",
    )
    stadium_tokens = (
        "estadio", "azteca", "akron", "ciudad de los deportes", "clasico", "partido",
        "liguilla", "final", "titulo", "campeon", "tricampeon", "rival", "chivas",
        "cruz azul", "pumas", "arena", "stadium", "playoffs", "championship", "banner",
    )

    if any(tok in txt for tok in fan_tokens):
        return "fans"
    if any(tok in txt for tok in training_tokens):
        return "training"
    if any(tok in txt for tok in press_tokens):
        return "press_or_arrival"
    if any(tok in txt for tok in stadium_tokens):
        return "stadium"
    if hint in ("fans", "training", "stadium", "press_or_arrival"):
        return hint
    return "stadium"


_PRESS_ROLE_CONFLICT_NAMES = (
    "jardine",
    "redick",
    "milito",
    "anselmi",
    "vicente sanchez",
    "schottenheimer",
    "mccarthy",
    "gago",
    "almeyda",
    "mohamed",
    "paunovic",
    "lillini",
    "solari",
    "ortiz",
)

_FRONT_OFFICE_BEAT_TOKENS = (
    "banos",
    "santiago banos",
    "azcarraga",
    "emilio azcarraga",
    "presidente deportivo",
    "directiva",
    "directivo",
    "altos mandos",
    "dueno",
    "propietario",
    "gerente general",
    "pelinka",
    "jeanie buss",
    "jerry jones",
    "front office",
    "general manager",
    "owner",
)


def _extract_named_people_in_beat(beat: dict[str, Any], club_profile: dict[str, Any] | None = None) -> list[str]:
    """Extrai possíveis nomes próprios de pessoas (2+ palavras capitalizadas) citados no beat, excluindo o clube/estádio/torneio."""
    raw_txt = str(beat.get("text") or "")
    subj = str(beat.get("subject_name") or "").strip()
    found: list[str] = []
    if len(subj) >= 4:
        found.append(subj)

    non_person_tokens = {
        "cruz azul", "club america", "chivas", "la maquina", "la noria", "coapa", "verde valle",
        "liga mx", "copa libertadores", "concacaf", "champions cup", "estadio azteca",
        "estadio akron", "ciudad de", "atletico tucuman", "nacional de", "boca juniors",
        "river plate", "los angeles", "la lakers", "dallas cowboys", "san luis", "nuevo leon",
        "sangre azul", "el nido", "el tri", "seleccion mexicana", "futbol mexicano",
        "futbol argentino", "futbol uruguayo", "en mexico", "en argentina", "en uruguay",
        "siete meses", "su llegada", "en la", "con la", "por la", "para la", "tras su",
        "su paso", "su ultima", "las lesiones", "el delantero", "el atacante", "el fichaje",
        "el club", "el tecnico", "el entrenador", "la aficion", "la directiva",
    }
    if club_profile:
        for t in [club_profile.get("club_name"), club_profile.get("stadium"), club_profile.get("training_ground")] + list(club_profile.get("nicknames") or []):
            nt = normalize_text(str(t or ""))
            if nt:
                non_person_tokens.add(nt)

    for m in re.finditer(r"\b([A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,}\s+[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,})\b", raw_txt):
        cand = m.group(1).strip()
        nc = normalize_text(cand)
        if nc in non_person_tokens or any(nc.startswith(np) or np.startswith(nc) for np in non_person_tokens if len(np) >= 5):
            continue
        if cand not in found:
            found.append(cand)
    return found


def _is_wrong_person_press_clip(
    beat: dict[str, Any] | None,
    clip: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
    is_ex_player_story: bool = False,
) -> bool:
    """
    Bloqueia troca de identidade em closes de rosto no B-Roll:
    1) Bloqueia clipe de coletiva/entrevista (`press_or_arrival` ou título com press/conferencia/interview)
       de OUTRA pessoa quando o beat cita diretoria, ex-jogador ou técnico externo (ex.: Carneiro, Pedro Troglio, Diego Aguirre).
    2) Em pautas de ex-jogador ou beats que citam pessoa externa/específica, bloqueia também closes com rosto (`hasFace=True`)
       em `press_or_arrival` ou `training` dedicados a OUTRO jogador atual do elenco (ex.: 'A training session with... | Christian Ebere').
    """
    if not beat:
        return False
    c_cat = str(clip.get("sceneCategory") or "")
    src_title_norm = normalize_text(str(clip.get("sourceTitle") or ""))
    vision_norm = normalize_text(str(clip.get("visionReason") or ""))
    has_face = bool(clip.get("hasFace"))
    is_press_clip = (c_cat == "press_or_arrival") or any(
        k in src_title_norm for k in ("press conference", "conferencia", "entrevista", "interview", "rueda de prensa")
    )

    beat_txt_norm = normalize_text(f"{beat.get('text') or ''} {beat.get('subject_name') or ''}")
    beat_subj_norm = normalize_text(str(beat.get("subject_name") or ""))
    named_people_in_beat = _extract_named_people_in_beat(beat, club_profile=club_profile)

    # 1) Pauta de ex-jogador ou beat citando técnico/jogador externo (ex.: Carneiro, Pedro Troglio, Diego Aguirre, Ferretti, Bava):
    #    NUNCA mostra `press_or_arrival` com rosto em close de jogador/técnico atual diferente, nem clipe "training session with [Outro Jogador]"!
    if is_ex_player_story or named_people_in_beat:
        mentioned_last_names = [
            normalize_text(p).split()[-1]
            for p in named_people_in_beat
            if len(normalize_text(p).split()[-1]) >= 4
        ]
        # Verifica se o clipe é de coletiva/entrevista com rosto que NÃO pertence à pessoa citada
        if is_press_clip:
            if not mentioned_last_names or not any(ln in src_title_norm for ln in mentioned_last_names):
                if has_face or is_ex_player_story or bool(named_people_in_beat):
                    return True
        # Verifica se o clipe de treino é perfil individual de OUTRO jogador atual (ex.: "A training session with... | Christian Ebere")
        if has_face and any(
            k in src_title_norm for k in ("training session with", "entrenamiento con", "entrevista con", "mic'd up")
        ):
            if not mentioned_last_names or not any(ln in src_title_norm for ln in mentioned_last_names):
                return True
        # Close-up explícito de um único jogador em treino durante pauta de ex-jogador
        if is_ex_player_story and c_cat == "training" and has_face and any(
            k in vision_norm for k in ("close-up", "closeup", "portrait", "single player", "interview")
        ):
            return True

    if not is_press_clip:
        return False

    # 2) Se o título do clipe de coletiva cita explicitamente um técnico/pessoa que NÃO está no beat,
    #    e o beat fala da diretoria / presidente / outro personagem -> CONFLITO!
    clip_named_people = [nm for nm in _PRESS_ROLE_CONFLICT_NAMES if nm in src_title_norm]
    is_front_office_beat = any(ft in beat_txt_norm for ft in _FRONT_OFFICE_BEAT_TOKENS)

    if is_front_office_beat:
        if clip_named_people and not any(nm in beat_txt_norm for nm in clip_named_people):
            return True
        if not any(ft in src_title_norm for ft in _FRONT_OFFICE_BEAT_TOKENS):
            return True

    if beat_subj_norm:
        subj_tokens = [t for t in beat_subj_norm.split() if len(t) >= 4]
        if clip_named_people and not any(nm in beat_subj_norm for nm in clip_named_people):
            return True
        if subj_tokens and not any(t in src_title_norm for t in subj_tokens):
            return True

    return False


_OPENING_HIGH_IMPACT_TOKENS = (
    "trofeo", "trophy", "copa", "cup", "campeon", "champion", "levantando", "lifting",
    "aficion", "estadio lleno", "packed", "crowd", "fans", "tribuna", "grada", "tifo",
    "celebracion", "celebration", "cheering", "cantando", "gol", "goal", "hinchada",
    "jugador", "player", "action", "dunk", "touchdown", "entrando", "tunnel", "salida",
)

_OPENING_STATIC_GENERIC_TOKENS = (
    "bandera", "flag", "flags", "escudo", "logo", "crest", "banner", "estatico", "static",
    "vacio", "empty", "pasillo", "hallway", "corridor", "pared", "wall", "fondo", "background",
    "shield", "sign", "poster", "blurry", "desenfoc", "ceiling", "roof", "bench", "asientos",
    "walking", "caminando", "espalda", "espaldas", "press conference", "conferencia", "interview",
)


def _score_opening_impact_clip(clip: dict[str, Any]) -> tuple[int, int, int, float]:
    """
    Pontua um clipe candidato para o frame 0 (quanto MENOR a tupla, MAIOR o impacto visual na abertura):
    - Prioriza troféu, torcida cheia/vibrando ou jogador/ação em destaque com bom `motionScore`;
    - Penaliza fortemente bandeiras estáticas, escudos/paredes, cenários vazios ou baixa movimentação.
    """
    blob = normalize_text(f"{clip.get('visionReason') or ''} {clip.get('sourceTitle') or ''}")
    cat = str(clip.get("sceneCategory") or "stadium").lower()
    motion = float(clip.get("motionScore") or 0.0)

    is_static_or_generic = 1 if any(tok in blob for tok in _OPENING_STATIC_GENERIC_TOKENS) else 0
    is_low_motion = 1 if (motion > 0 and motion < 14.0) else 0
    # Se só fala de bandeira sem torcida cheia/celebração/troféu/jogador -> penaliza como estático
    has_high_impact = any(tok in blob for tok in _OPENING_HIGH_IMPACT_TOKENS)
    if ("flag" in blob or "bandera" in blob) and not any(
        k in blob for k in ("crowd", "packed", "cheering", "trophy", "trofeo", "celebrat", "celebrac", "player", "jugador")
    ):
        is_static_or_generic = 1

    # Tier de impacto: 0 = troféu/torcida cheia/celebração/ação forte; 1 = fans/stadium/training dinâmico; 2 = press/genérico
    if has_high_impact and not is_static_or_generic:
        impact_tier = 0
    elif cat in ("fans", "stadium", "training") and not is_static_or_generic:
        impact_tier = 1
    else:
        impact_tier = 2

    # Preferência leve por `fans` (torcida cheia) e `stadium`/`training` dinâmicos no segundo 0
    cat_pref = {"fans": 0, "stadium": 1, "training": 2, "press_or_arrival": 3}.get(cat, 3)
    return (is_static_or_generic, is_low_motion, impact_tier * 4 + cat_pref, -motion)


def _pick_high_impact_opening_clip(
    clips: list[dict[str, Any]],
    clip_use_counts: dict[int, int],
    source_use_counts: dict[str, int],
    source_beat_history: dict[str, list[int]],
    used_video_paths: set[str],
    beat: dict[str, Any] | None = None,
    media_history: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """
    Seleciona o clipe de maior impacto visual para o Beat #01 quando `openingSplitEnabled` está desativado:
    - PROÍBE estritamente repetir o mesmo clipe (ou mesmo sourceId) do Beat #01 do vídeo anterior;
    - Prioriza clipes FORA de cooldown (7 dias / últimos 8 vídeos);
    - Em fallback LRU, ordena do menos usado recentemente (`last_used_at` mais antigo) com offset de corte diferente!
    """
    if not clips:
        return None
    beat_txt_open = str((beat or {}).get("text") or "")
    serious_open = is_serious_or_mourning_beat(beat_txt_open)
    best_idx = -1
    best_key: tuple[Any, ...] | None = None
    best_cd: dict[str, Any] | None = None

    for idx, c in enumerate(clips):
        c_path_key = str(Path(c.get("path") or "").resolve()).lower() if c.get("path") else f"idx_{idx}"
        already_used = 1 if (clip_use_counts.get(idx, 0) > 0 or c_path_key in used_video_paths) else 0
        role_conflict = 1 if _is_wrong_person_press_clip(beat, c) else 0
        tone_conflict = 1 if (serious_open and is_festive_celebration_clip(c)) else 0
        cd = compute_clip_cooldown_info(c, media_history)
        was_last_b01 = 1 if cd["was_last_beat01"] else 0
        was_last_b01_src = 1 if cd["was_last_beat01_source"] else 0
        in_cd = 1 if cd["in_cooldown"] else 0
        lru_ts = cd["last_used_at"] or ""
        lru_uses = int(cd["use_count"])
        s_static, s_low_m, s_tier, neg_motion = _score_opening_impact_clip(c)
        # Se fora de cooldown, valoriza alto impacto visual; se em fallback LRU, prioriza nunca repetir Beat #01 + menos recente!
        key = (
            tone_conflict,
            role_conflict,
            already_used,
            was_last_b01,
            in_cd,
            was_last_b01_src,
            s_static,
            s_low_m,
            lru_ts if in_cd else "",
            lru_uses if in_cd else 0,
            s_tier,
            neg_motion,
            idx,
        )
        if best_key is None or key < best_key:
            best_key = key
            best_idx = idx
            best_cd = cd
    if best_idx < 0:
        return None
    chosen = dict(clips[best_idx])
    if best_cd is not None:
        chosen["mediaId"] = best_cd["media_id"]
        if best_cd["use_count"] > 0 and best_cd["next_start_offset_sec"] > 0.0:
            chosen["videoStartOffsetSec"] = validate_video_offset_sec(
                chosen.get("path"),
                best_cd["next_start_offset_sec"],
            )
    clip_use_counts[best_idx] = clip_use_counts.get(best_idx, 0) + 1
    if chosen.get("path"):
        used_video_paths.add(str(Path(chosen["path"]).resolve()).lower())
    sid = str(chosen.get("sourceId") or f"clip_{best_idx}")
    source_use_counts[sid] = source_use_counts.get(sid, 0) + 1
    source_beat_history.setdefault(sid, []).append(0)
    return best_idx, chosen


def _pick_broll_clip_for_category(
    desired_cat: str,
    clips: list[dict[str, Any]],
    clip_use_counts: dict[int, int],
    source_use_counts: dict[str, int],
    prev_source_id: str,
    strict_category_first: bool = False,
    beat: dict[str, Any] | None = None,
    source_beat_history: dict[str, list[int]] | None = None,
    current_beat_idx: int | None = None,
    max_source_uses: int = 2,
    min_source_beat_gap: int = 4,
    used_video_paths: set[str] | None = None,
    blocked_categories: set[str] | None = None,
    club_profile: dict[str, Any] | None = None,
    is_ex_player_story: bool = False,
    media_history: dict[str, Any] | None = None,
    strict_single_use: bool = True,
) -> tuple[int, dict[str, Any]] | None:
    """
    Faz matching semântico inteligente de categoria (`fans`/`training`/`stadium`/`press_or_arrival`)
    respeitando diversidade estrita DENTRO e ENTRE vídeos:
      - ZERO repetição do mesmo arquivo `.mp4` no mesmo vídeo;
      - Cooldown global de 7 dias / últimos 8 vídeos do clube (prioridade máxima para clipes inéditos);
      - Fallback em ordem estrita LRU (`last_used_at` mais antigo, menor `use_count`) com offset de corte diferente;
      - Matching prioritário de clipes contextuais da pauta (adversário/estádio externo) quando o beat citar aquela entidade;
      - Máximo 3 beats consecutivos da mesma categoria (`blocked_categories`);
      - Máximo `max_source_uses` (2) clipes do mesmo `sourceId` com distância >= 4 beats.
    """
    if not clips:
        return None

    eff_desired = desired_cat
    beat_text_raw = str((beat or {}).get("text") or "")
    serious_beat = is_serious_or_mourning_beat(beat_text_raw)
    if serious_beat and eff_desired == "fans":
        # Em beats de luto/lesão/derrota/tom sério, nunca pedir categoria festiva `fans` -> preferir estádio neutro ou coletiva!
        eff_desired = "stadium"
    if beat and eff_desired == "press_or_arrival":
        b_norm = normalize_text(f"{beat.get('text') or ''} {beat.get('subject_name') or ''}")
        if is_ex_player_story or any(ft in b_norm for ft in _FRONT_OFFICE_BEAT_TOKENS) or _extract_named_people_in_beat(beat, club_profile):
            eff_desired = "stadium"

    fallback_order_map = {
        "fans": ("fans", "stadium", "training", "press_or_arrival"),
        "training": ("training", "stadium", "fans", "press_or_arrival"),
        "stadium": ("stadium", "press_or_arrival", "training", "fans") if serious_beat else ("stadium", "fans", "training", "press_or_arrival"),
        "press_or_arrival": ("press_or_arrival", "stadium", "training", "fans") if serious_beat else ("press_or_arrival", "training", "stadium", "fans"),
    }
    cat_priority = fallback_order_map.get(eff_desired, ("stadium", "fans", "training", "press_or_arrival"))

    hist = source_beat_history if source_beat_history is not None else {}
    used_paths = used_video_paths if used_video_paths is not None else set()
    blocked_cats = blocked_categories or set()
    beat_blob = normalize_text(f"{beat_text_raw} {(beat or {}).get('image_query') or ''}")

    best_idx = -1
    best_key: tuple[Any, ...] | None = None
    best_cd: dict[str, Any] | None = None

    for idx, c in enumerate(clips):
        c_cat = str(c.get("sceneCategory") or "stadium")
        cat_rank = cat_priority.index(c_cat) if c_cat in cat_priority else 3
        cat_streak_violation = 1 if (blocked_cats and c_cat in blocked_cats) else 0
        uses = clip_use_counts.get(idx, 0)
        c_path_key = str(Path(c.get("path") or "").resolve()).lower() if c.get("path") else f"idx_{idx}"
        already_used_clip = 1 if (uses > 0 or c_path_key in used_paths) else 0
        if strict_single_use and already_used_clip:
            continue
        src_id = str(c.get("sourceId") or f"clip_{idx}")
        same_as_prev = 1 if (prev_source_id and src_id == prev_source_id) else 0
        src_uses = source_use_counts.get(src_id, 0)
        over_max_source = 1 if src_uses >= max_source_uses else 0

        prev_beats = hist.get(src_id) or []
        too_close = 0
        if current_beat_idx is not None and prev_beats:
            if any(abs(current_beat_idx - pb) < min_source_beat_gap for pb in prev_beats):
                too_close = 1

        role_conflict = 1 if _is_wrong_person_press_clip(beat, c, club_profile=club_profile, is_ex_player_story=is_ex_player_story) else 0
        # Coerência emocional (cena vs. texto): proíbe estritamente cenas festivas/comemoração/torcida pulando em beats sérios/luto/derrota!
        tone_conflict = 1 if (serious_beat and is_festive_celebration_clip(c)) else 0

        cd = compute_clip_cooldown_info(c, media_history)
        in_cd = 1 if cd["in_cooldown"] else 0
        lru_ts = cd["last_used_at"] or ""
        lru_uses = int(cd["use_count"])

        # Se clipe for contextual de adversário/local (ex.: Estadio Tamaulipas / Jaiba Brava / Lionel Messi / Inter Miami),
        # dá prioridade máxima nos beats que citam esse local/adversário e evita usá-lo fora de contexto!
        ctx_toks = [normalize_text(str(t)) for t in (c.get("contextTokens") or []) if t]
        if ctx_toks:
            ctx_hit = any(ct in beat_blob for ct in ctx_toks)
            ctx_rank = 0 if ctx_hit else 2
        else:
            ctx_rank = 1

        if strict_category_first:
            key = (
                tone_conflict,
                role_conflict,
                already_used_clip,
                ctx_rank,
                in_cd,
                cat_streak_violation,
                too_close,
                over_max_source,
                cat_rank,
                lru_ts,
                lru_uses,
                same_as_prev,
                src_uses,
                idx,
            )
        else:
            key = (
                tone_conflict,
                role_conflict,
                already_used_clip,
                ctx_rank,
                in_cd,
                cat_streak_violation,
                too_close,
                over_max_source,
                same_as_prev,
                cat_rank,
                lru_ts,
                lru_uses,
                src_uses,
                idx,
            )
        if best_key is None or key < best_key:
            best_key = key
            best_idx = idx
            best_cd = cd

    if best_idx < 0:
        return None
    chosen = dict(clips[best_idx])
    if best_cd is not None:
        chosen["mediaId"] = best_cd["media_id"]
        if best_cd["use_count"] > 0 and best_cd["next_start_offset_sec"] > 0.0:
            chosen["videoStartOffsetSec"] = validate_video_offset_sec(
                chosen.get("path"),
                best_cd["next_start_offset_sec"],
            )
    clip_use_counts[best_idx] = clip_use_counts.get(best_idx, 0) + 1
    if chosen.get("path") and used_video_paths is not None:
        used_video_paths.add(str(Path(chosen["path"]).resolve()).lower())
    sid = str(chosen.get("sourceId") or f"clip_{best_idx}")
    source_use_counts[sid] = source_use_counts.get(sid, 0) + 1
    if current_beat_idx is not None and source_beat_history is not None:
        source_beat_history.setdefault(sid, []).append(current_beat_idx)
    return best_idx, chosen


def _cleanup_aborted_sports_job(
    work_dir: Path | None,
    job_id: str | None = None,
    log_cb: LogCallback | None = None,
) -> None:
    """Limpa assets temporários e remove/marca a pasta incompleta quando o usuário interrompe a geração."""
    if job_id:
        try:
            shutil.rmtree(REMOTION_PUBLIC_JOBS / job_id, ignore_errors=True)
            (REMOTION_DIR / f"props_{job_id}.json").unlink(missing_ok=True)
        except Exception:
            pass
    if work_dir and work_dir.exists():
        # Só apaga a pasta se não houver um `.mp4` final concluído lá dentro
        has_final_mp4 = any(p.is_file() and p.stat().st_size > 50_000 for p in work_dir.glob("*.mp4"))
        if not has_final_mp4:
            try:
                shutil.rmtree(work_dir, ignore_errors=False)
                _log(log_cb, f"[Cancel] Pasta incompleta removida: {work_dir.name}")
                return
            except Exception:
                # Se algum handle do Windows segurou um arquivo temporário, marca `_ABORTED`
                try:
                    (work_dir / "_ABORTED").write_text("cancelled_by_user\n", encoding="utf-8")
                    _log(log_cb, f"[Cancel] Pasta incompleta marcada como _ABORTED: {work_dir.name}")
                except Exception:
                    pass


def generate_sports_viral_65s(
    preset_name: str = "Liga MX — Club América (ES-MX)",
    selected_article: dict[str, Any] | None = None,
    manual_news_text: str = "",
    custom_topic: str = "",
    custom_lang: str = "es-MX",
    voice_choice: str = "sports_puck",
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_token: CancellationToken | None = None,
) -> dict[str, Any]:
    """
    Executa o pipeline completo V1.0 do Sports Viral Engine (62–68s • 9:16):
    1. Carrega perfil cultural completo do clube (`config/club_profiles.json`).
    2. Coleta notícia real de fonte confiável (whitelist + corpo >= 350 chars).
    3. Gera roteiro de 178–195 palavras (62–68s) com cultura de torcida, arquibancada e rivalidades.
    4. Resolve até 4–5 personalidades via Cache Verificado -> Wikimedia/Wikipedia + Imprensa -> Gemini 2.5 Flash Vision
       com deduplicação absoluta (`sourceUrl` normalizada + `SHA-256`) e ZERO substitutos aleatórios.
    5. Coleta B-Roll <= 24 meses (anti-TV/seleção), audita keyframes no Gemini 2.5 Flash Vision e faz matching por categoria.
    6. Trava o `versus_card` (somente duelo de pessoas se AMBAS verificadas pelo Vision, senão PROTAGONISTA vs AFICIÓN/ESTADIO ou desativado).
    7. Voz única Gemini Flash TTS + alinhamento faster-whisper + render Remotion `SportsViral65s` (intocados!).
    """
    check_cancelled(cancel_token)
    cfg = dict(config or {})
    preset_cfg = resolve_preset_config(preset_name, custom_topic=custom_topic, custom_lang=custom_lang)
    club_profile = resolve_club_profile(preset_cfg, custom_topic=custom_topic)
    work_dir: Path | None = None
    active_job_id: str | None = None

    try:
        return _generate_sports_viral_65s_impl(
            preset_name=preset_name,
            preset_cfg=preset_cfg,
            club_profile=club_profile,
            selected_article=selected_article,
            manual_news_text=manual_news_text,
            custom_topic=custom_topic,
            custom_lang=custom_lang,
            voice_choice=voice_choice,
            cfg=cfg,
            log_cb=log_cb,
            progress_cb=progress_cb,
            cancel_token=cancel_token,
            state_out=(state := {}),
        )
    except JobCancelledError:
        _cleanup_aborted_sports_job(state.get("work_dir"), state.get("job_id"), log_cb=log_cb)
        raise


def _generate_sports_viral_65s_impl(
    *,
    preset_name: str,
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any],
    selected_article: dict[str, Any] | None,
    manual_news_text: str,
    custom_topic: str,
    custom_lang: str,
    voice_choice: str,
    cfg: dict[str, Any],
    log_cb: LogCallback | None,
    progress_cb: ProgressCallback | None,
    cancel_token: CancellationToken | None,
    state_out: dict[str, Any],
) -> dict[str, Any]:
    check_cancelled(cancel_token)

    if progress_cb:
        progress_cb(0.04, "Preparando pauta esportiva em fontes confiáveis...")

    manual_clean = (manual_news_text or "").strip()
    if manual_clean:
        first_line = manual_clean.splitlines()[0][:140]
        article: dict[str, Any] = {
            "title": first_line,
            "summary": manual_clean[:600],
            "full_text": manual_clean[:2400],
            "source": "Pauta Manual",
            "trusted_domain": "manual",
            "url": "",
            "og_image": "",
            "article_images": [],
        }
        _log(log_cb, f"[Pauta] Usando notícia/rumor manual: {first_line[:90]}...")
    elif selected_article and selected_article.get("title"):
        _log(
            log_cb,
            f"[Pauta] Notícia selecionada: [{selected_article.get('source', 'Whitelist')}] {selected_article['title']}",
        )
        if len(str(selected_article.get("full_text") or "")) >= MIN_FULL_TEXT_CHARS:
            article = dict(selected_article)
        else:
            article = enrich_news_article(
                selected_article,
                preset_cfg=preset_cfg,
                club_profile=club_profile,
                log_cb=log_cb,
            )
    else:
        hot_list = fetch_hot_sports_news(
            preset_name=preset_name,
            custom_topic=custom_topic,
            custom_lang=custom_lang,
            limit=10,
            config=cfg,
            log_cb=log_cb,
        )
        if not hot_list:
            raise RuntimeError(
                "Nenhuma notícia recente com corpo legível (>=350 chars) encontrada nas fontes confiáveis da whitelist. Cole uma pauta manual ou tente novamente."
            )
        article = dict(hot_list[0])
        _log(
            log_cb,
            f"[Pauta] Auto-selecionada #1 confiável: [{article.get('source')} • {article.get('trusted_domain', '')} • "
            f"{len(str(article.get('full_text') or ''))} chars • {article.get('age_hours', '?')}h] {article['title']}",
        )

    # Re-resolve perfil cultural refinado com o texto real da matéria (ex: Chivas vs Cruz Azul ou Lakers vs Cowboys)
    club_profile = resolve_club_profile(preset_cfg, article=article, custom_topic=custom_topic)
    fan_names_str = ", ".join(((club_profile.get("fanbase") or {}).get("names") or [])[:3])
    _log(
        log_cb,
        f"[Club Profile] Carregado '{club_profile.get('club_name')}' ({club_profile.get('league')} • {club_profile.get('language')}) | "
        f"Torcida: {fan_names_str} | Rivais: {len(club_profile.get('rivals') or [])}",
    )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    work_dir = SPORTS_OUTPUT_ROOT / f"{stamp}_{preset_cfg['id']}_{slugify(article['title'])[:28]}"
    photos_dir = work_dir / "photos"
    audio_dir = work_dir / "audio"
    broll_dir = work_dir / "broll"
    work_dir.mkdir(parents=True, exist_ok=True)
    state_out["work_dir"] = work_dir

    # 2) Roteiro viral 178–195 palavras (62–68s) com perfil cultural do clube injetado
    check_cancelled(cancel_token)
    if progress_cb:
        progress_cb(0.10, "Escrevendo roteiro viral 178–195 palavras (cultura de torcida)...")
    script_pkg = generate_sports_viral_script(
        article=article,
        preset_cfg=preset_cfg,
        config=cfg,
        club_profile=club_profile,
        log_cb=log_cb,
    )

    beats = script_pkg["beats"]
    versus_card = script_pkg["versus_card"]
    n_total = len(beats)
    is_en = str(preset_cfg.get("lang") or "es-MX").lower().startswith("en")

    # 3) Coleta e Auditoria Visual de Cenas B-Roll com Cooldown Global (7d / 8 vídeos) + B-Roll Contextual da pauta!
    check_cancelled(cancel_token)
    club_slug_media = slugify(str(club_profile.get("id") or preset_cfg.get("id") or "default"), max_length=40) or "default"
    media_history = load_club_media_history(club_slug_media)
    if progress_cb:
        progress_cb(0.18, "Coletando vídeos B-Roll inéditos <=24m + filtro Vision de cenas...")
    video_clips = fetch_sports_video_broll(
        preset_cfg=preset_cfg,
        article=article,
        target_clips=max(16, n_total + 3),
        broll_dir=broll_dir,
        script_broll_queries=script_pkg.get("broll_queries"),
        club_profile=club_profile,
        beats=beats,
        media_history=media_history,
        config=cfg,
        log_cb=log_cb,
        progress_cb=progress_cb,
        cancel_token=cancel_token,
    )

    # 4) Resolução e Cache Verificado de Personalidades (`assets/cache/entities/<preset_slug>/`)
    check_cancelled(cancel_token)
    # Inclui `article.og_image` / `article.article_images` como fallback controlado (auditado pelo Vision!)
    article_img_urls: list[str] = []
    if article.get("og_image"):
        article_img_urls.append(str(article["og_image"]))
    for u in article.get("article_images") or []:
        if u and str(u) not in article_img_urls:
            article_img_urls.append(str(u))

    requested_entities: list[str] = []
    seen_ent_keys: set[str] = set()
    for raw_subj in (
        [versus_card.get("left_subject_name", ""), versus_card.get("right_subject_name", "")]
        + [b.get("subject_name", "") for b in beats]
    ):
        clean_s = re.sub(r"\s+", " ", str(raw_subj or "")).strip()
        k = normalize_text(clean_s)
        if len(clean_s) >= 3 and k not in seen_ent_keys and len(requested_entities) < 5:
            seen_ent_keys.add(k)
            requested_entities.append(clean_s)

    dedup_registry = VideoImageDedupRegistry()
    preset_cache_slug = str(club_profile.get("id") or preset_cfg.get("id") or "default")
    if progress_cb:
        progress_cb(0.35, f"Verificando {len(requested_entities)} personalidade(s) no Cache + Gemini Vision...")

    article_context_str = f"{article.get('title') or ''}. {str(article.get('full_text') or article.get('summary') or '')[:600]}"
    entity_photo_map: dict[str, dict[str, Any] | None] = {}
    if requested_entities:
        entity_photo_map = resolve_verified_entities_batch(
            requested_names=requested_entities,
            preset_slug=preset_cache_slug,
            club_profile=club_profile,
            photos_dir=photos_dir,
            dedup_registry=dedup_registry,
            analyze_opencv_fn=_analyze_image_opencv,
            dhash_fn=_compute_dhash,
            is_blocked_url_fn=_is_blocked_image_url,
            domain_priority_fn=_domain_priority,
            config=cfg,
            article_image_urls=article_img_urls,
            article_context=article_context_str,
            log_cb=log_cb,
        )

    # Aproveitamento proativo de `article_images` / `og_image`: sempre valida fotos editoriais oficiais
    # da própria matéria confiável via Vision (sem marca d'água/recorte quebrado) para usar em beats contextuais,
    # beats de tom sério/luto e redução de dependência do cache genérico!
    article_fallback_photos: list[dict[str, Any]] = []
    if article_img_urls:
        article_fallback_photos = resolve_verified_article_fallback_photos(
            article_image_urls=article_img_urls,
            club_profile=club_profile,
            article_title=str(article.get("title") or ""),
            photos_dir=photos_dir,
            dedup_registry=dedup_registry,
            analyze_opencv_fn=_analyze_image_opencv,
            dhash_fn=_compute_dhash,
            config=cfg,
            log_cb=log_cb,
        )

    # Mapeamento case/accent-insensitive de personagens verificados
    verified_by_key: dict[str, dict[str, Any]] = {}
    for ename, emeta in entity_photo_map.items():
        if emeta is not None:
            verified_by_key[normalize_text(ename)] = emeta

    # Coerência da Abertura (Beat #0): SOMENTE usa foto de personagem no Beat #0 se esse personagem
    # for o sujeito citado na 1ª frase (Beat #0) — NUNCA puxa um personagem citado só nos beats seguintes!
    opening_text_norm = normalize_text(
        f"{beats[0].get('text') or ''} {beats[0].get('subject_name') or ''}"
    )

    def _is_mentioned_in_opening(person_name: str) -> bool:
        pn = normalize_text(person_name)
        if not pn:
            return False
        if pn in opening_text_norm:
            return True
        parts = [p for p in pn.split() if len(p) >= 4]
        return bool(parts and parts[-1] in opening_text_norm)

    protagonist_name = ""
    protagonist_meta: dict[str, Any] | None = None
    open_candidates = [beats[0].get("subject_name", ""), versus_card.get("left_subject_name", ""), *requested_entities]
    for cand_name in open_candidates:
        ck = normalize_text(str(cand_name or ""))
        if ck and ck in verified_by_key and _is_mentioned_in_opening(str(cand_name)):
            protagonist_name = str(cand_name).strip()
            protagonist_meta = verified_by_key[ck]
            break

    # Regra rígida 3A + 3B:
    # - Se `subject_name` NÃO foi aprovado pelo Vision, remove `subject_name` e usa B-Roll neutro validado!
    # - Deduplicação absoluta: NENHUMA foto se repete em dois beats do mesmo vídeo!
    #   (Única exceção permitida: foto do protagonista na abertura + no `versus_card` se forem o mesmo personagem.)
    used_entity_keys_in_beats: set[str] = set()
    if protagonist_meta is not None:
        used_entity_keys_in_beats.add(normalize_text(protagonist_name))

    beat_media_metas: list[dict[str, Any] | None] = [None] * n_total
    clip_use_counts: dict[int, int] = {}
    source_use_counts: dict[str, int] = {}
    source_beat_history: dict[str, list[int]] = {}
    used_video_paths: set[str] = set()
    prev_video_source_id = ""

    # Abertura limpa (Regra #3):
    # - Se há foto verificada de personagem para o Beat #0 -> ativa `openingSplit` (protagonista na esquerda + B-roll na direita).
    # - Se NÃO há foto/entidade verificada para o Beat #0 -> DESATIVA split-screen e `pointer_overlay` ('¡MIRA ESTO!')
    #   usando UM ÚNICO clipe B-Roll de impacto (estádio/troféu/torcida) em tela cheia!
    opening_split_enabled = protagonist_meta is not None and protagonist_meta.get("mediaType") == "image"
    open_left_meta: dict[str, Any] | None = dict(protagonist_meta) if opening_split_enabled else None
    open_right_meta: dict[str, Any] | None = None

    if opening_split_enabled:
        open_right_pick = _pick_broll_clip_for_category(
            desired_cat="fans",
            clips=video_clips,
            clip_use_counts=clip_use_counts,
            source_use_counts=source_use_counts,
            prev_source_id="",
            strict_category_first=True,
            source_beat_history=source_beat_history,
            current_beat_idx=0,
            used_video_paths=used_video_paths,
            media_history=media_history,
        )
        if open_right_pick is not None:
            open_right_meta = dict(open_right_pick[1])
            beat_media_metas[0] = dict(open_right_meta)
            prev_video_source_id = str(open_right_meta.get("sourceId") or "")
            _log(
                log_cb,
                f"[Beat #01] OPEN SPLIT ATIVO: '{protagonist_name}' (Vision OK) + B-Roll [{open_right_meta.get('sceneCategory', '?')}]",
            )
    else:
        # Sem split-screen na abertura -> desativa seta '¡MIRA ESTO!' e SEMPRE prioriza FOTO EDITORIAL FORTE
        # (matéria / rosto / ação) no Beat #0 (00:00-00:03) — NUNCA abre com B-roll de jogadores andando de costas!
        if beats:
            beats[0]["pointer_overlay"] = None
        b0_serious = is_serious_or_mourning_beat(str(beats[0].get("text") or "")) if beats else False
        chosen_open_photo: dict[str, Any] | None = None
        if article_fallback_photos:
            # 1º foto da matéria com rosto/ação (respeitando tom emocional); 2º qualquer foto limpa da matéria
            for pref_face in (True, False):
                for p_cand in article_fallback_photos:
                    if b0_serious and is_festive_celebration_clip(p_cand):
                        continue
                    if pref_face and not p_cand.get("hasFace"):
                        continue
                    chosen_open_photo = dict(p_cand)
                    article_fallback_photos.remove(p_cand)
                    break
                if chosen_open_photo is not None:
                    break

        if chosen_open_photo is not None:
            beat_media_metas[0] = chosen_open_photo
            open_left_meta = dict(chosen_open_photo)
            open_right_meta = dict(chosen_open_photo)
            _log(
                log_cb,
                "[Beat #01] Abertura sem split -> FOTO EDITORIAL DA MATÉRIA (Vision OK) no frame 0 (00:00–00:03)!",
            )
        else:
            # Deixa beat 0 livre para receber a foto editorial contextual #0 no Mix Híbrido (antes de qualquer B-Roll!)
            _log(
                log_cb,
                "[Beat #01] Sem foto de entidade/matéria na abertura -> reservando Beat #01 para Foto Editorial Contextual de impacto.",
            )

    # 5) TRAVA RIGOROSA DO `versus_card` (Regra 3D) ANTES do loop de beats p/ não desperdiçar cota de `sourceId`:
    vc_beat_idx = int(versus_card.get("beat_index", 7))
    vc_left_name = str(versus_card.get("left_subject_name") or "").strip()
    vc_right_name = str(versus_card.get("right_subject_name") or "").strip()
    vc_left_meta = verified_by_key.get(normalize_text(vc_left_name)) if vc_left_name else protagonist_meta
    vc_right_meta = verified_by_key.get(normalize_text(vc_right_name)) if vc_right_name else None
    if vc_left_meta and vc_right_meta and normalize_text(vc_left_name) == normalize_text(vc_right_name):
        vc_right_meta = None

    # 5) TRAVA RIGOROSA DO `versus_card` (Regra 3D + Fidelidade ao Rival):
    # - Se `right_label` for um clube/rival externo (ex.: BOCA JUNIORS, AMÉRICA, PUMAS, CHIVAS),
    #   NUNCA usa B-roll do próprio clube principal no lado direito! Tenta foto limpa do rival via `right_image_query`;
    #   se não achar mídia verificada do rival, DESATIVA o `versus_card`.
    GENERIC_HOME_SIDE_LABELS = {
        "aficion", "afición", "estadio", "hinchada", "tribuna", "fans", "crowd", "stadium",
        "directiva", "vestidor", "nueva era", "new era", "proyecto", "futuro", "crisis",
        "la noria", "coapa", "verde valle", "el nido", "la maquina", "sangre azul",
        "el americanismo", "laker nation", "cowboys nation", "front office", "locker room",
    }
    main_club_norm = normalize_text(str(club_profile.get("club_name") or ""))
    main_nicks = {normalize_text(n) for n in (club_profile.get("nicknames") or []) if n}
    r_label_raw = str(versus_card.get("right_label") or "").strip()
    r_label_norm = normalize_text(r_label_raw)
    right_is_external_rival = bool(
        r_label_norm
        and r_label_norm not in GENERIC_HOME_SIDE_LABELS
        and r_label_norm not in main_club_norm
        and main_club_norm not in r_label_norm
        and not any(r_label_norm in nk or nk in r_label_norm for nk in main_nicks if len(nk) >= 4)
        and not vc_right_name
    )

    def _try_fetch_verified_rival_photo(rival_label: str, query: str) -> dict[str, Any] | None:
        """Busca 1 foto limpa e verificada no Gemini Vision pertencente ao RIVAL (nunca ao clube principal)."""
        if DDGS is None or not query.strip():
            return None
        try:
            q_clean = f"{query.strip()} {NEGATIVE_SEARCH_SUFFIX}"
            with DDGS() as ddgs:
                res = (
                    ddgs.images(query=q_clean, region="us-en" if is_en else "mx-es", size="Large", type_image="photo", max_results=8, safesearch="moderate")
                    if _DDGS_NEW_API
                    else ddgs.images(keywords=q_clean, region="us-en" if is_en else "mx-es", size="Large", type_image="photo", max_results=8, safesearch="moderate")
                )
            for idx_r, item in enumerate((res or [])[:6]):
                u = str(item.get("image") or "").strip()
                if not u or _is_blocked_image_url(u) or dedup_registry.is_duplicate(source_url=u):
                    continue
                try:
                    rr = requests.get(u, headers=IMAGE_HEADERS, timeout=7)
                    if rr.status_code != 200 or len(rr.content) < 25_000:
                        continue
                    raw_im = ImageOps.exif_transpose(Image.open(io.BytesIO(rr.content))).convert("RGB")
                    if max(raw_im.size) < 700 or min(raw_im.size) < 420:
                        continue
                    out_p = photos_dir / f"versus_rival_{slugify(rival_label, 18)}_{idx_r}.jpg"
                    raw_im.save(out_p, format="JPEG", quality=92)
                    api_k = str(cfg.get("gemini_api_key") or "").strip() or load_gemini_api_key()
                    if api_k:
                        buf_v = io.BytesIO()
                        thumb_v = raw_im.copy()
                        thumb_v.thumbnail((640, 640))
                        thumb_v.save(buf_v, format="JPEG", quality=85)
                        b64_v = base64.b64encode(buf_v.getvalue()).decode("ascii")
                        v_prompt = (
                            f'Verify if this photo clearly represents the rival club/team "{rival_label}" (its stadium, jersey, fans or badge) '
                            f'AND does NOT belong to "{club_profile.get("club_name", "")}". '
                            f'Reject watermarks, TV banners, memes or wrong teams. '
                            f'Respond ONLY JSON: {{"approved": true/false, "reason": "short"}}'
                        )
                        v_raw = call_gemini_vision(
                            prompt=v_prompt,
                            api_key=api_k,
                            images_b64=[b64_v],
                            expect_json=True,
                            temperature=0.1,
                            max_tokens=512,
                            timeout=25,
                        )
                        v_obj = _parse_json_strict(v_raw)
                        if not bool(v_obj.get("approved")):
                            out_p.unlink(missing_ok=True)
                            continue
                    cv_m = _analyze_image_opencv(raw_im)
                    dh = _compute_dhash(raw_im)
                    sha_s = sha256_file(out_p)
                    dedup_registry.register(source_url=u, saved_sha256=sha_s, dhash=dh)
                    return {
                        "path": out_p,
                        "mediaType": "image",
                        "sourceUrl": u,
                        "savedSha256": sha_s,
                        "dhash": dh,
                        "width": raw_im.width,
                        "height": raw_im.height,
                        "aspectRatio": round(raw_im.width / float(max(1, raw_im.height)), 3),
                        "sharpness": cv_m["sharpness"],
                        "hasFace": cv_m["hasFace"],
                        "focusX": cv_m["focusX"],
                        "focusY": cv_m["focusY"],
                        "layoutMode": "framed_cinema",
                        "subjectName": rival_label,
                        "verifiedByVision": True,
                        "fromCache": False,
                    }
                except Exception:
                    continue
        except Exception:
            return None
        return None

    is_ex_story = _is_ex_player_story(article, club_profile)
    versus_enabled = bool(versus_card.get("enabled", True))
    v_left_meta: dict[str, Any] | None = None
    v_right_meta: dict[str, Any] | None = None
    if not versus_enabled:
        _log(log_cb, "[Versus Lock] Roteiro indicou ausência de confronto genuíno (`enabled=false`) -> versus_card desativado.")
    elif vc_left_meta is not None and vc_right_meta is not None:
        v_left_meta = dict(vc_left_meta)
        v_right_meta = dict(vc_right_meta)
        beat_media_metas[vc_beat_idx] = dict(v_right_meta)
        _log(
            log_cb,
            f"[Versus Lock] ✔ Duelo PESSOA vs PESSOA aprovado pelo Vision: '{versus_card['left_label']}' ({vc_left_name}) vs '{versus_card['right_label']}' ({vc_right_name}).",
        )
    elif vc_left_meta is not None and right_is_external_rival:
        rival_meta = _try_fetch_verified_rival_photo(r_label_raw, str(versus_card.get("right_image_query") or f"{r_label_raw} stadium fans photo"))
        if rival_meta is not None:
            v_left_meta = dict(vc_left_meta)
            v_right_meta = dict(rival_meta)
            beat_media_metas[vc_beat_idx] = dict(rival_meta)
            _log(
                log_cb,
                f"[Versus Lock] ✔ Duelo PROTAGONISTA vs RIVAL verificado pelo Vision: '{versus_card['left_label']}' vs '{r_label_raw}'.",
            )
        else:
            versus_enabled = False
            _log(
                log_cb,
                f"[Versus Lock] Sem mídia verificada para o rival '{r_label_raw}' -> versus_card desativado (proibido usar B-Roll do clube principal como rival!).",
            )
    elif vc_left_meta is not None and is_ex_story:
        # Pauta de ex-jogador ("por onde anda") sem rival verificado no lado direito -> NÃO forçar `EX-JOGADOR vs LA MÁQUINA` com bandeira genérica!
        versus_enabled = False
        _log(
            log_cb,
            f"[Versus Lock] Pauta de ex-jogador sem confronto direto verificado ('{versus_card['left_label']}' vs '{versus_card['right_label']}') -> versus_card desativado.",
        )
    elif vc_left_meta is not None:
        v_left_meta = dict(vc_left_meta)
        # Escolhe apenas clipe dinâmico real da torcida/estádio (evitando bandeira estática genérica no lado direito do Versus!)
        dynamic_fans_pool = [
            c for c in video_clips
            if str(c.get("sceneCategory") or "") in ("fans", "stadium") and _score_opening_impact_clip(c)[0] == 0
        ]
        fan_pick = _pick_broll_clip_for_category(
            desired_cat="fans",
            clips=dynamic_fans_pool if dynamic_fans_pool else video_clips,
            clip_use_counts=clip_use_counts if not dynamic_fans_pool else {},
            source_use_counts=source_use_counts,
            prev_source_id="",
            strict_category_first=True,
            source_beat_history=source_beat_history,
            current_beat_idx=vc_beat_idx,
            used_video_paths=used_video_paths,
            club_profile=club_profile,
            is_ex_player_story=is_ex_story,
            media_history=media_history,
        )
        if fan_pick is not None and _score_opening_impact_clip(fan_pick[1])[0] == 0:
            _, fan_clip = fan_pick
            # Sincroniza contagem se veio do subpool `dynamic_fans_pool`
            if dynamic_fans_pool:
                for orig_i, orig_c in enumerate(video_clips):
                    if orig_c.get("path") == fan_clip.get("path"):
                        clip_use_counts[orig_i] = clip_use_counts.get(orig_i, 0) + 1
                        break
            v_right_meta = dict(fan_clip)
            beat_media_metas[vc_beat_idx] = dict(fan_clip)
            fan_cat = str(fan_clip.get("sceneCategory") or "fans")
            if vc_right_name:
                versus_card["right_label"] = (
                    ("FANS" if fan_cat == "fans" else "STADIUM")
                    if is_en
                    else ("AFICIÓN" if fan_cat == "fans" else "ESTADIO")
                )
            _log(
                log_cb,
                f"[Versus Lock] ✔ Ajustado automaticamente para '{versus_card['left_label']}' (Vision OK) vs '{versus_card['right_label']}' (B-Roll dinâmico [{fan_cat}]).",
            )
        else:
            versus_enabled = False
            _log(log_cb, "[Versus Lock] Sem clipe dinâmico da torcida/estádio (evitando bandeira estática genérica) -> versus_card desativado.")
    else:
        versus_enabled = False
        _log(
            log_cb,
            "[Versus Lock] Nenhum protagonista com foto verificada pelo Vision -> versus_card desativado (evitando rosto errado).",
        )

    # Primeiro garante alinhamento exato de `subject_name` com o texto falado de cada beat!
    beats = align_beat_subjects_to_text(beats)
    script_pkg["beats"] = beats

    # Aloca as fotos verificadas dos personagens secundários APENAS no beat cujo texto realmente cita o personagem!
    photo_beat_indices: list[int] = []
    art_fb_cursor = 0
    for bi in range(1, n_total - 1):
        if bi == vc_beat_idx:
            continue
        req_subj = str(beats[bi].get("subject_name") or "").strip()
        if not req_subj:
            continue
        if not _beat_mentions_subject(str(beats[bi].get("text") or ""), req_subj):
            beats[bi]["subject_name"] = ""
            continue
        sk = normalize_text(req_subj)
        if sk not in verified_by_key:
            if art_fb_cursor < len(article_fallback_photos) and all(abs(bi - prev) >= 2 for prev in photo_beat_indices):
                afm = dict(article_fallback_photos[art_fb_cursor])
                art_fb_cursor += 1
                beat_media_metas[bi] = afm
                photo_beat_indices.append(bi)
                _log(
                    log_cb,
                    f"[Beat #{bi + 1:02d}] FOTO DA MATÉRIA (Fallback Vision OK para '{req_subj}' • {afm['width']}x{afm['height']} • {afm['layoutMode']})",
                )
                continue
            _log(log_cb, f"[Beat #{bi + 1:02d}] subject_name='{req_subj}' não aprovado pelo Vision -> trocado por B-Roll validado.")
            beats[bi]["subject_name"] = ""
            continue
        if sk in used_entity_keys_in_beats:
            continue
        em = dict(verified_by_key[sk])
        beat_media_metas[bi] = em
        used_entity_keys_in_beats.add(sk)
        photo_beat_indices.append(bi)
        _log(
            log_cb,
            f"[Beat #{bi + 1:02d}] FOTO VERIFICADA '{req_subj}' (alinhada ao texto • {'CACHE' if em.get('fromCache') else 'VISION OK'} • {em['width']}x{em['height']} • {em['layoutMode']})",
        )

    # Alocação proativa das fotos editoriais aprovadas da própria matéria (`article_images` / `og_image`):
    # 1º prioriza beats de tom sério/luto (evitando cenas festivas de cache),
    # 2º cobre beats intermediários espaçados (>= 2 beats de distância) para garantir relevância real e reduzir reciclagem de cache!
    if article_fallback_photos and art_fb_cursor < len(article_fallback_photos):
        remaining_art_photos = list(article_fallback_photos[art_fb_cursor:])
        # Ordena beats candidatos livres: primeiro beats sérios/luto, depois beats intermediários bem distribuídos
        free_mid_beats = [
            bi for bi in range(1, n_total - 1)
            if beat_media_metas[bi] is None and bi != vc_beat_idx
        ]
        serious_mid = [bi for bi in free_mid_beats if is_serious_or_mourning_beat(str(beats[bi].get("text") or ""))]
        regular_mid = [bi for bi in free_mid_beats if bi not in serious_mid]
        # Distribui os beats regulares de forma espaçada ao longo do vídeo (terço inicial, meio, terço final)
        regular_spaced: list[int] = []
        if regular_mid:
            step_r = max(2, len(regular_mid) // max(1, len(remaining_art_photos)))
            for idx_r in range(0, len(regular_mid), step_r):
                regular_spaced.append(regular_mid[idx_r])
            for bi_r in regular_mid:
                if bi_r not in regular_spaced:
                    regular_spaced.append(bi_r)

        for target_bi in serious_mid + regular_spaced:
            if not remaining_art_photos:
                break
            if any(abs(target_bi - prev) < 2 for prev in photo_beat_indices):
                continue
            is_ser = target_bi in serious_mid
            # Em beat sério/luto, escolhe foto `sober`/`neutral` (nunca `festive`!)
            pick_idx = -1
            for p_i, p_obj in enumerate(remaining_art_photos):
                if is_ser and is_festive_celebration_clip(p_obj):
                    continue
                pick_idx = p_i
                break
            if pick_idx < 0:
                continue
            afm = dict(remaining_art_photos.pop(pick_idx))
            beat_media_metas[target_bi] = afm
            photo_beat_indices.append(target_bi)
            _log(
                log_cb,
                f"[Beat #{target_bi + 1:02d}] FOTO EDITORIAL DA MATÉRIA (Vision OK • tone={afm.get('emotionalTone', 'neutral')} • {afm['width']}x{afm['height']})",
            )

    # MIX HÍBRIDO REAL (~50% Foto Editorial Nova + ~50% Vídeo B-Roll — teto de <=30% clipes em cooldown!):
    # Quando o vídeo tem poucas fotos de entidades/matéria (< 6 ou < metade dos beats) OU os beats restantes
    # forçariam >30% de clipes em cooldown, busca fotos editoriais frescas de imprensa esportiva (Ken Burns / framed_cinema)
    # para os temas/rivais/estádios citados nos beats e intercala com os melhores clipes de vídeo!
    fresh_video_available = sum(
        1
        for c in video_clips
        if not compute_clip_cooldown_info(c, media_history)["in_cooldown"]
        and str(Path(c.get("path") or "").resolve()).lower() not in used_video_paths
    )
    remaining_free_beats = [
        bi for bi in range(0, n_total - 1)
        if beat_media_metas[bi] is None and bi != vc_beat_idx
    ]
    target_hybrid_photos = max(6, min(n_total // 2, n_total - 4))
    max_allowed_cd_videos = max(1, int(n_total * 0.30))
    min_photos_for_cd_cap = max(0, len(remaining_free_beats) - (fresh_video_available + max_allowed_cd_videos))
    need_editorial_photos = max(
        target_hybrid_photos - len(photo_beat_indices),
        min_photos_for_cd_cap,
        1 if (beat_media_metas and beat_media_metas[0] is None) else 0,
    )

    if need_editorial_photos > 0 and remaining_free_beats:
        def _editorial_priority(bi_c: int) -> tuple[int, int]:
            if bi_c == 0:
                return (-1, 0)
            txt_c = normalize_text(str(beats[bi_c].get("text") or ""))
            is_ser_c = is_serious_or_mourning_beat(txt_c)
            has_concrete = any(
                kw in txt_c
                for kw in (
                    "pumas", "toluca", "chivas", "america", "inter miami", "campeones", "leagues cup",
                    "concachampions", "vancouver", "penales", "bicampeon", "tricampeon", "estadio",
                    "tigres", "monterrey", "boca", "river", "messi", "lakers", "cowboys", "celtics",
                )
            )
            return (0 if is_ser_c else (1 if has_concrete else 2), bi_c)

        ordered_free = sorted(remaining_free_beats, key=_editorial_priority)
        chosen_editorial_specs: list[dict[str, Any]] = []
        planned_photo_idxs = set(photo_beat_indices)
        for bi_c in ordered_free:
            if len(chosen_editorial_specs) >= need_editorial_photos + 2:
                break
            if any(abs(bi_c - p) < 2 for p in planned_photo_idxs):
                continue
            txt_raw = str(beats[bi_c].get("text") or "")
            chosen_editorial_specs.append(
                {
                    "beat_index": bi_c,
                    "text": txt_raw,
                    "image_query": str(beats[bi_c].get("image_query") or ""),
                    "is_serious": is_serious_or_mourning_beat(txt_raw),
                }
            )
            planned_photo_idxs.add(bi_c)
        if len(chosen_editorial_specs) < min_photos_for_cd_cap:
            for bi_c in ordered_free:
                if len(chosen_editorial_specs) >= min_photos_for_cd_cap + 1:
                    break
                if bi_c in planned_photo_idxs:
                    continue
                txt_raw = str(beats[bi_c].get("text") or "")
                chosen_editorial_specs.append(
                    {
                        "beat_index": bi_c,
                        "text": txt_raw,
                        "image_query": str(beats[bi_c].get("image_query") or ""),
                        "is_serious": is_serious_or_mourning_beat(txt_raw),
                    }
                )
                planned_photo_idxs.add(bi_c)

        if chosen_editorial_specs:
            _log(
                log_cb,
                f"[Mix Híbrido] Buscando até {need_editorial_photos} foto(s) editorial(is) contextual(is) "
                f"(atual={len(photo_beat_indices)} fotos, vídeos frescos={fresh_video_available}, teto cooldown={max_allowed_cd_videos})...",
            )
            editorial_map = resolve_contextual_editorial_photos(
                beat_specs=chosen_editorial_specs,
                club_profile=club_profile,
                article_title=str(article.get("title") or ""),
                photos_dir=photos_dir,
                dedup_registry=dedup_registry,
                analyze_opencv_fn=_analyze_image_opencv,
                dhash_fn=_compute_dhash,
                is_blocked_url_fn=_is_blocked_image_url,
                domain_priority_fn=_domain_priority,
                config=cfg,
                max_photos=need_editorial_photos,
                log_cb=log_cb,
            )
            for bi_ed, ed_meta in sorted(editorial_map.items()):
                if beat_media_metas[bi_ed] is None:
                    beat_media_metas[bi_ed] = dict(ed_meta)
                    photo_beat_indices.append(bi_ed)
                    if bi_ed == 0:
                        open_left_meta = dict(ed_meta)
                        open_right_meta = dict(ed_meta)
                    _log(
                        log_cb,
                        f"[Beat #{bi_ed + 1:02d}] FOTO EDITORIAL CONTEXTUAL '{ed_meta.get('subjectName', '')}' "
                        f"(Ken Burns • tone={ed_meta.get('emotionalTone', 'neutral')} • {ed_meta['width']}x{ed_meta['height']})",
                    )

    # Garantia absoluta para Beat #0: se ainda estiver livre após fotos da matéria e editoriais,
    # nunca abre com B-roll de treino/andando de costas — busca 1 foto editorial dedicada ou B-roll de torcida/estádio!
    if beat_media_metas and beat_media_metas[0] is None:
        non_training_clips = [
            c for c in video_clips
            if str(c.get("sceneCategory") or "") in ("fans", "stadium")
            and _score_opening_impact_clip(c)[0] == 0
        ]
        impact_pick0 = _pick_high_impact_opening_clip(
            clips=non_training_clips if non_training_clips else video_clips,
            clip_use_counts=clip_use_counts if not non_training_clips else {},
            source_use_counts=source_use_counts,
            source_beat_history=source_beat_history,
            used_video_paths=used_video_paths,
            beat=beats[0] if beats else None,
            media_history=media_history,
        )
        if impact_pick0 is not None:
            cm0 = dict(impact_pick0[1])
            if non_training_clips:
                for orig_i, orig_c in enumerate(video_clips):
                    if orig_c.get("path") == cm0.get("path"):
                        clip_use_counts[orig_i] = clip_use_counts.get(orig_i, 0) + 1
                        break
            beat_media_metas[0] = cm0
            open_left_meta = dict(cm0)
            open_right_meta = dict(cm0)
            prev_video_source_id = str(cm0.get("sourceId") or "")
            _log(
                log_cb,
                f"[Beat #01] Fallback final de abertura -> B-Roll de impacto [{cm0.get('sceneCategory', '?')}] (zero treino de costas).",
            )

    # Aloca B-Roll auditado com matching semântico inteligente + 0 `.mp4` repetidos + anti-repetição (máx 2/fonte, distância >= 4 beats)
    # + TRAVA DE VARIEDADE: no MÁXIMO 3 beats consecutivos da mesma categoria de B-Roll (intercalando training/fans/stadium até o final!)
    def _blocked_cats_for_beat(bi_idx: int) -> set[str]:
        blocked: set[str] = set()
        # Conta quantos beats imediatamente anteriores têm a mesma categoria de vídeo B-Roll
        prev_cats: list[str] = []
        k = bi_idx - 1
        while k >= 0 and len(prev_cats) < 3:
            m_prev = beat_media_metas[k]
            if not m_prev or m_prev.get("mediaType") != "video":
                break
            prev_cats.append(str(m_prev.get("sceneCategory") or "stadium"))
            k -= 1
        if len(prev_cats) >= 3 and len(set(prev_cats)) == 1:
            blocked.add(prev_cats[0])

        # Lookahead: se beat bi+1 já está pré-alocado (ex.: versus_card) e junto com bi-2..bi-1 formaria 4 seguidos da mesma categoria
        next_cats: list[str] = []
        k2 = bi_idx + 1
        while k2 < n_total and len(next_cats) < 3:
            m_nxt = beat_media_metas[k2]
            if not m_nxt or m_nxt.get("mediaType") != "video":
                break
            next_cats.append(str(m_nxt.get("sceneCategory") or "stadium"))
            k2 += 1
        for cand_cat in ("training", "fans", "stadium", "press_or_arrival"):
            left_run = 0
            for c_p in prev_cats:
                if c_p == cand_cat:
                    left_run += 1
                else:
                    break
            right_run = 0
            for c_n in next_cats:
                if c_n == cand_cat:
                    right_run += 1
                else:
                    break
            if left_run + 1 + right_run > 3:
                blocked.add(cand_cat)
        return blocked

    for bi in range(n_total):
        if beat_media_metas[bi] is not None:
            continue
        desired_cat = _infer_beat_desired_scene_category(
            beats[bi],
            club_profile=club_profile,
            is_final_beat=(bi == n_total - 1),
        )
        blocked_cats = _blocked_cats_for_beat(bi)
        picked = _pick_broll_clip_for_category(
            desired_cat=desired_cat,
            clips=video_clips,
            clip_use_counts=clip_use_counts,
            source_use_counts=source_use_counts,
            prev_source_id=prev_video_source_id,
            beat=beats[bi],
            source_beat_history=source_beat_history,
            current_beat_idx=bi,
            used_video_paths=used_video_paths,
            blocked_categories=blocked_cats,
            club_profile=club_profile,
            is_ex_player_story=is_ex_story,
            media_history=media_history,
        )
        if picked is not None:
            _, clip_meta = picked
            cm = dict(clip_meta)
            cm["desiredCategory"] = desired_cat
            beat_media_metas[bi] = cm
            prev_video_source_id = str(cm.get("sourceId") or "")
            streak_note = f" | evitou={','.join(sorted(blocked_cats))}" if blocked_cats else ""
            _log(
                log_cb,
                f"[Beat #{bi + 1:02d}] B-ROLL [{cm.get('sceneCategory', '?'):16s}] (alvo={desired_cat:16s}{streak_note} | {cm.get('uploadDate', '?')} | {cm.get('sourceTitle', '')[:36]})",
            )

    # Caso extremo: se não houve B-Roll nenhum (ex: YouTube offline), faz fallback para fotos auditadas sem duplicar
    missing_beats = [bi for bi in range(n_total) if beat_media_metas[bi] is None]
    if missing_beats:
        _log(log_cb, f"[Fallback] {len(missing_beats)} beat(s) sem vídeo B-Roll — coletando fotos editoriais auditadas únicas...")
        fb_subset = [beats[bi] for bi in missing_beats]
        fb_photos, _, _ = collect_sports_photos(
            article=article,
            beats=fb_subset,
            versus_card=versus_card,
            preset_cfg=preset_cfg,
            photos_dir=photos_dir,
            config=cfg,
            log_cb=log_cb,
            progress_cb=progress_cb,
        )
        for pos, bi in enumerate(missing_beats):
            pm = dict(fb_photos[pos])
            pm["mediaType"] = "image"
            pm["savedSha256"] = sha256_file(Path(pm["path"]))
            beat_media_metas[bi] = pm

    final_beat_metas: list[dict[str, Any]] = [m for m in beat_media_metas if m is not None]
    if v_left_meta is None:
        v_left_meta = final_beat_metas[0]
    if v_right_meta is None:
        v_right_meta = final_beat_metas[min(1, len(final_beat_metas) - 1)]

    # Finaliza Opening Split-Screen (fallback seguro se sem protagonista/B-Roll pré-reservado)
    if open_left_meta is None:
        open_left_meta = dict(final_beat_metas[0])
    if open_right_meta is None:
        open_right_meta = dict(final_beat_metas[min(1, len(final_beat_metas) - 1)])

    # Auditoria de espaçamento e limite por `sourceId`
    max_src_uses_actual = max(source_use_counts.values()) if source_use_counts else 0
    min_gap_actual: int | None = None
    for b_list in source_beat_history.values():
        sb = sorted(set(b_list))
        for i in range(1, len(sb)):
            g = sb[i] - sb[i - 1]
            if min_gap_actual is None or g < min_gap_actual:
                min_gap_actual = g
    _log(
        log_cb,
        f"[Anti-Repetition] Fontes distintas usadas: {len(source_use_counts)} | Máx usos/sourceId: {max_src_uses_actual} (meta <=2) | "
        f"Menor distância entre mesma fonte: {min_gap_actual if min_gap_actual is not None else 'N/A'} beats (meta >=4).",
    )

    # Auditoria final obrigatória: confirma 0 imagens repetidas, 0 vídeos `.mp4` repetidos e 0 clipes > 24 meses!
    seen_beat_img_urls: set[str] = set()
    seen_beat_img_shas: set[str] = set()
    seen_beat_vid_paths: set[str] = set()
    dup_images_found = 0
    dup_videos_found = 0
    over_24m_clips_found = 0
    for bi, pm in enumerate(final_beat_metas):
        if pm.get("mediaType") == "video":
            if int(pm.get("ageDays") or 0) > MAX_BROLL_AGE_DAYS:
                over_24m_clips_found += 1
            vp = str(Path(pm["path"]).resolve()).lower()
            if vp in seen_beat_vid_paths:
                dup_videos_found += 1
            seen_beat_vid_paths.add(vp)
        else:
            nu = normalize_source_url(str(pm.get("sourceUrl") or ""))
            sha = str(pm.get("savedSha256") or sha256_file(Path(pm["path"])))
            if (nu and nu in seen_beat_img_urls) or (sha in seen_beat_img_shas):
                dup_images_found += 1
            if nu:
                seen_beat_img_urls.add(nu)
            seen_beat_img_shas.add(sha)

    # Calcula maior sequência consecutiva da mesma categoria de B-Roll (meta <= 3!)
    max_consec_broll_cat = 0
    cur_broll_cat = ""
    cur_broll_run = 0
    for pm in final_beat_metas:
        if pm.get("mediaType") == "video":
            cc = str(pm.get("sceneCategory") or "stadium")
            if cc == cur_broll_cat:
                cur_broll_run += 1
            else:
                cur_broll_cat = cc
                cur_broll_run = 1
            if cur_broll_run > max_consec_broll_cat:
                max_consec_broll_cat = cur_broll_run
        else:
            cur_broll_cat = ""
            cur_broll_run = 0

    n_vid_beats = sum(1 for m in final_beat_metas if m.get("mediaType") == "video")
    n_img_beats = len(final_beat_metas) - n_vid_beats
    cooldown_clips_count = 0
    max_clip_use_count = 0
    for pm in final_beat_metas:
        if pm.get("mediaType") == "video":
            cd_check = compute_clip_cooldown_info(pm, media_history)
            if cd_check["in_cooldown"] or pm.get("_inCooldown"):
                cooldown_clips_count += 1
            uc = max(int(cd_check.get("use_count") or 0), int(pm.get("_useCount") or 0))
            if uc > max_clip_use_count:
                max_clip_use_count = uc
    cooldown_clips_ratio = round(cooldown_clips_count / float(max(1, len(final_beat_metas))), 3)
    _log(
        log_cb,
        f"[Audit V1.0] Mix final: {n_vid_beats} vídeo(s) B-Roll + {n_img_beats} foto(s) verificada(s) | "
        f"Em cooldown: {cooldown_clips_count}/{len(final_beat_metas)} ({cooldown_clips_ratio * 100:.0f}% · maxUse={max_clip_use_count}x) | "
        f"Imagens repetidas: {dup_images_found} | Vídeos .mp4 repetidos: {dup_videos_found} | "
        f"Máx B-Roll mesma categoria seguida: {max_consec_broll_cat} (meta <=3) | Clipes > 24 meses: {over_24m_clips_found}!",
    )

    # 6) Narração contínua em 1 ÚNICA chamada Gemini Flash TTS + alinhamento faster-whisper (INTOCADO!)
    check_cancelled(cancel_token)
    if progress_cb:
        progress_cb(0.48, "Gerando voz única + alinhamento faster-whisper...")
    tl = build_synced_sports_audio(
        beats=beats,
        preset_cfg=preset_cfg,
        voice_choice=voice_choice,
        audio_dir=audio_dir,
        config=cfg,
        target_dur_min=float(script_pkg.get("target_dur_min", 61.5)),
        target_dur_max=float(script_pkg.get("target_dur_max", 66.5)),
        target_dur_ideal=float(script_pkg.get("target_dur_ideal", 63.0)),
        log_cb=log_cb,
        progress_cb=progress_cb,
        cancel_token=cancel_token,
    )

    # Salva legenda, hashtags e relatório de auditoria completo
    versus_summary = (
        f"{versus_card['left_label']} vs {versus_card['right_label']} — {versus_card['question']} (Beat #{versus_card['beat_index'] + 1})"
        if versus_enabled
        else "DESATIVADO (trava de verificação facial Vision)"
    )
    meta_txt = (
        f"=== YOUTUBE TITLE (<=85 CHARS) ===\n"
        f"{script_pkg['youtube_title']}\n\n"
        f"=== YOUTUBE DESCRIPTION / TIKTOK CAPTION ===\n"
        f"{script_pkg['youtube_description']}\n\n"
        f"=== PINNED COMMENT ===\n"
        f"{script_pkg['pinned_comment']}\n\n"
        f"=== RESUMO DA PAUTA & AUDITORIA V1.0 ===\n"
        f"Clube/Perfil: {club_profile.get('club_name')} ({club_profile.get('league')} • {club_profile.get('language')})\n"
        f"Manchete: {script_pkg['headline_banner']}\n"
        f"Notícia Base: {article['title']}\n"
        f"Fonte Confiável: {article.get('source', '')} ({article.get('trusted_domain', '')})\n"
        f"Mídia: {n_vid_beats} clipes vídeo real 9:16 (<=24m, Vision) + {n_img_beats} fotos verificadas (Vision/Cache)\n"
        f"Auditoria: {dup_images_found} imagens repetidas • {dup_videos_found} vídeos .mp4 repetidos • {over_24m_clips_found} clipes > 24 meses\n"
        f"Versus/Split: {versus_summary}\n"
        f"Ritmo: {len(beats)} cortes • {script_pkg['word_count']} palavras • {tl['totalDurationSec']:.2f}s ({tl['speedFactor']:.2f}x • voz única • faster-whisper)\n\n"
        + "\n".join(
            f"  [{bt['startSec']:05.2f}s–{bt['endSec']:05.2f}s | {beats[bt['index']]['transition']:10s} | "
            f"{final_beat_metas[bt['index']].get('mediaType', 'image').upper():5s} | "
            f"{(final_beat_metas[bt['index']].get('sceneCategory') or final_beat_metas[bt['index']].get('subjectName') or final_beat_metas[bt['index']].get('layoutMode', '')):16s}] {bt['text']}"
            for bt in tl["beatTimings"]
        )
        + "\n"
    )
    meta_path = work_dir / "tiktok_metadata.txt"
    meta_path.write_text(meta_txt, encoding="utf-8")

    # 7) Stage dos assets no Remotion public/jobs/<job_id>/
    check_cancelled(cancel_token)
    if progress_cb:
        progress_cb(0.67, "Preparando clipes, SFX (whoosh/pop/impact) e trilha tensa...")
    job_id = f"sports65s_{stamp}"
    state_out["job_id"] = job_id
    job_public = REMOTION_PUBLIC_JOBS / job_id
    job_public.mkdir(parents=True, exist_ok=True)

    rel_narr = _stage_file(Path(tl["narrationPath"]), job_public, "narration.wav")
    bed_wav = generate_sports_tension_bed(BASE_DIR / "assets" / "music" / "sports_tension_bed.wav")
    rel_music = _stage_file(bed_wav, job_public, "sports_tension_bed.wav")
    sfx_map = generate_sports_sfx_pack(BASE_DIR / "assets" / "sfx")
    rel_sfx = {k: _stage_file(p, job_public, p.name) for k, p in sfx_map.items()}

    open_l_is_vid = open_left_meta.get("mediaType") == "video"
    open_r_is_vid = open_right_meta.get("mediaType") == "video"
    rel_open_l = _stage_file(Path(open_left_meta["path"]), job_public, f"open_split_left{'.mp4' if open_l_is_vid else '.jpg'}")
    rel_open_r = _stage_file(Path(open_right_meta["path"]), job_public, f"open_split_right{'.mp4' if open_r_is_vid else '.jpg'}")

    rel_v_left = ""
    rel_v_right = ""
    if versus_enabled:
        vl_ext = ".mp4" if v_left_meta.get("mediaType") == "video" else ".jpg"
        vr_ext = ".mp4" if v_right_meta.get("mediaType") == "video" else ".jpg"
        # Se a esquerda do versus for exatamente o mesmo protagonista da abertura (única exceção permitida!), reutiliza o arquivo staged
        if Path(v_left_meta["path"]) == Path(open_left_meta["path"]):
            rel_v_left = rel_open_l
        else:
            rel_v_left = _stage_file(Path(v_left_meta["path"]), job_public, f"versus_left{vl_ext}")
        rel_v_right = _stage_file(Path(v_right_meta["path"]), job_public, f"versus_right{vr_ext}")

    staged_beats: list[dict[str, Any]] = []
    for bt in tl["beatTimings"]:
        bi = bt["index"]
        pm = final_beat_metas[bi]
        is_vid = pm.get("mediaType") == "video"
        ext = ".mp4" if is_vid else ".jpg"
        rel_media = _stage_file(Path(pm["path"]), job_public, f"beat_{bi:02d}{ext}")
        po = beats[bi].get("pointer_overlay")
        vc_item = beats[bi].get("visual_callout")
        # Nunca exibe visualCallout junto com openingSplit, versusCard ou pointerOverlay no mesmo beat
        if (
            (bi == 0 and opening_split_enabled)
            or (versus_enabled and bi == int(versus_card.get("beat_index", -1)))
            or po is not None
        ):
            vc_item = None
        staged_beats.append(
            {
                "index": bi,
                "startSec": bt["startSec"],
                "endSec": bt["endSec"],
                "text": bt["text"],
                "mediaType": "video" if is_vid else "image",
                "videoSrc": rel_media if is_vid else "",
                "videoStartOffsetSec": float(pm.get("videoStartOffsetSec") or 0.0) if is_vid else 0.0,
                "imageSrc": "" if is_vid else rel_media,
                "transition": beats[bi]["transition"],
                "motionMode": bi % 4,
                "width": pm["width"],
                "height": pm["height"],
                "aspectRatio": pm["aspectRatio"],
                "sharpness": pm["sharpness"],
                "hasFace": pm["hasFace"],
                "focusX": pm["focusX"],
                "focusY": pm["focusY"],
                "layoutMode": pm["layoutMode"],
                "pointerOverlay": po,
                "visualCallout": vc_item,
            }
        )

    if staged_beats and opening_split_enabled:
        # Garante que a seta da abertura (`pointerOverlay.target_side`) aponte SEMPRE para o lado onde está
        # a foto verificada do jogador principal (e nunca para o vídeo de fundo/torcida)!
        photo_side = "right" if (open_l_is_vid and not open_r_is_vid) else "left"
        photo_meta = open_right_meta if photo_side == "right" else open_left_meta
        fx_raw = float(photo_meta.get("focusX", 50.0))
        fy_raw = float(photo_meta.get("focusY", 30.0))
        staged_beats[0]["focusX"] = round(50.0 + fx_raw * 0.5, 1) if photo_side == "right" else round(fx_raw * 0.5, 1)
        staged_beats[0]["focusY"] = round(fy_raw, 1)
        if isinstance(beats[0].get("pointer_overlay"), dict):
            beats[0]["pointer_overlay"]["target_side"] = photo_side
        if isinstance(staged_beats[0].get("pointerOverlay"), dict):
            staged_beats[0]["pointerOverlay"] = {
                **staged_beats[0]["pointerOverlay"],
                "target_side": photo_side,
            }

    render_fps = 30
    audio_dur_sec = float(tl["totalDurationSec"])
    duration_in_frames = compute_sports_duration_in_frames(audio_dur_sec, fps=render_fps, tail_pad_sec=0.45)

    props: dict[str, Any] = {
        "badgeText": preset_cfg["badge"],
        "headlineBanner": script_pkg["headline_banner"],
        "primaryColor": preset_cfg["primary_color"],
        "secondaryColor": preset_cfg["secondary_color"],
        "accentColor": preset_cfg["accent_color"],
        "durationSec": audio_dur_sec,
        "audioDurationSec": audio_dur_sec,
        "durationInFrames": duration_in_frames,
        "fps": render_fps,
        "beats": staged_beats,
        "words": tl["words"],
        "narrationAudioSrc": rel_narr,
        "musicAudioSrc": rel_music,
        "musicVolume": 0.10,
        "sfx": rel_sfx,
    }
    if opening_split_enabled:
        props["openingSplit"] = {
            "leftSrc": rel_open_l,
            "leftMediaType": "video" if open_l_is_vid else "image",
            "leftFocusX": open_left_meta["focusX"],
            "leftFocusY": open_left_meta["focusY"],
            "rightSrc": rel_open_r,
            "rightMediaType": "video" if open_r_is_vid else "image",
            "rightFocusX": open_right_meta["focusX"],
            "rightFocusY": open_right_meta["focusY"],
            "leftLabel": versus_card["left_label"],
            "rightLabel": versus_card["right_label"],
        }
    if versus_enabled:
        props["versusCard"] = {
            "beatIndex": versus_card["beat_index"],
            "leftLabel": versus_card["left_label"],
            "rightLabel": versus_card["right_label"],
            "question": versus_card["question"],
            "leftImageSrc": rel_v_left,
            "leftMediaType": "video" if v_left_meta.get("mediaType") == "video" else "image",
            "rightImageSrc": rel_v_right,
            "rightMediaType": "video" if v_right_meta.get("mediaType") == "video" else "image",
            "leftFocusX": v_left_meta["focusX"],
            "leftFocusY": v_left_meta["focusY"],
            "rightFocusX": v_right_meta["focusX"],
            "rightFocusY": v_right_meta["focusY"],
        }

    # Salva metadados completos de cada beat (sem objetos Path)
    serializable_beats_meta = [
        {k: (str(v) if isinstance(v, Path) else v) for k, v in pm.items() if k != "dhash"}
        for pm in final_beat_metas
    ]
    serializable_entities = {
        k: ({ek: (str(ev) if isinstance(ev, Path) else ev) for ek, ev in v.items() if ek != "dhash"} if v else None)
        for k, v in entity_photo_map.items()
    }
    versus_has_rival_media = bool(versus_enabled and right_is_external_rival and v_right_meta is not None)
    job_data_obj: dict[str, Any] = {
        "preset": preset_name,
        "clubProfile": club_profile.get("id"),
        "editorialDnaSummary": format_editorial_dna_for_qa(club_profile),
        "isExPlayerStory": is_ex_story,
        "adaptiveMode": script_pkg.get("adaptive_mode", "standard_65s"),
        "sourceTextChars": script_pkg.get("source_text_chars", len(str(article.get("full_text") or ""))),
        "youtube_title": script_pkg["youtube_title"],
        "youtube_description": script_pkg["youtube_description"],
        "hashtags": script_pkg["hashtags"],
        "pinned_comment": script_pkg["pinned_comment"],
        "tiktok_status": "pendente",
        "tiktok_scheduled_at": "",
        "tiktok_url": "",
        "editorial_reason": str(article.get("editorial_reason") or ""),
        "corroborating_sources": list(
            article.get("corroborating_sources") or ([article.get("source")] if article.get("source") else [])
        ),
        "article": article,
        "script": script_pkg,
        "openingSplitEnabled": opening_split_enabled,
        "versusEnabled": versus_enabled,
        "versusHasRivalMedia": versus_has_rival_media,
        "entityResolution": serializable_entities,
        "audit": {
            "duplicateBeatImages": dup_images_found,
            "duplicateBeatVideos": dup_videos_found,
            "maxConsecutiveSameBrollCategory": max_consec_broll_cat,
            "clipsOver24Months": over_24m_clips_found,
            "cooldownClipsCount": cooldown_clips_count,
            "totalBeatsCount": len(final_beat_metas),
            "cooldownClipsRatio": cooldown_clips_ratio,
            "maxClipUseCount": max_clip_use_count,
            "wordCount": script_pkg["word_count"],
            "durationSec": tl["totalDurationSec"],
        },
        "durationSec": tl["totalDurationSec"],
        "speedFactor": tl["speedFactor"],
        "videoBeatsCount": n_vid_beats,
        "photoBeatsCount": n_img_beats,
        "beatTimings": tl["beatTimings"],
        "beatImagesMeta": serializable_beats_meta,
    }
    job_json_path = work_dir / "sports_job_data.json"
    job_json_path.write_text(json.dumps(job_data_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    out_mp4 = work_dir / f"sports65s_{preset_cfg['id']}_{int(round(tl['totalDurationSec']))}s_{stamp}.mp4"
    _render_remotion_sports65s(
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        log_cb=log_cb,
        progress_cb=progress_cb,
        cancel_token=cancel_token,
    )
    check_cancelled(cancel_token)

    # Exporta automaticamente `.srt` sincronizado ao lado do `.mp4` final (mesmo nome base)
    out_srt = _export_synced_srt(
        words=tl.get("words") or [],
        beat_timings=tl.get("beatTimings") or [],
        srt_path=out_mp4.with_suffix(".srt"),
        log_cb=log_cb,
    )

    # Atualiza contadores de uso dos clipes B-Roll em cache + histórico global anti-repetição entre vídeos (`media_usage_history.json`)!
    used_video_metas = [m for m in final_beat_metas if m.get("mediaType") == "video"]
    if open_right_meta.get("mediaType") == "video":
        used_video_metas.append(open_right_meta)
    if versus_enabled and v_right_meta.get("mediaType") == "video":
        used_video_metas.append(v_right_meta)
    mark_broll_cache_clips_used(used_video_metas)
    record_club_media_usage(
        club_slug_media,
        list(final_beat_metas) + ([open_right_meta] if open_right_meta else []) + ([v_right_meta] if (versus_enabled and v_right_meta) else []),
        beat01_meta=final_beat_metas[0] if final_beat_metas else None,
        job_id=job_id,
    )

    # Gera cartela 5x4 de conferência rápida (`preview_grid.jpg`) na mesma pasta de saída!
    preview_grid_path = _generate_preview_grid_jpg(
        beats=beats,
        final_beat_metas=final_beat_metas,
        open_left_meta=open_left_meta,
        open_right_meta=open_right_meta,
        versus_card=versus_card,
        versus_enabled=versus_enabled,
        v_left_meta=v_left_meta,
        v_right_meta=v_right_meta,
        out_path=work_dir / "preview_grid.jpg",
        header_title=f"{club_profile.get('club_name', '')} • {tl['totalDurationSec']:.1f}s • {script_pkg['word_count']}w • {article.get('source', '')} — {article.get('title', '')}",
        opening_split_enabled=opening_split_enabled,
        log_cb=log_cb,
    )

    # Revisor Automático Multimodal Pós-Render (Gemini 2.5 Flash Files API) — ativado por padrão em Configurações!
    check_cancelled(cancel_token)
    qa_report: dict[str, Any] = {"verdict": "PULADO", "score": 0, "skipped": True, "issues": [], "improved_title": ""}
    if bool(cfg.get("qa_auto_review_enabled", True)):
        if progress_cb:
            progress_cb(0.95, "Executando QA Multimodal no vídeo renderizado (Gemini 2.5 Flash)...")
        club_slug_qa = str(club_profile.get("id") or preset_cfg.get("id") or "club")
        recent_5_titles = _load_recent_club_youtube_titles(club_slug_qa, limit=6)
        cur_hook_norm = normalize_text(re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", script_pkg["youtube_title"]))
        recent_5_titles = [t for t in recent_5_titles if normalize_text(t) != cur_hook_norm][:5]
        qa_report = review_rendered_video_qa(
            mp4_path=out_mp4,
            job_data=job_data_obj,
            srt_path=out_srt,
            recent_titles=recent_5_titles,
            config=cfg,
            log_cb=log_cb,
        )
        # Se vídeo/áudio estão limpos e o QA devolveu melhorias de metadados (`improved_title`, `improved_description`,
        # `improved_hashtags`, `improved_pinned_comment`), aplica automaticamente no JSON, `tiktok_metadata.txt` e fila SQLite!
        qa_checks = qa_report.get("checks") if isinstance(qa_report.get("checks"), dict) else {}
        media_is_clean = (
            qa_report.get("verdict") == "APROVADO"
            or (
                bool((qa_checks.get("factual_fidelity") or {}).get("ok", True))
                and bool((qa_checks.get("language_and_pronunciation") or {}).get("ok", True))
                and bool((qa_checks.get("audio_sync_subtitles") or {}).get("ok", True))
                and bool((qa_checks.get("visual_faces_and_crops") or {}).get("ok", True))
                and int(qa_report.get("score") or 0) >= 75
            )
        )
        applied_meta_updates: list[str] = []

        if media_is_clean:
            # 1) improved_hashtags (4–6 tags coerentes, bloqueando #Fichajes em pauta de ex-jogador!)
            raw_imp_tags = qa_report.get("improved_hashtags") if isinstance(qa_report.get("improved_hashtags"), list) else []
            if raw_imp_tags:
                merged_tags = _build_dynamic_club_hashtags(
                    preset_cfg=preset_cfg,
                    club_profile=club_profile,
                    article=article,
                    llm_suggested_tags=[str(x) for x in raw_imp_tags if str(x).strip()],
                    is_en=is_en,
                )
                # Prioriza as tags limpas devolvidas pelo QA preservando base do clube e regra anti-#Fichajes em ex-jogador
                clean_qa_tags: list[str] = []
                seen_qt: set[str] = set()
                for rt in raw_imp_tags:
                    ct = "#" + re.sub(r"[^A-Za-z0-9_]", "", normalize_text(str(rt).lstrip("#")).replace(" ", ""))
                    # Mantém CamelCase original quando já for ASCII limpo
                    raw_ascii = "#" + re.sub(r"[^A-Za-z0-9_]", "", str(rt).lstrip("#"))
                    if len(raw_ascii) == len(ct):
                        ct = raw_ascii
                    tk = ct.lower()
                    if is_ex_story and tk in ("#fichajes", "#fichaje", "#refuerzos"):
                        continue
                    if len(ct) >= 3 and tk not in seen_qt:
                        seen_qt.add(tk)
                        clean_qa_tags.append(ct)
                if len(clean_qa_tags) >= 4:
                    final_tags = clean_qa_tags[:6]
                else:
                    final_tags = merged_tags
                if final_tags and final_tags != script_pkg["hashtags"]:
                    script_pkg["hashtags"] = final_tags
                    job_data_obj["hashtags"] = final_tags
                    applied_meta_updates.append("hashtags")

            # 2) improved_title (<= 85 chars incl. hashtags, sem clichês e sem tom anti-clube!)
            raw_imp = str(qa_report.get("improved_title") or "").strip()
            if len(raw_imp) >= 12:
                title_tags = list(preset_cfg.get("title_hashtags") or (script_pkg["hashtags"][:2] + ["#Shorts"]))
                title_suffix = " ".join(title_tags).strip()
                imp_hook = _fix_spanish_orthography(re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw_imp).strip()) if not is_en else re.sub(r"(?:^|\s)#[A-Za-z0-9_]+", "", raw_imp).strip()
                imp_hook = _strip_banned_title_cliches(re.sub(r"\s+", " ", imp_hook).strip(" -–—|:"))
                if not _has_anti_club_title_frame(imp_hook, club_profile):
                    final_imp = _truncate_youtube_title_safely(imp_hook, title_tags, max_total_len=85)
                    if len(imp_hook) >= 10 and normalize_text(final_imp) != normalize_text(script_pkg["youtube_title"]):
                        old_t = script_pkg["youtube_title"]
                        script_pkg["youtube_title"] = final_imp
                        job_data_obj["youtube_title"] = final_imp
                        qa_report["applied_improved_title"] = True
                        qa_report["previous_youtube_title"] = old_t
                        applied_meta_updates.append("youtube_title")

            # 3) improved_description (2 linhas limpas + bloco único de hashtags finais!)
            raw_imp_desc = str(qa_report.get("improved_description") or "").strip()
            if len(raw_imp_desc) >= 20 or "hashtags" in applied_meta_updates:
                old_desc = script_pkg["youtube_description"]
                if len(raw_imp_desc) >= 20:
                    imp_lines = [
                        (
                            _fix_spanish_orthography(
                                re.sub(r"\s+", " ", re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", ln)).strip()
                            )
                            if not is_en
                            else re.sub(r"\s+", " ", re.sub(r"(?:^|\s)#[A-Za-z0-9_]+", "", ln)).strip()
                        )
                        for ln in raw_imp_desc.replace("\\n", "\n").splitlines()
                        if ln.strip()
                    ]
                    new_cap = "\n".join(imp_lines[:2]).strip()
                    if len(new_cap) >= 20:
                        script_pkg["tiktok_caption"] = new_cap
                        applied_meta_updates.append("youtube_description")
                new_full_desc = f"{script_pkg['tiktok_caption']}\n\n{' '.join(script_pkg['hashtags'])}".strip()
                if new_full_desc != old_desc:
                    script_pkg["youtube_description"] = new_full_desc
                    job_data_obj["youtube_description"] = new_full_desc

            # 4) improved_pinned_comment (<= 120 chars + 1 emoji, tom de torcedor para torcedor!)
            raw_imp_pin = str(qa_report.get("improved_pinned_comment") or "").strip()
            if len(raw_imp_pin) >= 12:
                pin_c = _fix_spanish_orthography(re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw_imp_pin).strip()) if not is_en else re.sub(r"(?:^|\s)#[A-Za-z0-9_]+", "", raw_imp_pin).strip()
                pin_c = re.sub(r"\s+", " ", pin_c).strip()
                m_em = re.search(r"([\U0001F300-\U0001FAFF\u2600-\u27BF]+)\s*$", pin_c)
                em_ch = m_em.group(1)[0] if m_em else "👇"
                pb = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]+", "", pin_c[: m_em.start()].strip() if m_em else pin_c).strip()
                if len(pb) > 120:
                    pb = pb[:120].rsplit(" ", 1)[0].rstrip(" ,;:-–—/") + "?"
                final_pin = f"{pb} {em_ch}".strip()
                if len(pb) >= 10 and normalize_text(final_pin) != normalize_text(script_pkg["pinned_comment"]):
                    script_pkg["pinned_comment"] = final_pin
                    job_data_obj["pinned_comment"] = final_pin
                    applied_meta_updates.append("pinned_comment")

            if applied_meta_updates:
                qa_report["applied_metadata_updates"] = applied_meta_updates
                # Regrava bloco superior do `tiktok_metadata.txt` com os metadados finais polidos pelo QA
                resumo_marker = "=== RESUMO DA PAUTA & AUDITORIA V1.0 ==="
                tail_section = meta_txt.split(resumo_marker, 1)[1] if resumo_marker in meta_txt else ""
                meta_txt = (
                    f"=== YOUTUBE TITLE (<=85 CHARS) ===\n"
                    f"{script_pkg['youtube_title']}\n\n"
                    f"=== YOUTUBE DESCRIPTION / TIKTOK CAPTION ===\n"
                    f"{script_pkg['youtube_description']}\n\n"
                    f"=== PINNED COMMENT ===\n"
                    f"{script_pkg['pinned_comment']}\n\n"
                    + (f"{resumo_marker}{tail_section}" if tail_section else "")
                )
                meta_path.write_text(meta_txt, encoding="utf-8")
                # Sincroniza também eventual linha já registrada na fila SQLite (`schedule_queue.db`)
                try:
                    from src.scheduler_queue import ScheduleQueueStore

                    q_store = ScheduleQueueStore()
                    q_store.sync_metadata_by_video_path(
                        str(out_mp4),
                        youtube_title=script_pkg["youtube_title"],
                        youtube_description=script_pkg["youtube_description"],
                        pinned_comment=script_pkg["pinned_comment"],
                    )
                except Exception:
                    pass
                _log(
                    log_cb,
                    f"[QA Multimodal] Metadados otimizados aplicados automaticamente ({', '.join(applied_meta_updates)}): '{script_pkg['youtube_title']}'.",
                )

    job_data_obj["qa_report"] = qa_report
    job_json_path.write_text(json.dumps(job_data_obj, ensure_ascii=False, indent=2), encoding="utf-8")

    # Registra tema na memória anti-repetição (`assets/cache/recent_topics_<club>.json`)
    try:
        club_slug_mem = str(club_profile.get("id") or preset_cfg.get("id") or "general")
        record_recent_topic(club_slug_mem, article, club_profile=club_profile, script_pkg=script_pkg)
    except Exception:
        pass

    if progress_cb:
        progress_cb(1.0, f"Concluído! {out_mp4.name}")

    return {
        "mp4_path": out_mp4,
        "srt_path": out_srt,
        "metadata_path": meta_path,
        "preview_grid_path": preview_grid_path,
        "work_dir": work_dir,
        "duration_sec": tl["totalDurationSec"],
        "beat_count": len(beats),
        "video_beat_count": n_vid_beats,
        "photo_beat_count": n_img_beats,
        "word_count": script_pkg["word_count"],
        "headline_banner": script_pkg["headline_banner"],
        "youtube_title": script_pkg["youtube_title"],
        "youtube_description": script_pkg["youtube_description"],
        "pinned_comment": script_pkg["pinned_comment"],
        "tiktok_caption": script_pkg["tiktok_caption"],
        "hashtags": script_pkg["hashtags"],
        "article_title": article["title"],
        "article_source": article.get("source", ""),
        "article_domain": article.get("trusted_domain", ""),
        "duplicate_images": dup_images_found,
        "duplicate_videos": dup_videos_found,
        "clips_over_24m": over_24m_clips_found,
        "opening_split_enabled": opening_split_enabled,
        "versus_enabled": versus_enabled,
        "qa_report": qa_report,
        "metadata_text": meta_txt,
        "beat_images_meta": serializable_beats_meta,
    }
