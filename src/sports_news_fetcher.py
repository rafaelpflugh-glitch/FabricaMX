"""Coletor e Scraper de Notícias Esportivas com Whitelist Estrita de Fontes Confiáveis (V1.0).

Regras V1.0:
- Whitelist obrigatória por liga:
  * Liga MX (ES-MX): espn.com.mx, espndeportes.espn.com, mediotiempo.com, record.com.mx,
    clarosports.com, mexico.as.com, tudn.com (somente texto editorial), foxsports.com.mx (somente texto).
  * NBA / NFL (EN-US): espn.com, cbssports.com, sports.yahoo.com, nba.com, nfl.com,
    bleacherreport.com, si.com.
- Bloqueia sites de fofoca, blogs clickbait, páginas de vídeo/ao vivo e matérias sem corpo legível (`full_text < 350` chars).
- Prioriza matérias das últimas 48h com fatos concretos (nomes, valores, jogos, bastidores reais).
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import sqlite3
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

import feedparser
import requests
from bs4 import BeautifulSoup

from src import BASE_DIR, normalize_text, slugify
from src.club_profiles import get_league_trusted_domains
from src.llm_client import generate_text_llm, load_gemini_api_key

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

LogCallback = Callable[[str], None]

MIN_FULL_TEXT_CHARS = 350

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-MX,es;q=0.9,en-US;q=0.8,en;q=0.7",
}

TIER1_LIGAMX_DOMAINS: tuple[str, ...] = (
    "tudn.com",
    "espn.com.mx",
    "espndeportes.espn.com",
    "mediotiempo.com",
    "record.com.mx",
    "clarosports.com",
    "mexico.as.com",
    "foxsports.com.mx",
    "tvazteca.com",
)

TIER2_LIGAMX_DOMAINS: tuple[str, ...] = (
    "vamoscruzazul.bolavip.com",
    "bolavip.com/mx",
    "365scores.com",
    "soyfutbol.com",
)

WHITELIST_LIGAMX: tuple[str, ...] = TIER1_LIGAMX_DOMAINS + TIER2_LIGAMX_DOMAINS

BLOCKED_CLICKBAIT_DOMAINS: tuple[str, ...] = (
    "elfutbolero.com.mx",
    "nacionfutbol.com.mx",
    "elfutbolero.com",
    "nacionfutbol.com",
)

WHITELIST_US_PRO: tuple[str, ...] = (
    "espn.com",
    "cbssports.com",
    "sports.yahoo.com",
    "nba.com",
    "nfl.com",
    "bleacherreport.com",
    "si.com",
)

SOURCE_DISPLAY_NAMES: dict[str, str] = {
    "espn.com.mx": "ESPN México",
    "espndeportes.espn.com": "ESPN Deportes",
    "mediotiempo.com": "Mediotiempo",
    "record.com.mx": "Récord",
    "clarosports.com": "Claro Sports",
    "mexico.as.com": "AS México",
    "tudn.com": "TUDN (Texto)",
    "foxsports.com.mx": "Fox Sports MX (Texto)",
    "tvazteca.com": "TV Azteca",
    "vamoscruzazul.bolavip.com": "Vamos Azul",
    "bolavip.com/mx": "Bolavip MX",
    "bolavip.com": "Bolavip MX",
    "365scores.com": "365Scores",
    "soyfutbol.com": "Soy Fútbol",
    "espn.com": "ESPN",
    "cbssports.com": "CBS Sports",
    "sports.yahoo.com": "Yahoo Sports",
    "nba.com": "NBA.com",
    "nfl.com": "NFL.com",
    "bleacherreport.com": "Bleacher Report",
    "si.com": "Sports Illustrated",
}

RECENT_TOPICS_CACHE_DIR = BASE_DIR / "assets" / "cache"
RECENT_TOPICS_MAX_AGE_DAYS = 7
RECENT_DEDUP_WINDOW_DAYS = 5
SPORTS_OUTPUT_DIR = BASE_DIR / "output" / "sports_viral"
SCHEDULE_QUEUE_DB = BASE_DIR / "assets" / "cache" / "schedule_queue.db"

OFFICIAL_TWIST_TOKENS: tuple[str, ...] = (
    "oficial",
    "confirmado",
    "confirma",
    "firmo",
    "anunciado",
    "anuncia",
    "presentado",
    "fichado",
    "official",
    "confirmed",
    "signed",
    "announced",
)

# Cargos/dirigentes/técnicos fixos que aparecem em muitas pautas distintas do mesmo clube
# (não devem gerar falso-positivo sozinhos sem entidade/tema secundário em comum)
GENERIC_STAFF_ENTITIES: set[str] = {
    "joel huiqui",
    "nicolas larcamon",
    "martin anselmi",
    "vicente sanchez",
    "ivan alonso",
    "victor velazquez",
    "santiago banos",
    "emilio azcarraga",
    "andre jardine",
    "amaury vergara",
    "gabriel milito",
    "gerardo espinoza",
    "efrain juarez",
    "rob pelinka",
    "jj redick",
    "jeanie buss",
    "jerry jones",
}

GENERIC_STAFF_TOKENS: set[str] = {
    tok
    for name in GENERIC_STAFF_ENTITIES
    for tok in name.split()
    if len(tok) >= 4
}

SOCIAL_SIGNAL_PATTERNS: tuple[str, ...] = (
    "en x",
    "en twitter",
    "en redes",
    "redes sociales",
    "publico",
    "rompio el silencio",
    "revelo en",
    "aseguro en",
    "confirmo en",
    "reporta",
    "segun reporta",
    "de acuerdo con",
    "mensaje en",
    "posteo",
    "posted on x",
    "on social media",
    "per sources",
    "according to",
)

COLD_UTILITY_PENALTY_TOKENS: tuple[str, ...] = (
    "calendario",
    "donde ver",
    "horario",
    "horarios",
    "transmision",
    "boletos",
    "fechas",
    "que canal",
    "a que hora",
    "alineacion probable",
    "posible alineacion",
    "pronostico",
    "momios",
    "apuestas",
    "minuto a minuto",
    "en vivo",
    "how to watch",
    "where to watch",
    "tv schedule",
    "tickets",
)

HOT_VIRAL_TRIGGERS_V2: tuple[str, ...] = (
    "fichaje",
    "fichajes",
    "refuerzo",
    "refuerzos",
    "salida",
    "baja",
    "bajas",
    "venta",
    "oferta",
    "millones",
    "lesion",
    "lesionado",
    "polemica",
    "rechazo",
    "rechaza",
    "confirmado",
    "confirma",
    "oficial",
    "clasico",
    "bomba",
    "bombazo",
    "traicion",
    "escandalo",
    "crisis",
    "vestidor",
    "despedido",
    "renuncia",
    "rompio el silencio",
    "europa",
    "trade",
    "blockbuster",
    "fired",
    "suspended",
    "contract",
    "injury",
    "drama",
)

# Padrões de URL que indicam vídeo de TV, galeria ou minuto-a-minuto (não texto editorial!)
NON_EDITORIAL_URL_PATHS = (
    "/video/",
    "/videos/",
    "/watch/",
    "/en-vivo/",
    "/live/",
    "/galeria/",
    "/fotogaleria/",
    "/podcast/",
    "/podcasts/",
    "/programas/",
    "/minuto-a-minuto/",
    "/momios/",
    "/apuestas/",
    "/horarios/",
)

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
    "boletos",
    "precio de boletos",
    "resumen y goles",
    "video:",
    "mira el video",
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
    "revolucion",
    "crisis",
    "vestidor",
    "aficion",
    "clasico",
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

CONCRETE_FACT_RE = re.compile(
    r"(\$\s?\d+|\d+\s?(?:millones|million|años|years|goles|goals|partidos|games|títulos|titles|jornada|puntos|points))",
    re.IGNORECASE,
)

JUNK_PARAGRAPH_TOKENS = (
    "cookies",
    "suscríbete",
    "suscribete",
    "derechos reservados",
    "newsletter",
    "privacy policy",
    "política de privacidad",
    "politica de privacidad",
    "all rights reserved",
    "términos y condiciones",
    "terminos y condiciones",
    "te puede interesar",
    "también te puede interesar",
    "tambien te puede interesar",
    "síguenos en",
    "siguenos en",
    "descarga la app",
    "sign up for",
)


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _clean_host(url_or_domain: str) -> str:
    raw = (url_or_domain or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        host = urlparse(raw).netloc.lower()
    else:
        host = raw.split("/")[0].lower()
    if host.startswith("www."):
        host = host[4:]
    return host.split(":")[0].strip()


def is_clickbait_domain(url_or_domain: str) -> bool:
    host = _clean_host(url_or_domain)
    if not host:
        return False
    return any(host == bd or host.endswith("." + bd) for bd in BLOCKED_CLICKBAIT_DOMAINS)


def get_source_tier(domain: str) -> int:
    """Retorna Tier 1 (fontes principais) ou Tier 2 (portais secundários com peso menor)."""
    raw = (domain or "").strip().lower()
    host = _clean_host(raw)
    if not host:
        return 2
    for t2 in TIER2_LIGAMX_DOMAINS:
        t2_host = _clean_host(t2)
        if raw == t2 or host == t2_host or host.endswith("." + t2_host):
            return 2
    return 1


def match_whitelisted_domain(url_or_domain: str, allowed_domains: list[str] | tuple[str, ...]) -> str:
    """
    Retorna o domínio da whitelist que corresponde ao host (suportando também entradas com prefixo
    de caminho como `bolavip.com/mx`), bloqueando sempre domínios caça-clique conhecidos.
    """
    raw = (url_or_domain or "").strip().lower()
    host = _clean_host(raw)
    if not host or is_clickbait_domain(host):
        return ""
    parsed_path = urlparse(raw).path.lower() if "://" in raw else (("/" + raw.split("/", 1)[1]) if "/" in raw else "")
    for dom in allowed_domains:
        dom_low = str(dom or "").strip().lower().removeprefix("www.")
        if not dom_low:
            continue
        if "/" in dom_low:
            d_host, d_path = dom_low.split("/", 1)
            d_prefix = "/" + d_path.strip("/")
            if host == d_host or host.endswith("." + d_host):
                # Aceita quando a URL tem o prefixo `/mx` OU quando recebemos apenas o host do source_href do Google News
                if not parsed_path or parsed_path == "/" or parsed_path == d_prefix or parsed_path.startswith(d_prefix + "/"):
                    return dom_low
        else:
            d = _clean_host(dom_low)
            if d and (host == d or host.endswith("." + d)):
                return d
    return ""


def get_source_display_name(domain: str, fallback: str = "") -> str:
    raw = (domain or "").strip().lower().removeprefix("www.")
    if raw in SOURCE_DISPLAY_NAMES:
        return SOURCE_DISPLAY_NAMES[raw]
    d = _clean_host(raw)
    if d in SOURCE_DISPLAY_NAMES:
        return SOURCE_DISPLAY_NAMES[d]
    for k, v in SOURCE_DISPLAY_NAMES.items():
        if d.endswith("." + k):
            return v
    return fallback.strip() or d or "Fonte Esportiva"


def is_non_editorial_url(url: str) -> bool:
    low = (url or "").lower()
    return any(tok in low for tok in NON_EDITORIAL_URL_PATHS)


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


MAX_FALLBACK_DATE_DIFF_HOURS = 48.0
MAX_ARTICLE_AGE_DAYS = 5

_ARCHIVAL_TOURNAMENT_YEAR_RE = re.compile(
    r"\b(?:clausura|apertura|guard1anes|bicentenario|temporada|torneo|jornada\s+\d+\s+del?\s+(?:clausura|apertura))\s*[-_/]?\s*(201\d|202[0-4])\b",
    re.IGNORECASE,
)
_ARCHIVAL_URL_DATE_RE = re.compile(
    r"/(201\d|202[0-4])[-/](0[1-9]|1[0-2])(?:[-/](0[1-9]|[12]\d|3[01]))?(?:/|-|$)",
    re.IGNORECASE,
)
_ARCHIVAL_OLD_YEAR_RE = re.compile(r"(?:^|[^0-9])(201\d|202[0-4])(?:[^0-9]|$)")
_CURRENT_ERA_YEAR_RE = re.compile(r"(?:^|[^0-9])(2026|2027|2028)(?:[^0-9]|$)")


def is_archival_historical_article(title: str, url: str = "", summary: str = "") -> bool:
    """
    Bloqueia matérias de arquivo histórico (ex.: 'Edgar Andrade, en Veracruz-Cruz Azul de la jornada 12 del Clausura 2017'
    que portais como TUDN reindexam com timestamp recente):
    - Rejeita URL com data de publicação em 2010..2024 (`/2017/04/02/...`);
    - Rejeita título ou slug/URL que mencione torneio antigo (`Clausura 2010..2024`, `Apertura 2010..2024`)
      ou ano `2010..2024` sem referência a `2026`/`2027` como pauta atual;
    - Rejeita subtítulo/resumo que cite torneio/ano antigo sem referência a `2026`/`2027` no título/resumo.
    """
    t_norm = normalize_text(title or "")
    u_raw = str(url or "").strip().lower()
    u_norm = normalize_text(re.sub(r"[-_/]+", " ", urlparse(u_raw).path)) if u_raw else ""
    s_norm = normalize_text(summary or "")

    # 1) Data antiga explícita no caminho da URL (`/2017/04/...`) -> arquivo histórico garantido!
    if u_raw and _ARCHIVAL_URL_DATE_RE.search(u_raw):
        return True

    # 2) Torneio antigo (`Clausura 2017`, `Apertura 2019`, etc.) no título ou slug da URL
    has_current_in_title = bool(_CURRENT_ERA_YEAR_RE.search(f"{t_norm} {u_norm}"))
    if _ARCHIVAL_TOURNAMENT_YEAR_RE.search(t_norm) or _ARCHIVAL_TOURNAMENT_YEAR_RE.search(u_norm):
        if not has_current_in_title:
            return True

    # 3) Ano antigo isolado `2010..2024` no título ou slug da URL sem referência a `2026`/`2027`
    if (_ARCHIVAL_OLD_YEAR_RE.search(t_norm) or _ARCHIVAL_OLD_YEAR_RE.search(u_norm)) and not has_current_in_title:
        return True

    # 4) Subtítulo/resumo mencionando torneio antigo sem âncora atual `2026`/`2027`
    if s_norm and _ARCHIVAL_TOURNAMENT_YEAR_RE.search(s_norm) and not _CURRENT_ERA_YEAR_RE.search(f"{t_norm} {s_norm}"):
        return True

    return False


def _extract_article_pub_ts(html_text: str, url: str) -> float:
    """
    Extrai o timestamp REAL de publicação de uma página HTML priorizando ESTRITAMENTE
    `datePublished` / `article:published_time` no JSON-LD e meta tags (NUNCA `dateModified`
    ou timestamp de reindexação!), evitando que matérias de arquivo (ex.: TUDN 2017) passem por recentes.
    """
    soup = BeautifulSoup(html_text, "html.parser")
    primary_candidates: list[str] = []
    secondary_candidates: list[str] = []

    # Prioridade 1A: Meta tags estritas de publicação original (ignora modified_time e meta name="date" genérica!)
    for attrs in (
        {"property": "article:published_time"},
        {"name": "article:published_time"},
        {"property": "og:published_time"},
        {"itemprop": "datePublished"},
    ):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            primary_candidates.append(str(tag["content"]).strip())

    # Prioridade 1B: JSON-LD `datePublished` / `dateCreated` (estruturado + regex, nunca `dateModified`!)
    def _walk_ld_dates(obj: Any) -> None:
        if isinstance(obj, dict):
            for k in ("datePublished", "dateCreated", "uploadDate"):
                v = obj.get(k)
                if isinstance(v, str) and len(v.strip()) >= 8:
                    primary_candidates.append(v.strip())
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    _walk_ld_dates(v)
        elif isinstance(obj, list):
            for it in obj:
                _walk_ld_dates(it)

    for script_tag in soup.find_all("script", attrs={"type": "application/ld+json"})[:8]:
        raw_ld = (script_tag.string or "").strip()
        if not raw_ld:
            continue
        try:
            _walk_ld_dates(json.loads(raw_ld))
        except Exception:
            for m in re.finditer(r'"(?:datePublished|dateCreated)"\s*:\s*"([^"]{8,40})"', raw_ld):
                primary_candidates.append(m.group(1).strip())

    for dc in primary_candidates:
        ts = _parse_date_ts(dc)
        if ts > 0:
            return ts

    # Prioridade 2: Data explícita na URL (ex: /2017/04/02/ ou /2026/12/22/ ou -20261222222635...)
    m_slash = re.search(r"/(20\d{2})[-/](0[1-9]|1[0-2])[-/](0[1-9]|[12]\d|3[01])(?:/|-|$)", url)
    if m_slash:
        try:
            dt = datetime(int(m_slash.group(1)), int(m_slash.group(2)), int(m_slash.group(3)), 12, 0, tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            pass
    m_compact = re.search(r"(?:^|[-_/])(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{4,12}(?:$|[^0-9])", url)
    if m_compact:
        try:
            dt = datetime(int(m_compact.group(1)), int(m_compact.group(2)), int(m_compact.group(3)), 12, 0, tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            pass

    # Prioridade 3 (fallback): meta tags secundárias e `<time datetime>` (somente se não tiver classe/texto de atualização)
    for attrs in ({"name": "publish-date"}, {"name": "pubdate"}, {"name": "DC.date.issued"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            secondary_candidates.append(str(tag["content"]).strip())
    for time_tag in soup.find_all("time")[:4]:
        cls_s = " ".join(time_tag.get("class") or []).lower()
        if "modif" in cls_s or "updat" in cls_s:
            continue
        dt_val = time_tag.get("datetime")
        if dt_val:
            secondary_candidates.append(str(dt_val).strip())

    for dc in secondary_candidates:
        ts = _parse_date_ts(dc)
        if ts > 0:
            return ts

    return 0.0


def _is_date_coherent(headline_ts: float, recovered_ts: float, max_diff_hours: float = MAX_FALLBACK_DATE_DIFF_HOURS) -> bool:
    """Confirma diferença <= 48h entre a data da manchete e a data real da matéria recuperada."""
    if headline_ts <= 0:
        return True
    if recovered_ts <= 0:
        # Sem data legível na página recuperada: rejeita no fallback de manchete recente para não misturar matéria antiga!
        return False
    return abs(recovered_ts - headline_ts) <= max_diff_hours * 3600.0


def _title_overlap_ok(headline: str, html_text: str) -> bool:
    """Garante que a página recuperada realmente trata da mesma manchete (>= 2 tokens relevantes em comum)."""
    stop = {
        "para", "como", "sobre", "tras", "ante", "este", "esta", "estos", "estas",
        "pero", "desde", "hasta", "entre", "contra", "todo", "toda", "todos", "todas",
        "with", "from", "that", "this", "have", "will", "about", "after", "over",
        "club", "america", "aguilas", "liga", "futbol", "lakers", "cowboys", "news",
    }
    h_toks = [t for t in re.findall(r"[a-z0-9]+", normalize_text(headline)) if len(t) >= 4 and t not in stop]
    if len(h_toks) < 2:
        return True
    soup = BeautifulSoup(html_text, "html.parser")
    page_head = ""
    if soup.title and soup.title.string:
        page_head += " " + soup.title.string
    h1 = soup.find("h1")
    if h1:
        page_head += " " + h1.get_text(" ", strip=True)
    p_norm = normalize_text(page_head)
    if not p_norm:
        return True
    hits = sum(1 for tok in set(h_toks) if tok in p_norm)
    return hits >= min(2, len(set(h_toks)))


_ARTICLE_IMG_SKIP_TOKENS = (
    "favicon",
    "sprite",
    "avatar",
    "1x1",
    "pixel.gif",
    "blank.",
    ".svg",
    "-logo.",
    "/logo.",
    "/logos/",
    "vca-logo",
    "square_s/",
    "standard_xs/",
    "icon-",
    "/icons/",
)


def _is_usable_article_img_url(url: str, is_blocked_img_fn: Callable[[str], bool] | None = None) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith("http"):
        return False
    if any(sk in low for sk in _ARTICLE_IMG_SKIP_TOKENS):
        return False
    # Para imagens editoriais da própria matéria, bloqueia somente domínios stock/UI óbvios,
    # sem descartar fotos legítimas de portais como Bolavip/Vamos Azul (Vision fará a auditoria visual real!).
    if any(dom in low for dom in ("shutterstock.", "gettyimages.", "alamy.", "istockphoto.", "123rf.", "dreamstime.", "depositphotos.", "vecteezy.", "ytimg.com")):
        return False
    if is_blocked_img_fn is not None:
        # Se `is_blocked_img_fn` bloquear por motivo real (ex.: infografia/logo/meme), respeita,
        # mas permite `og:image` / `<picture>` editoriais de portais confiáveis se não for logo/icone/infografia.
        if any(bad in low for bad in ("infografia", "meme", "collage", "flyer", "cartel", "logo", "escudo")):
            return False
    return True


def _pick_best_srcset_url(srcset_raw: str, base_url: str) -> str:
    """Seleciona a URL de maior resolução de um atributo `srcset` (ex.: `<picture><source srcset>`)."""
    if not srcset_raw:
        return ""
    best_url = ""
    best_w = -1
    for part in str(srcset_raw).split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        u = urljoin(base_url, tokens[0].strip())
        if not u.startswith("http"):
            continue
        w_score = 0
        if len(tokens) >= 2:
            m_w = re.match(r"(\d+)(w|x)$", tokens[1].strip().lower())
            if m_w:
                w_score = int(m_w.group(1)) * (1000 if m_w.group(2) == "x" else 1)
        # Prefere variantes `_xl` / `original` quando não há largura explícita
        ul = u.lower()
        if w_score == 0:
            if "/original/" in ul or "_xl/" in ul:
                w_score = 1600
            elif "_l/" in ul or "_m/" in ul:
                w_score = 900
            else:
                w_score = 500
        if w_score > best_w:
            best_w = w_score
            best_url = u
    return best_url


def _extract_jsonld_image_urls(soup: BeautifulSoup, final_url: str) -> list[str]:
    """Extrai URLs de `image` / `thumbnailUrl` do artigo principal em JSON-LD (ignorando `author` e `publisher`!)."""
    found: list[str] = []

    def _walk(obj: Any, parent_key: str = "") -> None:
        if parent_key.lower() in ("author", "publisher", "creator", "organization", "person"):
            return
        if isinstance(obj, dict):
            otype = str(obj.get("@type") or "").lower()
            if otype in ("person", "organization"):
                return
            for k in ("image", "thumbnailUrl"):
                val = obj.get(k)
                if isinstance(val, str) and val.strip().startswith("http"):
                    found.append(val.strip())
                elif isinstance(val, dict):
                    u = str(val.get("url") or val.get("contentUrl") or "").strip()
                    if u.startswith("http"):
                        found.append(u)
                elif isinstance(val, list):
                    for item in val:
                        if isinstance(item, str) and item.strip().startswith("http"):
                            found.append(item.strip())
                        elif isinstance(item, dict):
                            u = str(item.get("url") or item.get("contentUrl") or "").strip()
                            if u.startswith("http"):
                                found.append(u)
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    _walk(v, parent_key=str(k))
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, parent_key=parent_key)

    for script_tag in soup.find_all("script", attrs={"type": "application/ld+json"})[:8]:
        raw_ld = (script_tag.string or "").strip()
        if not raw_ld or ("image" not in raw_ld and "thumbnailUrl" not in raw_ld):
            continue
        try:
            parsed = json.loads(raw_ld)
            _walk(parsed)
        except Exception:
            continue
    return found


_RELATED_OR_CHROME_TOKENS = (
    "related", "recommended", "most-read", "most_read", "mostread", "mas-leidas", "mas_leidas",
    "te-puede-interesar", "sidebar", "widget", "carousel", "scrollbar-hide", "card",
    "newsletter", "author", "byline", "footer", "menu", "promo", "teaser", "trending",
    "outbrain", "taboola", "recirculation", "more-news", "more_news", "ultimas",
)


def _is_inside_non_article_chrome(tag: Any) -> bool:
    """
    Rejeita estritamente imagens dentro de `<aside>`, `<footer>`, `<nav>`, blocos de notícias relacionadas/sidebar
    ou envolvidas por `<a href>` que aponte para outra notícia (evitando `garcia.webp`, `caute.webp`, `kemonito`, etc.)!
    """
    if tag is None:
        return True
    # 1) Se estiver dentro de `<a href>` apontando para outra página/notícia (não link direto de imagem), REJEITA!
    anc_a = tag.find_parent("a")
    if anc_a is not None and anc_a.get("href"):
        href = str(anc_a.get("href") or "").strip().lower()
        if href and not re.search(r"\.(?:jpg|jpeg|png|webp)(?:\?|$)", href):
            return True
    # 2) Se estiver dentro de `<aside>`, `<footer>`, `<nav>`, ou bloco de cards/relacionadas/sidebar/autor, REJEITA!
    for anc in tag.parents:
        aname = getattr(anc, "name", None)
        if not aname or aname in ("html", "body", "[document]"):
            break
        if aname in ("aside", "footer", "nav"):
            return True
        cls_id = " ".join(
            [
                " ".join(anc.get("class") or []),
                str(anc.get("id") or ""),
                str(anc.get("data-testid") or ""),
                str(anc.get("aria-label") or ""),
                str(anc.get("role") or ""),
            ]
        ).lower()
        if cls_id and any(tok in cls_id for tok in _RELATED_OR_CHROME_TOKENS):
            return True
    return False


def _extract_article_body_and_images(
    html_text: str,
    final_url: str,
    is_blocked_img_fn: Callable[[str], bool] | None = None,
) -> tuple[str, str, list[str]]:
    """
    Extrai corpo editorial legível (`<p>`) + `og:image` + fotos APENAS do conteúdo real da matéria
    (ignorando `<aside>`, `<footer>`, `<nav>`, blocos `related`/`card`/`scrollbar-hide` e `<img>` dentro de `<a href>`!).
    """
    soup = BeautifulSoup(html_text, "html.parser")
    og_image = ""
    images: list[str] = []
    seen_img_stems: set[str] = set()

    def _img_dedup_key(u: str) -> str:
        path_only = urlparse(u).path.lower().rstrip("/")
        fname = path_only.rsplit("/", 1)[-1] if "/" in path_only else path_only
        stem = fname.rsplit(".", 1)[0] if "." in fname else fname
        return stem or u.lower()

    def _push_img(raw_u: str, *, as_og: bool = False) -> None:
        nonlocal og_image
        cand = urljoin(final_url, str(raw_u or "").strip())
        if not cand.startswith("http"):
            return
        if as_og and not og_image and not any(sk in cand.lower() for sk in _ARTICLE_IMG_SKIP_TOKENS):
            og_image = cand
        if _is_usable_article_img_url(cand, is_blocked_img_fn=is_blocked_img_fn):
            dk = _img_dedup_key(cand)
            if cand not in images and dk not in seen_img_stems:
                seen_img_stems.add(dk)
                images.append(cand)

    # 1) Meta tags `og:image`, `og:image:secure_url`, `twitter:image`
    for prop in ("og:image", "og:image:secure_url", "twitter:image", "twitter:image:src"):
        tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if tag and tag.get("content"):
            _push_img(str(tag["content"]), as_og=True)

    # 2) JSON-LD `image` / `thumbnailUrl` do artigo (ignorando author/publisher)
    for ld_u in _extract_jsonld_image_urls(soup, final_url):
        _push_img(ld_u, as_og=not og_image)

    container = (
        soup.find("div", class_=re.compile(r"article[-_]body|story[-_]body|Article__Content|entry[-_]content|note[-_]body", re.IGNORECASE))
        or soup.find("article")
        or soup.find("main")
        or soup.body
    )

    # 3) Apenas `<picture>` / `<img>` dentro do corpo editorial real (ZERO sidebar, relacionadas ou `<a href>`!)
    pic_scopes = [container] if container else []
    art_tag = soup.find("article")
    if art_tag is not None and art_tag is not container:
        pic_scopes.append(art_tag)

    for scope in pic_scopes:
        for pic in scope.find_all("picture")[:14]:
            if _is_inside_non_article_chrome(pic):
                continue
            for src_tag in pic.find_all("source")[:4]:
                for sattr in ("srcset", "data-srcset"):
                    sv = src_tag.get(sattr)
                    if sv:
                        best_u = _pick_best_srcset_url(str(sv), final_url)
                        if best_u:
                            _push_img(best_u, as_og=not og_image)
                            break
        for img in scope.find_all("img")[:18]:
            if _is_inside_non_article_chrome(img):
                continue
            for attr in ("data-srcset", "srcset"):
                sv = img.get(attr)
                if sv:
                    best_u = _pick_best_srcset_url(str(sv), final_url)
                    if best_u:
                        _push_img(best_u, as_og=not og_image)
                        break
            for attr in ("data-src", "data-lazy-src", "data-original", "src"):
                val = img.get(attr)
                if not val:
                    continue
                _push_img(str(val), as_og=not og_image)
                break

    paras: list[str] = []
    if container:
        seen_p: set[str] = set()
        for p in container.find_all("p"):
            txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            low_t = txt.lower()
            if len(txt) < 42 or txt in seen_p:
                continue
            if any(jk in low_t for jk in JUNK_PARAGRAPH_TOKENS):
                continue
            seen_p.add(txt)
            paras.append(txt)
            if sum(len(x) for x in paras) >= 2600:
                break

    # Fallback para HTML alternativo (Mediotiempo/ESPN/Claro/AS/TUDN) quando o container estreito retorna < MIN_FULL_TEXT_CHARS
    full_text = "\n".join(paras)[:2800]
    if len(full_text) < MIN_FULL_TEXT_CHARS:
        alt_paras: list[str] = []
        seen_alt: set[str] = set()
        for p in soup.find_all("p"):
            txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            low_t = txt.lower()
            if len(txt) < 48 or txt in seen_alt:
                continue
            if any(jk in low_t for jk in JUNK_PARAGRAPH_TOKENS):
                continue
            seen_alt.add(txt)
            alt_paras.append(txt)
            if sum(len(x) for x in alt_paras) >= 2600:
                break
        alt_joined = "\n".join(alt_paras)[:2800]
        if len(alt_joined) > len(full_text):
            full_text = alt_joined

    # Fallback para JSON-LD articleBody caso o portal renderize o corpo em script ld+json
    if len(full_text) < MIN_FULL_TEXT_CHARS:
        for script_tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            raw_ld = (script_tag.string or "").strip()
            if "articleBody" not in raw_ld:
                continue
            m_body = re.search(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.)+)"', raw_ld)
            if m_body:
                try:
                    import json as _json

                    decoded = _json.loads(f'"{m_body.group(1)}"')
                    cleaned_ld = re.sub(r"\s+", " ", str(decoded)).strip()
                    if len(cleaned_ld) > len(full_text):
                        full_text = cleaned_ld[:2800]
                except Exception:
                    pass

    return full_text, og_image, images


def _get_clean_club_query_name(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
) -> str:
    """Retorna apenas o nome curto e limpo do clube (NUNCA a descrição longa de `focus`)."""
    cname = str((club_profile or {}).get("club_name") or "").strip()
    if cname:
        return cname
    pid = str(preset_cfg.get("id") or "").lower()
    fallback_map = {
        "ligamx_america": "Club América",
        "ligamx_chivas": "Chivas",
        "ligamx_cruzazul": "Cruz Azul",
        "nba_lakers": "Lakers",
        "nfl_cowboys": "Dallas Cowboys",
    }
    if pid in fallback_map:
        return fallback_map[pid]
    raw_focus = str(preset_cfg.get("focus") or "").split("(")[0].split(",")[0].strip()
    return raw_focus[:40] or "Liga MX"


def _extract_real_feed_link(link: str) -> str:
    """Desembrulha links de redirecionamento do Bing News RSS (`&url=...`) para a URL real do portal."""
    raw = (link or "").strip()
    if not raw:
        return ""
    if "bing.com/news/apiclick" in raw.lower():
        try:
            qs = parse_qs(urlparse(raw).query)
            unwrapped = (qs.get("url") or [""])[0].strip()
            if unwrapped.startswith("http"):
                return unwrapped
        except Exception:
            pass
    return raw


def _build_trusted_feeds(
    preset_cfg: dict[str, Any],
    allowed_domains: list[str],
    club_profile: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """
    Buscas 2.0: Queries limpas e curtas (ZERO cadeias gigantes de `site:` no Google News!),
    combinando Google News RSS + Bing News RSS (0.6s/query, URLs diretas) com validação de
    Tier 1 / Tier 2 e bloqueio de clickbait executados LOCALMENTE.
    """
    lang = str(preset_cfg.get("lang") or "es-MX").lower()
    is_en = lang.startswith("en")
    club = _get_clean_club_query_name(preset_cfg, club_profile=club_profile)
    club_q = quote_plus(club)
    feeds: list[tuple[str, str]] = []

    if not is_en:
        # 1) Google News RSS limpo (sem site: gigante -> validação de Tier/whitelist local via <source url>)
        feeds.append(
            (
                "GNews Geral (3d)",
                f"https://news.google.com/rss/search?q=%22{club_q}%22+when:3d&hl=es-419&gl=MX&ceid=MX:es-419",
            )
        )
        feeds.append(
            (
                "GNews Mercado (4d)",
                f"https://news.google.com/rss/search?q=%22{club_q}%22+(fichaje+OR+refuerzo+OR+salida+OR+baja+OR+lesi%C3%B3n+OR+pol%C3%A9mica)+when:4d&hl=es-419&gl=MX&ceid=MX:es-419",
            )
        )
        insiders = [
            str(x).strip()
            for x in ((club_profile or {}).get("insiders") or [])
            if str(x).strip() and not str(x).strip().startswith("@")
        ][:3]
        if insiders:
            ins_clause = "+OR+".join(f"%22{quote_plus(n)}%22" for n in insiders)
            feeds.append(
                (
                    "GNews Insiders (4d)",
                    f"https://news.google.com/rss/search?q=%22{club_q}%22+({ins_clause})+when:4d&hl=es-419&gl=MX&ceid=MX:es-419",
                )
            )

        # 2) Bing News RSS (~0.6s, URLs diretas reais, cobertura multi-portal sem depender de um único site!)
        feeds.append(("Bing Geral MX", f"https://www.bing.com/news/search?q=%22{club_q}%22&format=rss&mkt=es-MX"))
        feeds.append(
            (
                "Bing Mercado MX",
                f"https://www.bing.com/news/search?q=%22{club_q}%22+(fichaje+OR+refuerzo+OR+salida+OR+baja+OR+lesi%C3%B3n+OR+pol%C3%A9mica)&format=rss&mkt=es-MX",
            )
        )
        # Consultas individuais limpas nos principais portais Tier 1 + Tier 2 MX (Bing responde em ~0.6s cada em paralelo!)
        priority_bing_sites = [
            "espn.com.mx",
            "espndeportes.espn.com",
            "mediotiempo.com",
            "tudn.com",
            "clarosports.com",
            "mexico.as.com",
            "foxsports.com.mx",
            "record.com.mx",
            "tvazteca.com",
            "vamoscruzazul.bolavip.com",
            "bolavip.com/mx",
        ]
        for dom in priority_bing_sites:
            dom_host = _clean_host(dom)
            if any(_clean_host(d) == dom_host for d in allowed_domains):
                site_q = dom_host
                extra_q = "+mx" if dom == "bolavip.com/mx" else ""
                feeds.append(
                    (
                        f"Bing {get_source_display_name(dom)}",
                        f"https://www.bing.com/news/search?q={club_q}+site:{site_q}{extra_q}&format=rss&mkt=es-MX",
                    )
                )
        # Google News direcionado a portais Tier 1 MX sub-representados (ESPN, Mediotiempo, TUDN, Claro, AS, Fox)
        feeds.append(
            (
                "GNews Portales MX (4d)",
                f"https://news.google.com/rss/search?q=%22{club_q}%22+(ESPN+OR+Mediotiempo+OR+TUDN+OR+%22Claro+Sports%22+OR+%22AS+M%C3%A9xico%22+OR+%22Fox+Sports%22)+when:4d&hl=es-419&gl=MX&ceid=MX:es-419",
            )
        )
    else:
        # 1) Google News RSS limpo EN-US
        feeds.append(
            (
                "GNews US (3d)",
                f"https://news.google.com/rss/search?q=%22{club_q}%22+when:3d&hl=en-US&gl=US&ceid=US:en",
            )
        )
        feeds.append(
            (
                "GNews Trade/Drama (4d)",
                f"https://news.google.com/rss/search?q=%22{club_q}%22+(trade+OR+injury+OR+contract+OR+fired+OR+rumor+OR+drama)+when:4d&hl=en-US&gl=US&ceid=US:en",
            )
        )
        # 2) Bing News RSS EN-US
        feeds.append(("Bing US General", f"https://www.bing.com/news/search?q=%22{club_q}%22&format=rss&mkt=en-US"))
        feeds.append(
            (
                "Bing US Trade/Drama",
                f"https://www.bing.com/news/search?q=%22{club_q}%22+(trade+OR+injury+OR+contract+OR+drama)&format=rss&mkt=en-US",
            )
        )
        for dom in ("espn.com", "cbssports.com", "sports.yahoo.com", "bleacherreport.com", "si.com"):
            if any(_clean_host(d) == dom for d in allowed_domains):
                feeds.append(
                    (
                        f"Bing {get_source_display_name(dom)}",
                        f"https://www.bing.com/news/search?q={club_q}+site:{dom}&format=rss&mkt=en-US",
                    )
                )

    return feeds


def _build_fallback_feeds(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
) -> list[tuple[str, str]]:
    """Fallback simples e infalível sem restrição de `site:` caso as queries principais tragam < 5 itens."""
    lang = str(preset_cfg.get("lang") or "es-MX").lower()
    is_en = lang.startswith("en")
    club = _get_clean_club_query_name(preset_cfg, club_profile=club_profile)
    club_q = quote_plus(club)
    league_q = quote_plus(str(preset_cfg.get("league") or ("NBA" if is_en else "Liga MX")))
    if not is_en:
        return [
            ("Fallback GNews (5d)", f"https://news.google.com/rss/search?q=%22{club_q}%22+when:5d&hl=es-419&gl=MX&ceid=MX:es-419"),
            ("Fallback Bing Liga", f"https://www.bing.com/news/search?q={club_q}+{league_q}&format=rss&mkt=es-MX"),
        ]
    return [
        ("Fallback GNews US (5d)", f"https://news.google.com/rss/search?q=%22{club_q}%22+when:5d&hl=en-US&gl=US&ceid=US:en"),
        ("Fallback Bing US", f"https://www.bing.com/news/search?q={club_q}+{league_q}&format=rss&mkt=en-US"),
    ]


def _fetch_ddgs_whitelisted_news(
    preset_cfg: dict[str, Any],
    allowed_domains: list[str],
    club_profile: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    """
    Coleta complementar via DDGS News com queries CURTAS e LIMPAS (sem cadeias `site:`),
    aplicando whitelist Tier 1/2 e bloqueio de clickbait LOCALMENTE.
    Retorna `(itens_whitelisted, total_bruto, erros)`.
    """
    if DDGS is None:
        return [], 0, []
    club_name = _get_clean_club_query_name(preset_cfg, club_profile=club_profile)
    if not club_name:
        return [], 0, []
    lang = str(preset_cfg.get("lang") or "es-MX").lower()
    is_en = lang.startswith("en")
    region = "us-en" if is_en else "mx-es"

    queries = (
        [f'"{club_name}"', f'"{club_name}" trade OR injury OR contract OR drama']
        if is_en
        else [f'"{club_name}"', f'"{club_name}" fichaje OR refuerzo OR salida OR baja OR lesion']
    )

    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    raw_total = 0
    errors: list[str] = []

    for q in queries:
        try:
            with DDGS() as ddgs:
                res = (
                    ddgs.news(query=q, region=region, timelimit="w", max_results=16)
                    if _DDGS_NEW_API
                    else ddgs.news(keywords=q, region=region, timelimit="w", max_results=16)
                )
            items_q = list(res or [])
            raw_total += len(items_q)
            for item in items_q:
                u = str(item.get("url") or item.get("href") or "").strip()
                if not u or u in seen_urls:
                    continue
                seen_urls.add(u)
                dom = match_whitelisted_domain(u, allowed_domains)
                if not dom or is_non_editorial_url(u):
                    continue
                title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()
                if len(title) < 18:
                    continue
                pub_str = str(item.get("date") or "")
                out.append(
                    {
                        "title": title,
                        "url": u,
                        "trusted_domain": dom,
                        "source": get_source_display_name(dom, str(item.get("source") or "")),
                        "published": pub_str,
                        "published_ts": _parse_date_ts(pub_str),
                        "summary": re.sub(r"\s+", " ", str(item.get("body") or item.get("excerpt") or "")).strip()[:420],
                        "og_image": str(item.get("image") or "").strip(),
                    }
                )
        except Exception as exc:
            errors.append(f"DDGS({type(exc).__name__})")
            continue
    return out, raw_total, errors


def enrich_whitelisted_article(
    article: dict[str, Any],
    allowed_domains: list[str] | tuple[str, ...],
    is_blocked_img_fn: Callable[[str], bool] | None = None,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Raspa o texto editorial completo da matéria garantindo que:
    1. A URL final pertença estritamente à whitelist de domínios confiáveis.
    2. Páginas de vídeo/ao vivo sejam ignoradas (TUDN/Fox Sports somente texto editorial!).
    3. Caso venha de link Google News, resolva a URL direta APENAS em domínios da whitelist via DDGS.
    """
    out = dict(article)
    out.setdefault("full_text", "")
    out.setdefault("article_images", [])
    url = str(out.get("url") or "").strip()
    trusted_dom = str(out.get("trusted_domain") or "").strip()

    # Passo 1: se a URL já é direta e pertence à whitelist, raspa direto!
    direct_dom = match_whitelisted_domain(url, allowed_domains) if url else ""
    if direct_dom and not is_non_editorial_url(url):
        trusted_dom = direct_dom
        try:
            resp = requests.get(url, headers=HTTP_HEADERS, timeout=6, allow_redirects=True)
            final_dom = match_whitelisted_domain(resp.url, allowed_domains)
            if resp.status_code == 200 and len(resp.text) >= 400 and final_dom and not is_non_editorial_url(resp.url):
                ft, og, imgs = _extract_article_body_and_images(resp.text, resp.url, is_blocked_img_fn=is_blocked_img_fn)
                page_pub_ts = _extract_article_pub_ts(resp.text, resp.url)
                out["url"] = resp.url
                out["trusted_domain"] = final_dom
                out["source"] = get_source_display_name(final_dom, str(out.get("source") or ""))
                if page_pub_ts > 0:
                    out["page_published_ts"] = page_pub_ts
                    # Se a data original publicada na página (`datePublished`/`article:published_time`) for mais antiga
                    # que a data do RSS/Bing (caso clássico de reindexação de arquivo no TUDN!), usa a data REAL!
                    if float(out.get("published_ts") or 0.0) <= 0.0 or page_pub_ts < float(out.get("published_ts") or 0.0):
                        out["published_ts"] = page_pub_ts
                if ft:
                    out["full_text"] = ft
                if og and not out.get("og_image"):
                    out["og_image"] = og
                for im in imgs:
                    if im not in out["article_images"]:
                        out["article_images"].append(im)
        except Exception:
            pass

    # Passo 2: somente quando o link original era um redirect do Google News (evita 3 buscas DDGS extras em URLs diretas!)
    headline_ts = float(out.get("published_ts") or 0.0)
    is_gnews_redirect = "news.google.com" in url.lower() or not direct_dom
    if is_gnews_redirect and len(out.get("full_text") or "") < MIN_FULL_TEXT_CHARS and DDGS is not None:
        title_q = re.sub(r"\s*[-|]\s*[^-|]{2,36}$", "", str(out.get("title") or "")).strip()
        if len(title_q) >= 12:
            search_queries: list[str] = []
            if trusted_dom:
                search_queries.append(f'site:{trusted_dom} "{title_q[:90]}"')
                search_queries.append(f"site:{trusted_dom} {title_q[:90]}")
            site_all = " OR ".join(f"site:{d}" for d in allowed_domains[:5])
            search_queries.append(f"({site_all}) {title_q[:85]}")

            cand_urls: list[str] = []
            seen_u: set[str] = set()
            for sq in search_queries:
                if len(cand_urls) >= 5:
                    break
                try:
                    with DDGS() as ddgs:
                        res = (
                            ddgs.text(query=sq, timelimit="w", max_results=5)
                            if _DDGS_NEW_API
                            else ddgs.text(keywords=sq, timelimit="w", max_results=5)
                        )
                    for item in res or []:
                        u = str(item.get("href") or item.get("url") or "").strip()
                        d_ok = match_whitelisted_domain(u, allowed_domains)
                        if d_ok and not is_non_editorial_url(u) and u not in seen_u:
                            seen_u.add(u)
                            cand_urls.append(u)
                except Exception:
                    continue

            for cu in cand_urls[:5]:
                try:
                    r2 = requests.get(cu, headers=HTTP_HEADERS, timeout=10, allow_redirects=True)
                    f_dom = match_whitelisted_domain(r2.url, allowed_domains)
                    if r2.status_code != 200 or len(r2.text) < 400 or not f_dom or is_non_editorial_url(r2.url):
                        continue
                    rec_ts = _extract_article_pub_ts(r2.text, r2.url)
                    if not _is_date_coherent(headline_ts, rec_ts, max_diff_hours=MAX_FALLBACK_DATE_DIFF_HOURS):
                        if log_cb:
                            diff_h = abs(rec_ts - headline_ts) / 3600.0 if rec_ts > 0 else -1.0
                            _log(
                                log_cb,
                                f"[News] Fallback descartado por data incoerente (delta={diff_h:.1f}h > 48h): {r2.url[:72]}",
                            )
                        continue
                    if not _title_overlap_ok(title_q, r2.text):
                        continue
                    ft, og, imgs = _extract_article_body_and_images(r2.text, r2.url, is_blocked_img_fn=is_blocked_img_fn)
                    if len(ft) >= MIN_FULL_TEXT_CHARS:
                        out["url"] = r2.url
                        out["trusted_domain"] = f_dom
                        out["source"] = get_source_display_name(f_dom, str(out.get("source") or ""))
                        out["full_text"] = ft
                        out["recovered_pub_ts"] = rec_ts
                        if headline_ts > 0 and rec_ts > 0:
                            out["date_diff_hours"] = round(abs(rec_ts - headline_ts) / 3600.0, 1)
                        if og and not out.get("og_image"):
                            out["og_image"] = og
                        for im in imgs:
                            if im not in out["article_images"]:
                                out["article_images"].append(im)
                        break
                except Exception:
                    continue

    ft_len = len(out.get("full_text") or "")
    out["body_chars"] = ft_len
    out["is_verified_body"] = ft_len >= MIN_FULL_TEXT_CHARS
    if trusted_dom and not out.get("trusted_domain"):
        out["trusted_domain"] = trusted_dom
    if out.get("trusted_domain"):
        out["source"] = get_source_display_name(out["trusted_domain"], str(out.get("source") or ""))
    if log_cb and out["is_verified_body"]:
        _log(
            log_cb,
            f"[News] Fonte confiável validada: {out.get('source')} ({out.get('trusted_domain')}) • {ft_len} chars legíveis • {len(out.get('article_images') or [])} foto(s).",
        )
    return out


GENERIC_NON_CLUB_TOKENS = {
    "nba",
    "nfl",
    "liga mx",
    "ligamx",
    "futbol",
    "deportes",
    "sports",
    "trade",
    "rumor",
    "rumors",
    "drama",
    "contract",
    "injury",
    "fired",
    "blockbuster",
    "fichaje",
    "fichajes",
    "refuerzo",
    "refuerzos",
    "clasico",
    "tricampeon",
    "nfc east",
    "dallas",
    "la",
}


def _extract_strict_club_tokens(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
) -> list[str]:
    """
    Extrai SOMENTE identificadores reais do clube do preset (nome oficial, apelidos, estádio, CT,
    estrelas/dirigentes do `club_profiles.json`), excluindo termos genéricos da liga (`nba`, `nfl`,
    `liga mx`, `trade`, `rumor`, `fichaje`) para garantir que nenhuma notícia de outro time passe!
    """
    tokens: list[str] = []
    seen: set[str] = set()

    def _push(raw: str) -> None:
        nt = normalize_text(raw)
        if len(nt) < 3 or nt in GENERIC_NON_CLUB_TOKENS or nt in seen:
            return
        seen.add(nt)
        tokens.append(nt)

    if club_profile:
        _push(str(club_profile.get("club_name") or ""))
        for nk in club_profile.get("nicknames") or []:
            _push(str(nk))
        for mt in club_profile.get("match_tokens") or []:
            _push(str(mt))
        for fn in ((club_profile.get("fanbase") or {}).get("names") or []):
            _push(str(fn))
        stad = str(club_profile.get("stadium") or "").split("(")[0].split("/")[0].strip()
        if stad:
            _push(stad)
        tg = str(club_profile.get("training_ground") or "").split("(")[0].split("/")[0].strip()
        if tg:
            _push(tg)

    if not tokens:
        for k in preset_cfg.get("keywords") or []:
            _push(str(k))
    return tokens


_EX_CLUB_PREFIX_RE = re.compile(
    r"(?:^|[\s,:;(\"'])"
    r"(?:ex[-\s]?(?:figura|jugador|futbolista|tecnico|dt|estratega|estrella|campeon|capitan|"
    r"portero|delantero|defensa|mediocampista|elemento|integrante|miembro|directivo|leyenda|auxiliar|canterano)?|"
    r"former|ex)\s+(?:de\s+los\s+|de\s+la\s+|del\s+|de\s+)?$",
    re.IGNORECASE,
)


def _count_club_mentions_strict(text: str, strict_tokens: list[str], *, exclude_ex_refs: bool = False) -> int:
    """
    Conta quantas vezes os identificadores exclusivos do clube aparecem como palavra/frase inteira em `text`.
    Se `exclude_ex_refs=True`, ignora menções precedidas por 'exfigura de ...', 'exjugador de ...', 'former ...'.
    """
    if not strict_tokens:
        return 0
    norm = normalize_text(text)
    if not norm:
        return 0
    # Ordena tokens do mais longo para o mais curto para evitar contagem dupla no mesmo trecho
    ordered = sorted(strict_tokens, key=len, reverse=True)
    occupied: list[tuple[int, int]] = []
    count = 0
    for tok in ordered:
        pat = re.compile(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])")
        for m in pat.finditer(norm):
            s, e = m.start(), m.end()
            if any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied):
                continue
            if exclude_ex_refs:
                prefix = norm[max(0, s - 36) : s]
                if _EX_CLUB_PREFIX_RE.search(prefix):
                    continue
            occupied.append((s, e))
            count += 1
    return count


def _matches_club_strict(text: str, strict_tokens: list[str]) -> bool:
    """Verifica match de palavra inteira/frase de pelo menos 1 token exclusivo do clube."""
    if not strict_tokens:
        return True
    return _count_club_mentions_strict(text, strict_tokens) >= 1


def _is_club_primary_in_article(title: str, full_text: str, strict_tokens: list[str]) -> tuple[bool, int]:
    """
    Exige que o clube do preset apareça explicitamente no `full_text` (nunca só no título do RSS!):
    - Rejeita sempre quando `full_text` tem 0 menções reais ao clube (ex.: 'Pumas ficha a exfigura de Cruz Azul'
      cujo corpo nem fala de Cruz Azul).
    - Se o título só citar o clube como 'exfigura/exjugador/former', exige >= 3 menções não-'ex' no `full_text`.
    - Caso normal: exige >= 2 menções reais no `full_text`, OU 1 menção real no 1º parágrafo (primeiros 420 chars)
      combinada com menção real (não-'ex') no título.
    """
    if not strict_tokens:
        return True, 0
    body_active = _count_club_mentions_strict(full_text, strict_tokens, exclude_ex_refs=True)
    if body_active <= 0:
        return False, 0

    title_total = _count_club_mentions_strict(title, strict_tokens, exclude_ex_refs=False)
    title_active = _count_club_mentions_strict(title, strict_tokens, exclude_ex_refs=True)
    title_is_only_ex = title_total > 0 and title_active == 0

    if title_is_only_ex:
        return (body_active >= 3), body_active

    if body_active >= 2:
        return True, body_active

    # Exatamente 1 menção real no corpo: só aceita se estiver no 1º parágrafo/lead E o clube também for sujeito ativo no título
    first_para = (full_text.split("\n")[0] if full_text else "")[:420]
    lead_active = _count_club_mentions_strict(first_para, strict_tokens, exclude_ex_refs=True)
    return (lead_active >= 1 and title_active >= 1), body_active


# ==================== BUSCAS 2.0: X BRIDGES, CONVERGÊNCIA, SCORE V2, MEMÓRIA & JUIZ LLM ====================
_TOPIC_STOPWORDS = {
    # Preposições, pronomes e conectivos comuns (ES)
    "para", "como", "sobre", "tras", "ante", "este", "esta", "estos", "estas", "pero",
    "desde", "hasta", "entre", "contra", "todo", "toda", "todos", "todas", "puede", "podria",
    "seria", "quien", "donde", "cuando", "porque", "luego", "despues", "antes", "ahora",
    "nadie", "casi", "solo", "sola", "unico", "unica", "algun", "alguna", "algunos", "ningun",
    "otro", "otra", "otros", "otras", "mismo", "misma", "mucho", "mucha", "muchos", "poco",
    "siempre", "nunca", "tambien", "ademas", "aun", "aunque", "mientras", "durante", "hacia",
    "tiene", "tienen", "tuvo", "tuvieron", "tener", "hizo", "hacer", "hace", "sera", "fueron",
    "estuvo", "esta", "estan", "habia", "habra", "hubo", "sido", "siendo", "estar", "dijo",
    "diera", "daran", "darle", "dio", "sabe", "esperaba", "salvo", "evitaron", "caer", "deja",
    "dejar", "dejo", "busca", "buscan", "buscara", "buscar", "quiere", "quieren", "podra",
    "llega", "llego", "llegar", "llegaria", "vuelve", "volvio", "regresa", "regreso", "sigue",
    "seguira", "seguiria", "mantener", "mejor", "peor", "gran", "grande", "grandes", "nuevo",
    "nueva", "nuevos", "nuevas", "primer", "primera", "segundo", "segunda", "tercer", "ultimo",
    "ultima", "ultimos", "ultimas", "pasado", "proximo", "proxima", "actual", "reciente",
    # Termos genéricos do esporte / torneios / anos (nunca devem gerar falso positivo em Já coberto!)
    "club", "liga", "ligamx", "futbol", "mexico", "mexicano", "mexicana", "torneo", "clausura",
    "apertura", "temporada", "jornada", "partido", "partidos", "duelo", "juego", "juegos",
    "equipo", "equipos", "plantel", "plantilla", "jugador", "jugadores", "futbolista", "tecnico",
    "entrenador", "directiva", "directivo", "aficion", "hinchada", "grada", "estadio", "cancha",
    "campeon", "campeonato", "bicampeon", "bicampeonato", "tricampeon", "titulo", "titulos",
    "palmares", "rival", "rivales", "historia", "momento", "futuro", "presente", "carrera",
    "ano", "anos", "anio", "anios", "meses", "dias", "semana", "semanas", "veces", "hora",
    "noticia", "noticias", "ultima", "segun", "asegura", "aseguran", "revela", "revelan",
    "confirma", "confirman", "reporta", "reportan", "verdad", "verdadera", "razon", "razones",
    "cruz", "azul", "maquina", "celeste", "celestes", "noria", "cementeros", "sangre",
    "america", "aguilas", "azulcrema", "azulcremas", "coapa", "chivas", "rebano", "guadalajara",
    # Comuns EN
    "with", "from", "that", "this", "have", "will", "about", "after", "over", "into", "their",
    "there", "would", "could", "should", "been", "being", "they", "them", "what", "when",
    "where", "which", "while", "only", "just", "more", "most", "some", "many", "very", "much",
    "team", "player", "players", "coach", "game", "games", "season", "news", "report", "sources",
    "nba", "nfl", "lakers", "cowboys", "year", "years", "first", "last", "next", "best",
}

_YEAR_TOKEN_RE = re.compile(r"^(?:19|20)\d{2}$")


def _build_club_stop_parts(club_tokens: list[str] | None) -> set[str]:
    club_parts: set[str] = set()
    for ct in club_tokens or []:
        for p in re.findall(r"[a-z0-9]+", normalize_text(ct)):
            if len(p) >= 3:
                club_parts.add(p)
    return club_parts


def _filter_distinctive_topic_tokens(
    raw_tokens: list[str] | set[str],
    club_tokens: list[str] | None = None,
) -> set[str]:
    """Filtra stop-words do próprio clube, técnicos/dirigentes fixos (ex.: Joel Huiqui), anos (`2024`–`2035`) e palavras vazias."""
    club_parts = _build_club_stop_parts(club_tokens) | GENERIC_STAFF_TOKENS
    out: set[str] = set()
    for raw in raw_tokens or []:
        tok = normalize_text(str(raw or "")).strip()
        if len(tok) < 4 or tok.isdigit() or _YEAR_TOKEN_RE.match(tok):
            continue
        if tok in _TOPIC_STOPWORDS or tok in club_parts:
            continue
        out.add(tok)
    return out


def _extract_topic_tokens(
    title: str,
    body: str = "",
    club_tokens: list[str] | None = None,
) -> set[str]:
    """Extrai assinatura de entidades/termos distintivos (excluindo nome do clube, técnicos/dirigentes, anos e stopwords)."""
    club_parts = _build_club_stop_parts(club_tokens) | GENERIC_STAFF_TOKENS
    # Foca no título + lead (primeiros 360 chars) para não contaminar com menções genéricas de fim de matéria
    text = f"{title} {(body or '')[:360]}"
    tokens: set[str] = set()
    for tok in re.findall(r"[a-z0-9]+", normalize_text(text)):
        if len(tok) < 4 or tok.isdigit() or _YEAR_TOKEN_RE.match(tok):
            continue
        if tok in _TOPIC_STOPWORDS or tok in club_parts:
            continue
        tokens.add(tok)
    return tokens


def _extract_club_rival_tokens(club_profile: dict[str, Any] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for rv in (club_profile or {}).get("rivals") or []:
        base = str(rv).split("(")[0].strip()
        for part in re.split(r"\s*[&,/]\s*", base):
            nt = normalize_text(part)
            if len(nt) >= 4 and nt not in seen:
                seen.add(nt)
                out.append(nt)
            for w in nt.split():
                if len(w) >= 5 and w not in {"club", "unam", "guadalajara", "boston", "angeles", "dallas", "york", "francisco"} and w not in seen:
                    seen.add(w)
                    out.append(w)
    return out


def _fetch_optional_x_bridge_topics(
    club_profile: dict[str, Any] | None,
    timeout_sec: float = 3.0,
) -> set[str]:
    """
    Suporte opcional e estritamente não bloqueante (timeout <= 3s) a pontes RSS do X (Nitter/RSSHub)
    configuradas em `club_profile['x_rss_bridges']`. Extrai termos quentes das últimas 12h; se falhar,
    ignora silenciosamente sem atrasar a coleta.
    """
    bridges = [str(u).strip() for u in ((club_profile or {}).get("x_rss_bridges") or []) if str(u).strip().startswith("http")]
    if not bridges:
        return set()
    now_ts = datetime.now(timezone.utc).timestamp()
    hot_tokens: set[str] = set()

    def _pull(url: str) -> set[str]:
        toks: set[str] = set()
        try:
            r = requests.get(url, headers=HTTP_HEADERS, timeout=min(3.0, float(timeout_sec)))
            if r.status_code != 200 or len(r.content) < 80:
                return toks
            parsed = feedparser.parse(r.content)
            for ent in (parsed.entries or [])[:12]:
                pts = _parse_date_ts(str(ent.get("published") or ent.get("updated") or ""))
                if pts > 0 and (now_ts - pts) > 12 * 3600:
                    continue
                txt = _clean_html(f"{ent.get('title') or ''} {ent.get('summary') or ''}")
                toks.update(_extract_topic_tokens(txt))
        except Exception:
            return toks
        return toks

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(bridges))) as ex:
            futs = [ex.submit(_pull, u) for u in bridges[:4]]
            for fut in concurrent.futures.as_completed(futs, timeout=min(3.5, float(timeout_sec) + 0.5)):
                try:
                    hot_tokens.update(fut.result())
                except Exception:
                    continue
    except Exception:
        pass
    return hot_tokens


def _recent_topics_path(club_slug: str) -> Path:
    safe = slugify(club_slug or "general", 36) or "general"
    return RECENT_TOPICS_CACHE_DIR / f"recent_topics_{safe}.json"


_PROPER_NAME_RE = re.compile(
    r"\b([A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,}(?:\s+(?:de|del|la|da|dos|van|von))?\s+[A-ZÁÉÍÓÚÜÑ][a-záéíóúüñ]{2,})\b"
)

_NON_ENTITY_PROPER_PHRASES = {
    "liga mx", "clausura", "apertura", "copa mx", "copa oro", "copa america", "concacaf champions",
    "champions cup", "estadio azteca", "ciudad deportes", "estadio olimpico", "la noria",
    "la maquina", "sangre azul", "club america", "cruz azul", "chivas guadalajara", "pumas unam",
    "futbol mexicano", "seleccion mexicana", "espn mexico", "fox sports", "claro sports",
    "tv azteca", "vamos azul", "soy futbol", "los angeles", "dallas cowboys", "la lakers",
    "crypto arena", "estados unidos", "primera division", "segunda division", "nuevo leon",
}

_NON_ENTITY_NOISE_WORDS = {
    "final", "semifinal", "cuartos", "octavos", "liguilla", "futbol", "deportes", "torneo",
    "liga", "clausura", "apertura", "directivo", "directiva", "canterano", "equipo", "estadio",
    "partido", "jornada", "campeon", "bicampeon", "tricampeon", "titulo", "titulos", "noticias",
    "espectador", "manana", "tarde", "noche", "diciembre", "enero", "febrero", "marzo", "abril",
    "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "lunes", "martes",
    "miercoles", "jueves", "viernes", "sabado", "domingo", "mexico", "argentina", "brasil",
    "colombia", "uruguay", "espana", "europa", "mundial", "concacaf", "fifa", "mercado",
    "fichajes", "refuerzos", "temporada", "plantilla", "vestidor", "aficion", "historia",
    "universidad", "atletico", "rayados", "pumas", "chivas", "america", "toluca", "tigres",
}


def _extract_named_entities(
    title: str,
    body: str = "",
    explicit_entities: list[str] | None = None,
    club_tokens: list[str] | None = None,
) -> list[str]:
    """
    Extrai entidades-chave REAIS (jogadores/técnicos/clubes-alvo):
    - Prioriza `explicit_entities` (`entityResolution` / `subject_name`) e nomes próprios do TÍTULO.
    - Bloqueia frases genéricas de torneio/calendário/mídia ('final del clausura', 'manana del futbol', etc.).
    """
    club_norms = {normalize_text(ct) for ct in (club_tokens or []) if ct}
    found: list[str] = []
    seen: set[str] = set()

    def _add(raw_name: str, *, strict_filter: bool = True) -> None:
        clean = re.sub(r"\s+", " ", str(raw_name or "")).strip(" ,.;:!?\"'()")
        norm = normalize_text(clean)
        if len(norm) < 5 or norm in seen or norm in club_norms or norm in _NON_ENTITY_PROPER_PHRASES:
            return
        parts = [p for p in norm.split() if len(p) >= 3]
        if not parts:
            return
        if all(any(p in cn for cn in club_norms) for p in parts):
            return
        if strict_filter and any(p in _NON_ENTITY_NOISE_WORDS for p in parts):
            return
        seen.add(norm)
        found.append(norm)

    for e in explicit_entities or []:
        _add(e, strict_filter=False)
    # Extrai nomes próprios do TÍTULO (e primeiras 180 chars do lead apenas quando não há explicit_entities)
    scan_txt = title if explicit_entities else f"{title}. {(body or '')[:220]}"
    for m in _PROPER_NAME_RE.finditer(scan_txt):
        _add(m.group(1), strict_filter=True)
    return found[:10]


def _normalize_club_key(raw: str) -> str:
    s = re.sub(r"[^a-z0-9]", "", normalize_text(raw))
    aliases = {
        "ligamxcruzazul": "cruzazul",
        "cruzazul": "cruzazul",
        "ligamxamerica": "clubamerica",
        "clubamerica": "clubamerica",
        "america": "clubamerica",
        "ligamxchivas": "chivas",
        "chivas": "chivas",
        "chivasdeguadalajara": "chivas",
        "nbalakers": "lalakers",
        "lalakers": "lalakers",
        "losangeleslakers": "lalakers",
        "nflcowboys": "dallascowboys",
        "dallascowboys": "dallascowboys",
    }
    return aliases.get(s, s)


def _scan_output_jobs_recent_topics(
    club_slug: str,
    max_age_days: int,
    club_tokens: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Auto-indexa jobs já existentes em `output/sports_viral/*/sports_job_data.json` dos últimos `max_age_days` dias."""
    if not SPORTS_OUTPUT_DIR.exists():
        return []
    target_key = _normalize_club_key(club_slug)
    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff = now_ts - max_age_days * 86400.0
    out: list[dict[str, Any]] = []

    for job_file in sorted(SPORTS_OUTPUT_DIR.glob("*/sports_job_data.json"), reverse=True):
        try:
            job_dir = job_file.parent
            # Ignora pastas abortadas pelo usuário ou incompletas (sem `.mp4` final concluído)
            if (job_dir / "_ABORTED").exists():
                continue
            has_final_mp4 = any(
                p.is_file() and p.stat().st_size > 50_000
                for p in job_dir.glob("*.mp4")
            )
            if not has_final_mp4:
                continue
            # Extrai timestamp pelo nome da pasta `YYYYMMDD_HHMMSS_...` (fallback: mtime)
            folder_name = job_dir.name
            m_ts = re.match(r"^(\d{8})_(\d{6})_", folder_name)
            if m_ts:
                dt_local = datetime.strptime(f"{m_ts.group(1)}_{m_ts.group(2)}", "%Y%m%d_%H%M%S")
                ts = dt_local.timestamp()
            else:
                ts = job_file.stat().st_mtime
            if ts < cutoff:
                continue

            data = json.loads(job_file.read_text(encoding="utf-8"))
            job_club = _normalize_club_key(str(data.get("clubProfile") or data.get("preset") or ""))
            if target_key and job_club and job_club != target_key:
                continue

            art = data.get("article") or {}
            script = data.get("script") or {}
            title = str(art.get("title") or data.get("youtube_title") or "").strip()
            body = str(art.get("full_text") or art.get("summary") or "")
            if not title and not body:
                continue

            explicit_ents: list[str] = []
            er = data.get("entityResolution") or {}
            if isinstance(er, dict):
                explicit_ents.extend(str(k) for k in er.keys() if k)
            for b in (script.get("beats") or []):
                if isinstance(b, dict) and str(b.get("subject_name") or "").strip():
                    explicit_ents.append(str(b["subject_name"]).strip())

            entities = _extract_named_entities(title, body, explicit_entities=explicit_ents, club_tokens=club_tokens)
            toks = sorted(_extract_topic_tokens(title, body, club_tokens=club_tokens))[:28]
            out.append(
                {
                    "title": title,
                    "title_norm": normalize_text(title),
                    "url": str(art.get("url") or "").strip().lower(),
                    "tokens": toks,
                    "subjects": entities,
                    "has_official_twist": _has_official_twist(title),
                    "timestamp": ts,
                    "source_origin": f"output:{folder_name[:32]}",
                }
            )
        except Exception:
            continue
    return out


def _scan_sqlite_queue_recent_topics(
    club_slug: str,
    max_age_days: int,
    club_tokens: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Auto-indexa itens já gerados/programados na fila SQLite (`schedule_queue.db`) do clube."""
    if not SCHEDULE_QUEUE_DB.exists():
        return []
    target_key = _normalize_club_key(club_slug)
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_days * 86400.0
    out: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(str(SCHEDULE_QUEUE_DB), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT club_profile, status, youtube_title, youtube_description, pinned_comment, created_at
                FROM queue_items
                WHERE status IN ('pronto', 'enviando', 'programado_yt', 'publicado')
                  AND youtube_title != ''
                ORDER BY created_at DESC
                LIMIT 60
                """
            ).fetchall()
        finally:
            conn.close()
        for r in rows:
            if target_key and _normalize_club_key(str(r["club_profile"] or "")) != target_key:
                continue
            ts = _parse_date_ts(str(r["created_at"] or ""))
            if ts <= 0:
                try:
                    ts = datetime.fromisoformat(str(r["created_at"])[:19]).timestamp()
                except Exception:
                    ts = datetime.now(timezone.utc).timestamp()
            if ts < cutoff:
                continue
            yt_title = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(r["youtube_title"] or "")).strip()
            yt_desc = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(r["youtube_description"] or "")).strip()
            if not yt_title:
                continue
            entities = _extract_named_entities(yt_title, yt_desc, club_tokens=club_tokens)
            toks = sorted(_extract_topic_tokens(yt_title, yt_desc, club_tokens=club_tokens))[:24]
            out.append(
                {
                    "title": yt_title,
                    "title_norm": normalize_text(yt_title),
                    "url": "",
                    "tokens": toks,
                    "subjects": entities,
                    "has_official_twist": _has_official_twist(yt_title),
                    "timestamp": ts,
                    "source_origin": "sqlite_queue",
                }
            )
    except Exception:
        return []
    return out


def _has_official_twist(text: str) -> bool:
    norm = normalize_text(text)
    if not norm:
        return False
    return any(re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", norm) for tok in OFFICIAL_TWIST_TOKENS)


def load_recent_topics(
    club_slug: str,
    max_age_days: int = RECENT_TOPICS_MAX_AGE_DAYS,
    club_tokens: list[str] | None = None,
    auto_index: bool = True,
) -> list[dict[str, Any]]:
    """
    Carrega histórico anti-repetição de `recent_topics_<club>.json` incorporando automaticamente
    jobs reais de `output/sports_viral/*/sports_job_data.json` (últimos 7 dias) e da fila SQLite (`schedule_queue.db`).
    """
    path = _recent_topics_path(club_slug)
    cutoff = datetime.now(timezone.utc).timestamp() - max_age_days * 86400.0
    combined: list[dict[str, Any]] = []

    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            entries = raw.get("topics") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            for e in entries:
                if isinstance(e, dict) and float(e.get("timestamp") or 0.0) >= cutoff:
                    combined.append(dict(e))
        except Exception:
            pass

    if auto_index:
        combined.extend(_scan_output_jobs_recent_topics(club_slug, max_age_days=max_age_days, club_tokens=club_tokens))
        combined.extend(_scan_sqlite_queue_recent_topics(club_slug, max_age_days=max_age_days, club_tokens=club_tokens))

    # Mescla deduplicando por URL ou `title_norm`, preservando o registro mais rico em entidades/tokens
    merged_by_key: dict[str, dict[str, Any]] = {}
    for e in combined:
        t_norm = str(e.get("title_norm") or normalize_text(str(e.get("title") or "")))
        u_norm = str(e.get("url") or "").strip().lower()
        key = u_norm if u_norm else t_norm
        if not key:
            continue
        prev = merged_by_key.get(key)
        if prev is None:
            clean_subs = [
                normalize_text(str(s))
                for s in (e.get("subjects") or [])
                if str(s).strip()
                and not any(p in _NON_ENTITY_NOISE_WORDS for p in normalize_text(str(s)).split())
            ]
            merged_by_key[key] = {
                "title": str(e.get("title") or ""),
                "title_norm": t_norm,
                "url": u_norm,
                "tokens": sorted(set(e.get("tokens") or []))[:28],
                "subjects": sorted(set(clean_subs)),
                "has_official_twist": bool(e.get("has_official_twist") or _has_official_twist(str(e.get("title") or ""))),
                "timestamp": float(e.get("timestamp") or 0.0),
                "recorded_at": str(e.get("recorded_at") or ""),
            }
        else:
            prev["tokens"] = sorted(set(prev["tokens"]) | set(e.get("tokens") or []))[:28]
            extra_subs = {
                normalize_text(str(s))
                for s in (e.get("subjects") or [])
                if str(s).strip()
                and not any(p in _NON_ENTITY_NOISE_WORDS for p in normalize_text(str(s)).split())
            }
            prev["subjects"] = sorted(set(prev["subjects"]) | extra_subs)
            prev["timestamp"] = max(float(prev["timestamp"]), float(e.get("timestamp") or 0.0))
            if not prev["url"] and u_norm:
                prev["url"] = u_norm

    valid = sorted(merged_by_key.values(), key=lambda x: float(x.get("timestamp") or 0.0), reverse=True)[:50]

    # Persiste de volta se auto-indexou novidades para acelerar próximas chamadas
    if auto_index and valid:
        try:
            RECENT_TOPICS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"club": club_slug, "topics": valid}, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return valid


def record_recent_topic(
    club_slug: str,
    article: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
    script_pkg: dict[str, Any] | None = None,
) -> Path:
    """Registra o tema e entidades-chave gerados no histórico anti-repetição (7 dias)."""
    RECENT_TOPICS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _recent_topics_path(club_slug)
    club_toks = _extract_strict_club_tokens({}, club_profile=club_profile)
    entries = load_recent_topics(club_slug, max_age_days=RECENT_TOPICS_MAX_AGE_DAYS, club_tokens=club_toks, auto_index=False)

    title = str(article.get("title") or "").strip()
    body = str(article.get("full_text") or article.get("summary") or "")
    toks = sorted(_extract_topic_tokens(title, body, club_tokens=club_toks))[:28]
    explicit_subs = [
        str(b.get("subject_name") or "").strip()
        for b in ((script_pkg or {}).get("beats") or [])
        if str(b.get("subject_name") or "").strip()
    ]
    entities = _extract_named_entities(title, body, explicit_entities=explicit_subs, club_tokens=club_toks)
    url_norm = str(article.get("url") or "").strip().lower()
    entry = {
        "title": title,
        "title_norm": normalize_text(title),
        "url": url_norm,
        "tokens": toks,
        "subjects": entities,
        "has_official_twist": _has_official_twist(title),
        "timestamp": datetime.now(timezone.utc).timestamp(),
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    entries = [e for e in entries if e.get("title_norm") != entry["title_norm"] and (not url_norm or e.get("url") != url_norm)]
    entries.append(entry)
    entries = entries[-50:]
    path.write_text(json.dumps({"club": club_slug, "topics": entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def is_recent_topic_duplicate(
    article: dict[str, Any],
    recent_entries: list[dict[str, Any]],
    club_tokens: list[str] | None = None,
    window_days: int = RECENT_DEDUP_WINDOW_DAYS,
) -> tuple[bool, str, int, bool]:
    """
    Detecta se a notícia trata do mesmo tema/jogador/negociação de um vídeo já gerado nos últimos `window_days` (5d),
    cruzando URL, título, tokens E entidades-chave (jogadores/técnicos/clubes) presentes no título + corpo da candidata.
    Retorna `(is_covered, match_reason, days_ago, official_twist_override)`.
    """
    if not recent_entries:
        return False, "", 0, False

    now_ts = datetime.now(timezone.utc).timestamp()
    cutoff = now_ts - window_days * 86400.0
    url_norm = str(article.get("url") or "").strip().lower()
    title = str(article.get("title") or "")
    body = str(article.get("full_text") or article.get("summary") or "")
    title_norm = normalize_text(title)
    cand_text_norm = normalize_text(f"{title} {body[:2000]}")
    cand_lead_norm = normalize_text(f"{title} {body[:650]}")
    cand_toks = _extract_topic_tokens(title, body, club_tokens=club_tokens)
    cand_has_twist = _has_official_twist(title)

    for prev in recent_entries:
        pts = float(prev.get("timestamp") or 0.0)
        if pts > 0 and pts < cutoff:
            continue
        if pts > 0:
            days_ago = max(0, (datetime.now().date() - datetime.fromtimestamp(pts).date()).days)
        else:
            days_ago = 0
        prev_title = str(prev.get("title") or "")
        prev_had_twist = bool(prev.get("has_official_twist") or _has_official_twist(prev_title))
        twist_override = cand_has_twist and not prev_had_twist

        # 1) Match exato de URL ou título
        if url_norm and prev.get("url") and url_norm == str(prev.get("url")).strip().lower():
            return True, prev_title, days_ago, False
        if title_norm and title_norm == str(prev.get("title_norm") or ""):
            return True, prev_title, days_ago, False

        # 2) Match por entidade-chave (jogador/técnico) sendo PROTAGONISTA no título + corpo da candidata!
        # Ex.: vídeo anterior sobre 'Rodolfo Rotondi' vs nova manchete "héroe del bicampeonato" cujo corpo foca em Rotondi.
        prev_subs = [normalize_text(str(s)) for s in (prev.get("subjects") or []) if str(s).strip()]
        for ent in prev_subs:
            if len(ent) < 5 or ent in GENERIC_STAFF_ENTITIES:
                continue
            ent_parts = [p for p in ent.split() if len(p) >= 4]
            if any(p in _NON_ENTITY_NOISE_WORDS for p in ent_parts):
                continue
            surname = ent_parts[-1] if ent_parts else ""
            in_title = bool(
                re.search(rf"(?<![a-z0-9]){re.escape(ent)}(?![a-z0-9])", title_norm)
                or (len(surname) >= 6 and re.search(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", title_norm))
            )
            full_hits = len(re.findall(rf"(?<![a-z0-9]){re.escape(ent)}(?![a-z0-9])", cand_text_norm))
            surname_hits = (
                len(re.findall(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", cand_text_norm))
                if len(surname) >= 6
                else 0
            )
            in_lead = bool(
                re.search(rf"(?<![a-z0-9]){re.escape(ent)}(?![a-z0-9])", cand_lead_norm)
                or (len(surname) >= 6 and re.search(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", cand_lead_norm))
            )
            # Evita falso positivo em artigos genéricos que citam 1 jogador só de passagem no meio do texto!
            if in_title or (in_lead and (full_hits >= 2 or surname_hits >= 2)):
                return True, f"Entidade '{ent.title()}' ({prev_title[:48]})", days_ago, twist_override

        # 3) Match por sobreposição de tokens DISTINTIVOS de tema/negociação
        # Re-filtra `prev_toks` contra stop-words do clube/anos/termos genéricos para nunca disparar falso positivo
        # por compartilharem apenas "Cruz Azul", "2026", "nadie", "La Máquina", "Clausura", etc.!
        prev_toks = _filter_distinctive_topic_tokens(prev.get("tokens") or [], club_tokens=club_tokens)
        if not prev_toks and prev_title:
            prev_toks = _extract_topic_tokens(prev_title, "", club_tokens=club_tokens)
        cand_distinct = _filter_distinctive_topic_tokens(cand_toks, club_tokens=club_tokens)
        if prev_toks and cand_distinct:
            inter = cand_distinct & prev_toks
            jaccard = len(inter) / float(max(1, len(cand_distinct | prev_toks)))
            # Se a candidata foca em uma entidade específica (ex.: Lionel Messi) ausente do artigo anterior,
            # exige sobreposição muito mais forte para evitar falsos positivos!
            cand_ents = _extract_named_entities(title, body[:240], club_tokens=club_tokens)
            has_disjoint_subject = bool(
                cand_ents
                and not any(
                    ce in normalize_text(prev_title) or any(ce == ps for ps in prev_subs)
                    for ce in cand_ents
                )
            )
            if has_disjoint_subject:
                if len(inter) >= 6 and jaccard >= 0.35:
                    return True, prev_title, days_ago, twist_override
            else:
                if len(inter) >= 5 or (len(inter) >= 4 and jaccard >= 0.24):
                    return True, prev_title, days_ago, twist_override

    return False, "", 0, False


def _compute_viral_score_v2(
    article: dict[str, Any],
    club_profile: dict[str, Any] | None,
    x_trending_terms: set[str],
    now_ts: float,
) -> int:
    """
    Score de Viralidade v2:
    - Tier 1 (+22) vs Tier 2 (+6)
    - Sinais de Insiders do clube + repercussão em X/redes (+22 por insider até +38, +12 sinal social, +16 match ponte X 12h)
    - Convergência (`corroborating_sources`) adicionada após agrupamento
    - Gatilhos quentes (fichaje/refuerzo/salida/baja/venta/oferta/millones/lesión/polémica/rechazo/confirmado/clásico/rivais)
    - Penalização forte para pautas frias (calendario/dónde ver/horario/transmisión/boletos/fechas) e requentadas (date_diff_hours > 18)
    """
    title = str(article.get("title") or "")
    ft = str(article.get("full_text") or "")
    summary = str(article.get("summary") or "")
    title_norm = normalize_text(title)
    body_norm = normalize_text(f"{title} {summary} {ft[:1400]}")

    tier = get_source_tier(str(article.get("trusted_domain") or article.get("url") or ""))
    article["source_tier"] = tier
    score = 22 if tier == 1 else 6

    # Ajuste fino de frescor: bônus moderado para < 24h e penalidade leve para > 48h em empates técnicos
    pub_ts = float(article.get("published_ts") or 0.0)
    age_h = max(0.0, (now_ts - pub_ts) / 3600.0) if pub_ts > 0 else float(article.get("age_hours") or 36.0)
    article["age_hours"] = round(age_h, 1)
    if age_h <= 12:
        score += 34
    elif age_h <= 24:
        score += 26
    elif age_h <= 48:
        score += 10
    else:
        score -= 18

    # Penalidade forte para matérias requentadas (fallback com diferença > 18h)
    date_diff_h = float(article.get("date_diff_hours") or 0.0)
    if date_diff_h > 18.0:
        score -= 32

    # Insiders do clube + sinais de X/redes
    insiders = [str(x).strip() for x in ((club_profile or {}).get("insiders") or []) if str(x).strip()]
    insider_hits: list[str] = []
    for ins in insiders:
        ins_norm = normalize_text(ins.lstrip("@"))
        if not ins_norm:
            continue
        if ins_norm in body_norm:
            insider_hits.append(ins)
        else:
            parts = [p for p in ins_norm.split() if len(p) >= 5]
            if len(parts) >= 2 and all(p in body_norm for p in parts[-2:]):
                insider_hits.append(ins)
    if insider_hits:
        score += min(38, 22 * len(insider_hits))
    article["insider_hits"] = insider_hits

    if any(sp in body_norm for sp in SOCIAL_SIGNAL_PATTERNS):
        score += 12

    if x_trending_terms:
        art_toks = _extract_topic_tokens(title, ft)
        if len(art_toks & x_trending_terms) >= 2:
            score += 16

    # Gatilhos quentes + rivais do clube
    hot_hits = sum(1 for ht in HOT_VIRAL_TRIGGERS_V2 if re.search(rf"(?<![a-z0-9]){re.escape(ht)}(?![a-z0-9])", body_norm))
    score += min(42, hot_hits * 11)

    rivals = _extract_club_rival_tokens(club_profile)
    if any(re.search(rf"(?<![a-z0-9]){re.escape(rv)}(?![a-z0-9])", body_norm) for rv in rivals):
        score += 14

    # Fatos concretos (valores, números, jogos) + menções do clube no corpo
    fact_hits = len(CONCRETE_FACT_RE.findall(ft))
    score += min(15, fact_hits * 3)
    score += min(12, int(article.get("club_body_mentions") or 0) * 3)

    # Penalização forte para pautas frias / serviço (calendário, onde ver, horário, boletos, fechas)
    if any(ct in title_norm for ct in COLD_UTILITY_PENALTY_TOKENS):
        score -= 48
    elif sum(1 for ct in COLD_UTILITY_PENALTY_TOKENS if ct in body_norm) >= 3:
        score -= 30

    return score


def _cluster_and_converge_articles(
    articles: list[dict[str, Any]],
    strict_club_tokens: list[str],
) -> list[dict[str, Any]]:
    """
    Agrupa matérias publicadas dentro de 18h sobre o mesmo tema/entidade:
    - Calcula `corroborating_sources` (lista de portais distintos cobrindo a mesma notícia).
    - Elege como canônico o texto Tier 1 mais completo (e soma bônus alto de convergência).
    """
    if not articles:
        return []

    sig_cache = [
        _extract_topic_tokens(str(a.get("title") or ""), str(a.get("full_text") or ""), club_tokens=strict_club_tokens)
        for a in articles
    ]
    clusters: list[list[int]] = []

    for idx, art in enumerate(articles):
        ts_i = float(art.get("published_ts") or 0.0)
        toks_i = sig_cache[idx]
        placed = False
        for cl in clusters:
            rep = articles[cl[0]]
            ts_r = float(rep.get("published_ts") or 0.0)
            if ts_i > 0 and ts_r > 0 and abs(ts_i - ts_r) > 18 * 3600.0:
                continue
            toks_r = sig_cache[cl[0]]
            if not toks_i or not toks_r:
                continue
            inter = toks_i & toks_r
            jaccard = len(inter) / float(max(1, len(toks_i | toks_r)))
            if len(inter) >= 3 or (len(inter) >= 2 and jaccard >= 0.22):
                cl.append(idx)
                placed = True
                break
        if not placed:
            clusters.append([idx])

    converged: list[dict[str, Any]] = []
    for cl in clusters:
        members = [articles[i] for i in cl]
        # Elege canônico: Tier 1 primeiro, depois corpo mais completo, depois maior score base
        members.sort(
            key=lambda m: (
                1 if int(m.get("source_tier") or get_source_tier(str(m.get("trusted_domain") or ""))) == 1 else 0,
                len(str(m.get("full_text") or "")),
                int(m.get("score") or 0),
            ),
            reverse=True,
        )
        best = dict(members[0])
        sources_distinct: list[str] = []
        seen_src: set[str] = set()
        for m in members:
            sname = str(m.get("source") or m.get("trusted_domain") or "").strip()
            skey = normalize_text(sname)
            if sname and skey not in seen_src:
                seen_src.add(skey)
                sources_distinct.append(sname)
        best["corroborating_sources"] = sources_distinct
        best["corroborating_count"] = len(sources_distinct)
        if len(sources_distinct) > 1:
            best["score"] = int(best.get("score") or 0) + min(65, 26 * (len(sources_distinct) - 1))
        # Mescla insider_hits de todo o cluster
        all_ins = []
        for m in members:
            for ih in m.get("insider_hits") or []:
                if ih not in all_ins:
                    all_ins.append(ih)
        best["insider_hits"] = all_ins
        converged.append(best)

    return converged


def judge_viral_candidates_llm(
    candidates: list[dict[str, Any]],
    club_profile: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Juiz Editorial Automático (1 chamada rápida ao Gemini Flash entre as top 6–8 candidatas válidas):
    escolhe a pauta #1 com maior potencial viral em Shorts/TikTok e preenche `editorial_reason`.
    """
    if not candidates:
        return candidates

    # Pool elegível ao Juiz Viral: NUNCA oferece pauta já coberta nos últimos 5 dias se houver pautas frescas!
    fresh_indices = [
        i for i, c in enumerate(candidates[:10])
        if not (c.get("already_covered_recent") and not c.get("official_twist_override"))
    ]
    if fresh_indices:
        pool_indices = fresh_indices[:8]
    else:
        pool_indices = list(range(min(8, len(candidates))))
    pool = [candidates[i] for i in pool_indices]

    # Garante fallback determinístico de `editorial_reason` mesmo sem chave/rede
    for it in candidates:
        it.setdefault("corroborating_sources", [str(it.get("source") or "")])
        it.setdefault("editorial_reason", "")

    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if len(pool) <= 1 or not api_key:
        top0 = candidates[0]
        srcs = ", ".join(top0.get("corroborating_sources") or [str(top0.get("source") or "")])
        top0["editorial_reason"] = (
            f"Maior score viral v2 ({top0.get('score', 0)}) com cobertura de {srcs}."
        )
        return candidates

    club_name = str((club_profile or {}).get("club_name") or "Clube")
    lang = str((club_profile or {}).get("language") or "ES-MX")
    lines: list[str] = []
    for idx, it in enumerate(pool):
        srcs = ", ".join(it.get("corroborating_sources") or [str(it.get("source") or "")])
        ins = ", ".join(it.get("insider_hits") or []) or "nenhum"
        lead = re.sub(r"\s+", " ", str(it.get("full_text") or it.get("summary") or ""))[:260]
        dup_flag = (
            "SIM (EVITAR — tema já coberto nos últimos 5 dias!)"
            if (it.get("already_covered_recent") and not it.get("official_twist_override"))
            else ("REVIRAVOLTA OFICIAL" if it.get("official_twist_override") else "NÃO")
        )
        lines.append(
            f"[{idx}] Fonte: {it.get('source')} (Tier {it.get('source_tier', 1)}) | Corroborada por: [{srcs}] | "
            f"Idade: {it.get('age_hours', '?')}h | Score v2: {it.get('score', 0)} | Insiders: {ins} | Repetida_5d: {dup_flag}\n"
            f"    Título: {it.get('title')}\n"
            f"    Resumo: {lead}"
        )

    prompt = (
        f"Você é o Editor-Chefe de um canal viral de YouTube Shorts e TikTok sobre **{club_name}** ({lang}).\n"
        f"Escolha a ÚNICA melhor pauta (#1) abaixo com maior potencial de retenção, debate nos comentários e viralização HOJE.\n"
        f"CRITÉRIOS OBRIGATÓRIOS:\n"
        f"1. NUNCA escolha uma pauta marcada como `Repetida_5d: SIM` se existir qualquer pauta nova (`Repetida_5d: NÃO`).\n"
        f"2. Priorize notícias frescas (<24h em empates técnicos) sobre mercado/fichajes, saídas, lesões, bastidores, polêmicas ou provocações a rivais.\n"
        f"3. Valorize pautas corroboradas por múltiplas fontes Tier 1 ou citando insiders confiáveis.\n"
        f"4. Evite agendas frias, guias de horário/transmissão ou notas burocráticas sem conflito emocional.\n\n"
        f"CANDIDATAS:\n" + "\n".join(lines) + "\n\n"
        f'Responda APENAS com JSON válido: {{"winner_index": 0, "editorial_reason": "Explicação direta em 1 frase curta em português"}}'
    )

    try:
        j_cfg = dict(config or {})
        j_cfg["provedor_ia"] = "gemini"
        j_cfg["gemini_api_key"] = api_key
        j_cfg["gemini_modelo"] = "gemini-flash-lite-latest"
        raw = generate_text_llm(
            prompt=prompt,
            config=j_cfg,
            expect_json=True,
            temperature=0.2,
            max_tokens=512,
            timeout=18,
        )
        m_json = re.search(r"\{.*\}", raw, re.DOTALL)
        parsed = json.loads(m_json.group(0) if m_json else raw)
        w_idx = int(parsed.get("winner_index", 0))
        reason = re.sub(r"\s+", " ", str(parsed.get("editorial_reason") or "")).strip()
        if 0 <= w_idx < len(pool):
            real_idx = pool_indices[w_idx]
            winner = candidates.pop(real_idx)
            winner["editorial_reason"] = reason or f"Escolhida pelo Juiz Viral (score {winner.get('score', 0)})."
            winner["editorial_judge_winner"] = True
            candidates.insert(0, winner)
            _log(
                log_cb,
                f"[Juiz Viral] #1 escolhida: [{winner.get('source')} | {len(winner.get('corroborating_sources') or [])} fonte(s)] "
                f"{str(winner.get('title') or '')[:72]} — {winner['editorial_reason']}",
            )
            return candidates
    except Exception as exc:
        _log(log_cb, f"[Juiz Viral] Fallback determinístico ({exc}); mantendo #1 por Score Viral v2.")

    top0 = candidates[0]
    srcs = ", ".join(top0.get("corroborating_sources") or [str(top0.get("source") or "")])
    top0["editorial_reason"] = f"Maior score viral v2 ({top0.get('score', 0)}) com cobertura de {srcs}."
    return candidates


def fetch_trusted_sports_news(
    preset_cfg: dict[str, Any],
    club_profile: dict[str, Any] | None = None,
    limit: int = 10,
    is_blocked_img_fn: Callable[[str], bool] | None = None,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Buscas 2.0: Coleta notícias esportivas recentes (Tier 1 + Tier 2), bloqueando clickbait,
    usando sinal de insiders/X, convergência de fontes (`corroborating_sources`),
    Score de Viralidade v2, memória anti-repetição (4 dias) e Juiz Editorial LLM.
    """
    lang = str(preset_cfg.get("lang") or "es-MX")
    league = str(preset_cfg.get("league") or "LIGA MX")
    allowed_domains = list(
        (club_profile or {}).get("trusted_domains")
        or get_league_trusted_domains(lang=lang, league=league)
    )
    # Garante bloqueio incondicional de domínios caça-clique mesmo se customizados
    allowed_domains = [d for d in allowed_domains if not is_clickbait_domain(d)]

    keywords = [normalize_text(k) for k in (preset_cfg.get("keywords") or []) if k]
    if club_profile:
        for tok in club_profile.get("match_tokens") or []:
            nt = normalize_text(tok)
            if nt and nt not in keywords:
                keywords.append(nt)
    strict_club_tokens = _extract_strict_club_tokens(preset_cfg, club_profile=club_profile)
    club_slug = str((club_profile or {}).get("id") or preset_cfg.get("id") or "general")
    recent_topics = load_recent_topics(
        club_slug,
        max_age_days=RECENT_TOPICS_MAX_AGE_DAYS,
        club_tokens=strict_club_tokens,
        auto_index=True,
    )

    # Sinal opcional de pontes RSS do X (timeout máx. 3s, não bloqueante; ignora silenciosamente se falhar)
    x_trending_terms = _fetch_optional_x_bridge_topics(club_profile, timeout_sec=3.0)

    feeds = _build_trusted_feeds(preset_cfg, allowed_domains, club_profile=club_profile)
    _log(
        log_cb,
        f"[Buscas 2.0] Coletando pautas ({len(feeds)} feeds + DDGS) em {len(allowed_domains)} fontes Tier 1/2 para '{preset_cfg.get('focus', '')}'...",
    )

    now_ts = datetime.now(timezone.utc).timestamp()
    raw_items: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    blocked_domain_count = 0

    def _add_candidate(
        title: str,
        link: str,
        trusted_dom: str,
        source_raw: str,
        pub_str: str,
        pub_ts: float,
        summary: str,
        og_image: str,
    ) -> None:
        nonlocal blocked_domain_count
        if not trusted_dom:
            blocked_domain_count += 1
            return
        if len(title) < 18:
            return
        norm_t = normalize_text(title)
        if any(bad in norm_t for bad in LOW_VALUE_TITLE_PATTERNS):
            return
        if is_non_editorial_url(link):
            return
        if is_archival_historical_article(title, link, summary):
            return
        dedup_key = " ".join(norm_t.split()[:8])
        if dedup_key in seen_titles:
            return
        seen_titles.add(dedup_key)

        # Ignora matérias velhas (> 5 dias)
        if pub_ts > 0 and (now_ts - pub_ts) > MAX_ARTICLE_AGE_DAYS * 86400:
            return

        # Trava obrigatória de relevância do clube: título OU resumo precisa citar o clube/identidade do preset!
        if strict_club_tokens and not _matches_club_strict(f"{title} {summary}", strict_club_tokens):
            return

        blob = normalize_text(f"{title} {summary}")
        score = 0
        matched_kw = 0
        for kw in strict_club_tokens or keywords:
            if kw and kw in blob:
                score += 24 if kw in norm_t else 10
                matched_kw += 1
        if (strict_club_tokens or keywords) and matched_kw == 0:
            return
        # Penaliza manchetes onde o clube só aparece como 'exfigura/exjugador/former' para priorizar pautas do clube atual
        if strict_club_tokens and _count_club_mentions_strict(title, strict_club_tokens, exclude_ex_refs=False) > 0:
            if _count_club_mentions_strict(title, strict_club_tokens, exclude_ex_refs=True) == 0:
                score -= 28

        for vt in VIRAL_BOOST_TOKENS:
            if vt in blob:
                score += 10
        if CONCRETE_FACT_RE.search(f"{title} {summary}"):
            score += 8

        is_direct = "news.google.com" not in link.lower()
        if is_direct:
            score += 18

        age_h = max(0.0, (now_ts - pub_ts) / 3600.0) if pub_ts > 0 else 72.0
        if age_h <= 24:
            score += 36
        elif age_h <= 48:
            score += 28
        elif age_h <= 72:
            score += 10
        else:
            score -= 8

        tier = get_source_tier(trusted_dom)
        score += 20 if tier == 1 else 4
        if any(ct in norm_t for ct in COLD_UTILITY_PENALTY_TOKENS):
            score -= 42

        raw_items.append(
            {
                "title": title,
                "url": link,
                "trusted_domain": trusted_dom,
                "source_tier": tier,
                "source": get_source_display_name(trusted_dom, source_raw),
                "published": pub_str,
                "published_ts": pub_ts,
                "age_hours": round(age_h, 1),
                "summary": summary,
                "og_image": og_image,
                "score": score,
            }
        )

    # 1) Coleta PARALELA de todos os feeds RSS (timeout curto 6.5s) + DDGS simultaneamente!
    raw_rss_count = 0
    raw_ddgs_count = 0
    feed_errors: list[str] = []

    def _pull_single_feed(feed_name: str, feed_url: str) -> tuple[str, list[dict[str, Any]], str]:
        try:
            resp = requests.get(feed_url, headers=HTTP_HEADERS, timeout=6.5)
            if resp.status_code != 200 or len(resp.content) < 120:
                return feed_name, [], f"{feed_name}:HTTP {resp.status_code}"
            parsed = feedparser.parse(resp.content)
            out_entries: list[dict[str, Any]] = []
            for entry in (parsed.entries or [])[:25]:
                title = _clean_html(str(entry.get("title") or ""))
                raw_link = str(entry.get("link") or "").strip()
                link = _extract_real_feed_link(raw_link)
                src_obj = entry.get("source")
                source_title = feed_name
                source_href = ""
                if isinstance(src_obj, dict):
                    source_title = str(src_obj.get("title") or feed_name).strip()
                    source_href = str(src_obj.get("href") or "").strip()
                elif entry.get("news_source"):
                    source_title = str(entry.get("news_source") or feed_name).strip()

                if "news.google.com" in feed_url and " - " in title:
                    parts = title.rsplit(" - ", 1)
                    if len(parts[1]) <= 40:
                        title = parts[0].strip()
                        if not source_title or source_title == feed_name:
                            source_title = parts[1].strip()

                trusted_dom = match_whitelisted_domain(link, allowed_domains)
                if not trusted_dom and source_href:
                    trusted_dom = match_whitelisted_domain(source_href, allowed_domains)

                pub_str = str(entry.get("published") or entry.get("updated") or "")
                pub_ts = _parse_date_ts(pub_str)
                summary = _clean_html(str(entry.get("summary") or entry.get("description") or ""))[:420]
                out_entries.append(
                    {
                        "title": title,
                        "link": link,
                        "trusted_dom": trusted_dom,
                        "source_raw": source_title,
                        "pub_str": pub_str,
                        "pub_ts": pub_ts,
                        "summary": summary,
                        "og_image": _extract_rss_entry_image(entry),
                    }
                )
            return feed_name, out_entries, ""
        except Exception as exc:
            return feed_name, [], f"{feed_name}:{type(exc).__name__}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        rss_futs = [ex.submit(_pull_single_feed, fn, fu) for fn, fu in feeds]
        ddgs_fut = ex.submit(_fetch_ddgs_whitelisted_news, preset_cfg, allowed_domains, club_profile)

        for fut in concurrent.futures.as_completed(rss_futs):
            try:
                _fn, entries_out, err_s = fut.result()
                if err_s:
                    feed_errors.append(err_s)
                raw_rss_count += len(entries_out)
                for e in entries_out:
                    _add_candidate(
                        title=e["title"],
                        link=e["link"],
                        trusted_dom=e["trusted_dom"],
                        source_raw=e["source_raw"],
                        pub_str=e["pub_str"],
                        pub_ts=e["pub_ts"],
                        summary=e["summary"],
                        og_image=e["og_image"],
                    )
            except Exception as exc:
                feed_errors.append(f"RSS:{type(exc).__name__}")

        try:
            ddgs_items, raw_ddgs_count, ddgs_errs = ddgs_fut.result()
            feed_errors.extend(ddgs_errs)
            for item in ddgs_items:
                _add_candidate(
                    title=item["title"],
                    link=item["url"],
                    trusted_dom=item["trusted_domain"],
                    source_raw=item["source"],
                    pub_str=item["published"],
                    pub_ts=item["published_ts"],
                    summary=item["summary"],
                    og_image=item["og_image"],
                )
        except Exception as exc:
            feed_errors.append(f"DDGS:{type(exc).__name__}")

    # 2) Fallback simples e infalível (sem `site:`) caso o lote principal retorne menos de 5 candidatos aceitos!
    if len(raw_items) < 5:
        fb_feeds = _build_fallback_feeds(preset_cfg, club_profile=club_profile)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            for fut in concurrent.futures.as_completed([ex.submit(_pull_single_feed, fn, fu) for fn, fu in fb_feeds]):
                try:
                    _fn, entries_out, err_s = fut.result()
                    if err_s:
                        feed_errors.append(err_s)
                    raw_rss_count += len(entries_out)
                    for e in entries_out:
                        _add_candidate(
                            title=e["title"],
                            link=e["link"],
                            trusted_dom=e["trusted_dom"],
                            source_raw=e["source_raw"],
                            pub_str=e["pub_str"],
                            pub_ts=e["pub_ts"],
                            summary=e["summary"],
                            og_image=e["og_image"],
                        )
                except Exception:
                    continue

    err_summary = f" | Falhas ({len(feed_errors)}): {', '.join(feed_errors[:5])}" if feed_errors else ""
    _log(
        log_cb,
        f"[Buscas 2.0] Brutos: {raw_rss_count + raw_ddgs_count} (RSS: {raw_rss_count}, DDGS: {raw_ddgs_count}) -> "
        f"{len(raw_items)} candidatos pré-filtrados (whitelist/clube/5d){err_summary}",
    )

    raw_items.sort(key=lambda x: (x["score"], x["published_ts"]), reverse=True)

    # 3) Validação real de corpo legível (`full_text >= 350 chars`) em paralelo com DIVERSIDADE DE FONTES!
    # Seleção balanceada por domínio (round-robin: até 2 por portal na 1ª passada, +2 na 2ª, etc.)
    # para que Récord/TV Azteca não monopolizem o corte e ESPN/Mediotiempo/TUDN/Claro/AS/Fox/Bolavip sejam raspados!
    verify_cap = max(limit + 20, 32)
    by_dom: dict[str, list[dict[str, Any]]] = {}
    for it in raw_items:
        dk = str(it.get("trusted_domain") or it.get("source") or "other").lower()
        by_dom.setdefault(dk, []).append(it)
    # Ordena domínios priorizando Tier 1 e maior pontuação máxima
    dom_order = sorted(
        by_dom.keys(),
        key=lambda d: (
            1 if get_source_tier(d) == 1 else 0,
            int(by_dom[d][0].get("score") or 0),
        ),
        reverse=True,
    )
    candidates_to_verify: list[dict[str, Any]] = []
    round_idx = 0
    while len(candidates_to_verify) < verify_cap:
        added_this_round = False
        per_dom_slice = 2 if round_idx == 0 else 1
        start_pos = 0 if round_idx == 0 else (2 + (round_idx - 1))
        for dk in dom_order:
            bucket = by_dom[dk]
            for it in bucket[start_pos : start_pos + per_dom_slice]:
                candidates_to_verify.append(it)
                added_this_round = True
                if len(candidates_to_verify) >= verify_cap:
                    break
            if len(candidates_to_verify) >= verify_cap:
                break
        if not added_this_round:
            break
        round_idx += 1
    verified: list[dict[str, Any]] = []
    short_rejected = 0
    off_topic_rejected = 0

    if candidates_to_verify:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [
                ex.submit(enrich_whitelisted_article, it, allowed_domains, is_blocked_img_fn, None)
                for it in candidates_to_verify
            ]
            for fut in futs:
                try:
                    enriched = fut.result()
                except Exception:
                    continue
                if enriched.get("is_verified_body") and match_whitelisted_domain(
                    str(enriched.get("url") or enriched.get("trusted_domain") or ""),
                    allowed_domains,
                ):
                    # Bloqueia matérias de arquivo histórico (Clausura/Apertura 2010..2024 ou data publicada > 5 dias)
                    if is_archival_historical_article(
                        str(enriched.get("title") or ""),
                        str(enriched.get("url") or ""),
                        str(enriched.get("summary") or ""),
                    ):
                        off_topic_rejected += 1
                        continue
                    real_pub_ts = float(enriched.get("page_published_ts") or enriched.get("published_ts") or 0.0)
                    if real_pub_ts > 0 and (now_ts - real_pub_ts) > MAX_ARTICLE_AGE_DAYS * 86400:
                        off_topic_rejected += 1
                        continue
                    ft = str(enriched.get("full_text") or "")
                    # Trava final obrigatória no corpo (`full_text`): exige menção explícita do clube no corpo
                    # (>= 2 menções reais, ou sujeito principal no 1º parágrafo + título ativo) — nunca só no título RSS!
                    ok_club, body_mentions = _is_club_primary_in_article(
                        str(enriched.get("title") or ""),
                        ft,
                        strict_club_tokens,
                    )
                    if not ok_club:
                        off_topic_rejected += 1
                        continue
                    enriched["club_body_mentions"] = body_mentions
                    enriched["score"] = _compute_viral_score_v2(
                        enriched,
                        club_profile=club_profile,
                        x_trending_terms=x_trending_terms,
                        now_ts=now_ts,
                    )
                    is_dup_recent, dup_ref, days_ago, twist_override = is_recent_topic_duplicate(
                        enriched,
                        recent_topics,
                        club_tokens=strict_club_tokens,
                        window_days=RECENT_DEDUP_WINDOW_DAYS,
                    )
                    enriched["already_covered_recent"] = is_dup_recent and not twist_override
                    enriched["official_twist_override"] = twist_override
                    if is_dup_recent:
                        enriched["recent_duplicate_of"] = dup_ref
                        enriched["covered_days_ago"] = days_ago
                        if not twist_override:
                            enriched["score"] = int(enriched["score"]) - 120
                    verified.append(enriched)
                else:
                    short_rejected += 1

    # 4) Convergência de fontes (agrupa matérias das últimas 18h por tema -> `corroborating_sources` + canônico Tier 1)
    converged = _cluster_and_converge_articles(verified, strict_club_tokens)
    converged.sort(
        key=lambda x: (
            0 if (x.get("already_covered_recent") and not x.get("official_twist_override")) else 1,
            int(x.get("score") or 0),
            float(x.get("published_ts") or 0.0),
        ),
        reverse=True,
    )

    # 5) Juiz Editorial Automático (1 chamada rápida ao Gemini Flash entre as top 6–8 válidas)
    judged = judge_viral_candidates_llm(
        converged,
        club_profile=club_profile,
        config=config,
        log_cb=log_cb,
    )

    # 6) Balanceamento suave de fontes no top `limit` (preserva #1 do Juiz Viral intacto,
    # mas limita um único portal a no máximo 3 pautas quando há pautas verificadas de outros portais!)
    if len(judged) > limit:
        selected_top: list[dict[str, Any]] = [judged[0]]
        dom_counts: dict[str, int] = {str(judged[0].get("trusted_domain") or "").lower(): 1}
        overflow: list[dict[str, Any]] = []
        for cand in judged[1:]:
            dk = str(cand.get("trusted_domain") or "").lower()
            if len(selected_top) < limit and dom_counts.get(dk, 0) < 3:
                selected_top.append(cand)
                dom_counts[dk] = dom_counts.get(dk, 0) + 1
            else:
                overflow.append(cand)
        for cand in overflow:
            if len(selected_top) >= limit:
                break
            selected_top.append(cand)
        top = selected_top[:limit]
    else:
        top = judged[:limit]
    _log(
        log_cb,
        f"[Buscas 2.0] {len(top)} pauta(s) ranqueada(s) ({len(verified)} válidas -> {len(converged)} temas únicos) • "
        f"{blocked_domain_count} fora da whitelist/clickbait • {off_topic_rejected} fora do clube no corpo • "
        f"{short_rejected} sem corpo legível.",
    )
    return top
