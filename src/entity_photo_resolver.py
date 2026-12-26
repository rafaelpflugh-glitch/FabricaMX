"""Resolução e Cache Verificado de Personalidades (Wikimedia/Wikipedia + Imprensa + Gemini 3 Flash Vision).

Regras V1.0:
1. Cache local verificado em `assets/cache/entities/<preset_slug>/`.
2. Prioridade de busca para cada `subject_name`:
   - 1º Cache local verificado (sem repetir imagem no mesmo vídeo).
   - 2º Wikimedia Commons API / Wikipedia API (identidade precisa, gratuita e limpa).
   - 3º Imprensa esportiva (`"<NOME EXATO>" <clube/cargo> portrait OR press conference`).
3. Validação obrigatória em lote via Contact Sheet numerado no `gemini-3-flash-preview` com perguntas explícitas:
   - "A foto #X mostra claramente [NOME DA PESSOA]?"
   - "A foto está limpa (sem texto, tarja de TV, escudo recortado colado ou marca d'água)?"
4. Regra rígida: se nenhuma foto for aprovada como sendo realmente aquela pessoa, retorna `None`
   (o caller remove `subject_name` e usa B-Roll neutro validado — NUNCA coloca outra pessoa ou ônibus!).
5. Deduplicação absoluta por `sourceUrl` normalizada + hash `SHA-256` dos bytes + dHash perceptual.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageOps, ImageStat

from src import BASE_DIR, normalize_text, slugify
from src.llm_client import GEMINI_VISION_MODELS, call_gemini_vision, load_gemini_api_key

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

ENTITY_CACHE_ROOT = BASE_DIR / "assets" / "cache" / "entities"

WIKI_HEADERS = {
    "User-Agent": "FabricaMX/1.0 (Sports Editorial Studio; contact@fabricamx.local)",
    "Accept": "application/json",
}

IMAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}

TRACKING_QUERY_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
    "source",
    "cb",
    "v",
}

WIKI_BAD_FILE_TOKENS = (
    "logo",
    "escudo",
    "flag",
    "bandera",
    "map",
    "mapa",
    "signature",
    "firma",
    "autograph",
    "coat_of_arms",
    "jersey",
    "kit_",
    "icon",
    "emblem",
    "crest",
    "trophy",
    "stadium",
    "estadio",
    "bus",
    "autobus",
    ".svg",
    ".gif",
    ".tif",
    ".pdf",
)


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def normalize_source_url(url: str) -> str:
    """Normaliza URL removendo fragmentos, parâmetros de tracking e `www.` para deduplicação absoluta."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        p = urlparse(raw)
        host = p.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        path = re.sub(r"/+$", "", p.path or "")
        q_pairs = [
            (k.lower(), v)
            for k, v in parse_qsl(p.query, keep_blank_values=False)
            if k.lower() not in TRACKING_QUERY_PARAMS
        ]
        q_pairs.sort()
        return urlunparse(("https", host, path, "", urlencode(q_pairs), ""))
    except Exception:
        return raw.lower()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class VideoImageDedupRegistry:
    """Registro central de deduplicação absoluta de imagens (URL normalizada + SHA-256 + dHash)."""

    def __init__(self) -> None:
        self.norm_urls: set[str] = set()
        self.raw_sha256s: set[str] = set()
        self.saved_sha256s: set[str] = set()
        self.dhashes: list[int] = []

    def is_duplicate(
        self,
        source_url: str = "",
        raw_sha256: str = "",
        saved_sha256: str = "",
        dhash: int | None = None,
    ) -> bool:
        nu = normalize_source_url(source_url) if source_url else ""
        if nu and nu in self.norm_urls:
            return True
        if raw_sha256 and raw_sha256 in self.raw_sha256s:
            return True
        if saved_sha256 and saved_sha256 in self.saved_sha256s:
            return True
        if dhash is not None:
            for existing in self.dhashes:
                if (dhash ^ existing).bit_count() <= 6:
                    return True
        return False

    def register(
        self,
        source_url: str = "",
        raw_sha256: str = "",
        saved_sha256: str = "",
        dhash: int | None = None,
    ) -> None:
        nu = normalize_source_url(source_url) if source_url else ""
        if nu:
            self.norm_urls.add(nu)
        if raw_sha256:
            self.raw_sha256s.add(raw_sha256)
        if saved_sha256:
            self.saved_sha256s.add(saved_sha256)
        if dhash is not None:
            self.dhashes.append(dhash)


def _entity_cache_dir(preset_slug: str) -> Path:
    d = ENTITY_CACHE_ROOT / slugify(preset_slug or "default", max_length=40)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_entity_cache_entries(preset_slug: str, subject_name: str) -> list[dict[str, Any]]:
    cdir = _entity_cache_dir(preset_slug)
    pslug = slugify(subject_name, max_length=40)
    idx_file = cdir / f"{pslug}.json"
    if not idx_file.exists():
        return []
    try:
        data = json.loads(idx_file.read_text(encoding="utf-8"))
        entries = data.get("photos") if isinstance(data, dict) else []
        valid: list[dict[str, Any]] = []
        for e in entries or []:
            if not isinstance(e, dict) or not e.get("verifiedByVision"):
                continue
            fname = str(e.get("filename") or "")
            p = cdir / fname
            if fname and p.exists() and p.stat().st_size > 15_000:
                item = dict(e)
                item["cachePath"] = p
                valid.append(item)
        return valid
    except Exception:
        return []


def _save_to_entity_cache(
    preset_slug: str,
    subject_name: str,
    meta: dict[str, Any],
    vision_reason: str = "",
) -> Path | None:
    """Salva uma foto aprovada pelo Gemini 2.5 Flash Vision no cache local daquela personalidade."""
    try:
        cdir = _entity_cache_dir(preset_slug)
        pslug = slugify(subject_name, max_length=40)
        idx_file = cdir / f"{pslug}.json"

        existing_data: dict[str, Any] = {"subject_name": subject_name, "photos": []}
        if idx_file.exists():
            try:
                loaded = json.loads(idx_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("photos"), list):
                    existing_data = loaded
            except Exception:
                pass

        src_path = Path(meta["path"])
        if not src_path.exists():
            return None

        saved_sha = str(meta.get("savedSha256") or sha256_file(src_path))
        raw_sha = str(meta.get("rawSha256") or saved_sha)
        norm_url = normalize_source_url(str(meta.get("sourceUrl") or ""))

        for old in existing_data["photos"]:
            if old.get("savedSha256") == saved_sha or (norm_url and old.get("normUrl") == norm_url):
                return cdir / str(old.get("filename") or "")

        next_n = len(existing_data["photos"]) + 1
        fname = f"{pslug}_{next_n:02d}.jpg"
        dst = cdir / fname
        shutil.copy2(src_path, dst)

        record = {
            "filename": fname,
            "subject_name": subject_name,
            "sourceUrl": str(meta.get("sourceUrl") or ""),
            "normUrl": norm_url,
            "rawSha256": raw_sha,
            "savedSha256": saved_sha,
            "dhash": int(meta.get("dhash") or 0),
            "width": int(meta.get("width") or 0),
            "height": int(meta.get("height") or 0),
            "aspectRatio": float(meta.get("aspectRatio") or 1.0),
            "sharpness": float(meta.get("sharpness") or 0.0),
            "hasFace": bool(meta.get("hasFace", False)),
            "focusX": float(meta.get("focusX") or 50.0),
            "focusY": float(meta.get("focusY") or 30.0),
            "layoutMode": str(meta.get("layoutMode") or "framed_cinema"),
            "origin": str(meta.get("origin") or "press"),
            "verifiedByVision": True,
            "visionReason": vision_reason[:140],
            "verifiedAt": datetime.now().isoformat(timespec="seconds"),
        }
        existing_data["photos"].append(record)
        idx_file.write_text(json.dumps(existing_data, ensure_ascii=False, indent=2), encoding="utf-8")
        return dst
    except Exception:
        return None


def _search_wikimedia_person_urls(
    subject_name: str,
    club_name: str = "",
    league: str = "",
    lang: str = "es-MX",
) -> list[tuple[str, str]]:
    """
    Busca fotos oficiais/limpas da pessoa via Wikipedia (`pageimages`) e Wikimedia Commons API,
    SEMPRE ancorando no nome do clube/liga para bloquear homônimos (ex.: Gabi do Atlético de Madrid
    no lugar de Gabriel 'Toro' Fernández do Cruz Azul!).
    """
    name = (subject_name or "").strip()
    if len(name) < 3:
        return []

    found: list[tuple[str, str]] = []
    seen_norm: set[str] = set()

    def _add(u: str, tag: str) -> None:
        if not u or not u.startswith("http"):
            return
        low = u.lower()
        if any(bad in low for bad in WIKI_BAD_FILE_TOKENS):
            return
        nu = normalize_source_url(u)
        if nu not in seen_norm:
            seen_norm.add(nu)
            found.append((u, tag))

    wiki_langs = ["es", "en"] if not lang.lower().startswith("en") else ["en", "es"]
    club_clean = (club_name or "").strip()
    league_clean = (league or "").strip()
    search_q = f'"{name}" "{club_clean}"' if club_clean else name

    # 1) Wikipedia pageimages ancorada no clube + verificação de extrato para eliminar homônimos
    for wl in wiki_langs:
        try:
            r = requests.get(
                f"https://{wl}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": search_q,
                    "gsrlimit": 3,
                    "prop": "pageimages|extracts|info",
                    "exintro": 1,
                    "explaintext": 1,
                    "exchars": 320,
                    "piprop": "original",
                    "format": "json",
                    "redirects": 1,
                },
                headers=WIKI_HEADERS,
                timeout=8,
            )
            if r.status_code != 200:
                continue
            pages = (r.json().get("query") or {}).get("pages") or {}
            name_tokens = [tok for tok in normalize_text(name).split() if len(tok) >= 3]
            club_tokens = [tok for tok in normalize_text(club_clean).split() if len(tok) >= 4]
            for page in pages.values():
                ptitle = normalize_text(str(page.get("title") or ""))
                pextract = normalize_text(str(page.get("extract") or ""))
                if name_tokens and not all(tok in f"{ptitle} {pextract}" for tok in name_tokens[:2]):
                    continue
                # Se temos clube, exige que o extrato da página realmente mencione o clube ou a liga!
                if club_tokens:
                    ctx_blob = f"{ptitle} {pextract}"
                    league_norm = normalize_text(league_clean)
                    if not any(ct in ctx_blob for ct in club_tokens) and (not league_norm or league_norm not in ctx_blob):
                        continue
                orig = page.get("original") or {}
                src_u = str(orig.get("source") or "").strip()
                w = int(orig.get("width") or 0)
                h = int(orig.get("height") or 0)
                if src_u and max(w, h) >= 650 and min(w, h) >= 450:
                    _add(src_u, f"wikipedia_{wl}")
        except Exception:
            continue

    # 2) Wikimedia Commons file search SEMPRE com âncora do clube ou liga (nunca nome solto!)
    commons_q = f'"{name}" "{club_clean}"' if club_clean else (f'"{name}" "{league_clean}"' if league_clean else f'"{name}"')
    try:
        r2 = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": commons_q,
                "gsrlimit": 6,
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "format": "json",
            },
            headers=WIKI_HEADERS,
            timeout=8,
        )
        if r2.status_code == 200:
            pages = (r2.json().get("query") or {}).get("pages") or {}
            for page in pages.values():
                infos = page.get("imageinfo") or []
                if not infos:
                    continue
                info = infos[0]
                mime = str(info.get("mime") or "").lower()
                if "jpeg" not in mime and "png" not in mime and "webp" not in mime:
                    continue
                w = int(info.get("width") or 0)
                h = int(info.get("height") or 0)
                u = str(info.get("url") or "").strip()
                if u and max(w, h) >= 700 and min(w, h) >= 480:
                    _add(u, "wikimedia_commons")
    except Exception:
        pass

    return found[:4]


def _detect_subject_external_club(
    subject_name: str,
    club_name: str,
    article_context: str = "",
) -> str:
    """
    Detecta se a pessoa citada na matéria pertence atualmente a OUTRO clube mencionado no texto
    (ex.: Hugo Camberos / Gabriel Milito no Chivas, Rómulo Otero no Nacional, Lionel Messi no Inter Miami).
    """
    ctx_norm = normalize_text(article_context or "")
    club_norm = normalize_text(club_name or "")
    if not ctx_norm:
        return ""
    subj_parts = [p for p in normalize_text(subject_name).split() if len(p) >= 4]
    if not subj_parts:
        return ""
    surname = subj_parts[-1]

    # Aliases de clubes externos -> nome limpo de busca
    ext_clubs: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("Chivas Guadalajara", ("chivas", "guadalajara", "rebano sagrado", "verde valle", "rojiblanco")),
        ("Club América", ("club america", "aguilas", "coapa")),
        ("Pumas UNAM", ("pumas", "unam", "universitarios")),
        ("Tigres UANL", ("tigres", "uanl")),
        ("Monterrey Rayados", ("monterrey", "rayados")),
        ("Toluca", ("toluca", "diablos rojos")),
        ("Pachuca", ("pachuca", "tuzos")),
        ("Santos Laguna", ("santos laguna", "santos")),
        ("Atlas", ("atlas", "rojinegros")),
        ("León", ("club leon", "esmeraldas")),
        ("Inter Miami", ("inter miami",)),
        ("Nacional Uruguay", ("nacional", "futbol uruguayo")),
        ("Boca Juniors", ("boca juniors", "xeneize")),
        ("River Plate", ("river plate",)),
        ("Atlético Tucumán", ("atletico tucuman",)),
        ("Peñarol", ("penarol",)),
        ("Flamengo", ("flamengo",)),
        ("Palmeiras", ("palmeiras",)),
        ("Real Madrid", ("real madrid",)),
        ("Barcelona", ("barcelona",)),
        ("Selección Argentina", ("seleccion argentina", "albiceleste")),
    )

    # Encontra posições do sobrenome no texto para associar o clube mais próximo na mesma frase/parágrafo
    surname_positions = [m.start() for m in re.finditer(rf"(?<![a-z0-9]){re.escape(surname)}(?![a-z0-9])", ctx_norm)]
    best_club = ""
    best_dist = 10_000
    for canonical, aliases in ext_clubs:
        c_norm = normalize_text(canonical)
        if club_norm and (c_norm == club_norm or club_norm in c_norm or c_norm in club_norm):
            continue
        for al in aliases:
            if club_norm and al in club_norm:
                continue
            for m in re.finditer(rf"(?<![a-z0-9]){re.escape(al)}(?![a-z0-9])", ctx_norm):
                if surname_positions:
                    dist = min(abs(m.start() - sp) for sp in surname_positions)
                    if dist < best_dist and dist <= 260:
                        best_dist = dist
                        best_club = canonical
                elif not best_club:
                    best_club = canonical
    return best_club


def _search_press_person_urls(
    subject_name: str,
    club_name: str,
    league: str,
    lang: str,
    is_blocked_url_fn: Callable[[str], bool],
    domain_priority_fn: Callable[[str], int],
    article_context: str = "",
) -> list[tuple[str, str]]:
    """
    Busca fotos limpas de imprensa esportiva.
    Se o personagem pertencer a outro clube citado na matéria (ex.: Hugo Camberos / Gabriel Milito no Chivas,
    Rómulo Otero no Nacional, Lionel Messi no Inter Miami), busca com `<nome> <clube_do_jogador>` e `<nome> <liga>`
    sem exigir ano na URL nem forçar o clube do preset!
    """
    if DDGS is None:
        return []
    is_en = lang.lower().startswith("en")
    region = "us-en" if is_en else "mx-es"
    external_club_match = _detect_subject_external_club(subject_name, club_name, article_context)

    if external_club_match:
        anchor_q = f'"{external_club_match}"'
    else:
        anchor_q = f'"{club_name}"' if club_name else league

    if is_en:
        queries = [
            f'"{subject_name}" {anchor_q} photo -youtube -thumbnail -meme -logo -escudo -photoshop -montaje',
            f'"{subject_name}" {league} portrait -youtube -thumbnail -meme -logo -escudo -photoshop',
            f'"{subject_name}" press conference -youtube -thumbnail -meme -logo -escudo',
        ]
    else:
        queries = [
            f'"{subject_name}" {anchor_q} foto -youtube -thumbnail -meme -logo -escudo -photoshop -montaje',
            f'"{subject_name}" {league} futbol foto -youtube -thumbnail -meme -logo -escudo -photoshop',
            f'"{subject_name}" conferencia prensa -youtube -thumbnail -meme -logo -escudo',
        ]
    scored: list[tuple[int, str]] = []
    seen_norm: set[str] = set()
    name_tokens = [t for t in normalize_text(subject_name).split() if len(t) >= 3]
    surname = name_tokens[-1] if name_tokens else ""

    for q in queries:
        try:
            with DDGS() as ddgs:
                res = (
                    ddgs.images(query=q, region=region, size="Large", type_image="photo", max_results=14, safesearch="moderate")
                    if _DDGS_NEW_API
                    else ddgs.images(keywords=q, region=region, size="Large", type_image="photo", max_results=14, safesearch="moderate")
                )
            for item in res or []:
                u = str(item.get("image") or "").strip()
                if not u or is_blocked_url_fn(u):
                    continue
                nu = normalize_source_url(u)
                if nu in seen_norm:
                    continue
                w = int(item.get("width") or 0)
                h = int(item.get("height") or 0)
                if w and h and not ((w >= 750 and h >= 450) or (h >= 750 and w >= 450)):
                    continue
                title = normalize_text(str(item.get("title") or ""))
                blob = f"{title} {normalize_text(u)}"
                if any(
                    bad in blob
                    for bad in (
                        "youtube",
                        "tiktok",
                        "thumbnail",
                        "miniatura",
                        "meme",
                        "collage",
                        "infografia",
                        "photoshop",
                        "montaje",
                        "fotomontaje",
                        "chatgpt",
                        "dall-e",
                        "dalle",
                        "midjourney",
                        "ideogram",
                        "ai-generated",
                        "generada-por-ia",
                        "imagen-ia",
                    )
                ):
                    continue
                # Trava anti-ruído: exige ao menos o sobrenome real da pessoa no título ou URL da imagem!
                if surname and surname not in blob:
                    continue
                seen_norm.add(nu)
                sc = domain_priority_fn(u) * 12
                sc += sum(10 for tok in name_tokens if tok in blob)
                if external_club_match and normalize_text(external_club_match.split()[0]) in blob:
                    sc += 14
                elif club_name and normalize_text(club_name) in blob:
                    sc += 8
                if w >= 1200 or h >= 1200:
                    sc += 6
                scored.append((sc, u))
        except Exception:
            continue

    scored.sort(key=lambda x: x[0], reverse=True)
    return [(u, "sports_press") for _, u in scored[:8]]


def _expand_article_image_candidates(article_image_urls: list[str] | None) -> list[tuple[str, str]]:
    """Normaliza e expande `og_image` / `article_images` da notícia confiável (tentando versão full-res sem ?operations=)."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in article_image_urls or []:
        u = str(raw or "").strip()
        if not u.startswith("http"):
            continue
        # Se for CDN com crop/resize na query (ex: sportal365images ?operations=fit(960:540)), tenta primeiro sem crop!
        if "operations=" in u and "?" in u:
            base_u = u.split("?", 1)[0]
            nu_b = normalize_source_url(base_u)
            if nu_b not in seen:
                seen.add(nu_b)
                out.append((base_u, "article_trusted"))
        nu = normalize_source_url(u)
        if nu not in seen:
            seen.add(nu)
            out.append((u, "article_trusted"))
    return out[:6]


def _download_candidate_portrait(
    url: str,
    origin: str,
    out_jpg: Path,
    analyze_opencv_fn: Callable[[Image.Image], dict[str, Any]],
    dhash_fn: Callable[[Image.Image], int],
    min_sharpness: float = 55.0,
) -> dict[str, Any] | None:
    """Baixa candidato de retrato HD, calcula SHA-256 + OpenCV nitidez + detecção facial YuNet."""
    try:
        headers = WIKI_HEADERS if "wiki" in origin else IMAGE_HEADERS
        r = requests.get(url, headers=headers, timeout=11, stream=True)
        if r.status_code != 200:
            return None
        ctype = (r.headers.get("Content-Type") or "").lower()
        if ctype and "image" not in ctype and "octet-stream" not in ctype:
            return None
        content = r.content
        if len(content) < 20_000 or len(content) > 18_000_000:
            return None

        raw_sha = sha256_bytes(content)
        with Image.open(io.BytesIO(content)) as raw_im:
            raw_im.load()
            raw_im = ImageOps.exif_transpose(raw_im)
            w, h = raw_im.size
            # Aceita HD horizontal (>=800x450) OU retrato vertical HD (>=450x800);
            # para Wikimedia aceita >=550x400; para fotos editoriais da própria matéria (`article_trusted`) aceita >=750x420!
            is_wiki = "wiki" in origin
            is_article_img = origin == "article_trusted"
            if is_wiki:
                if max(w, h) < 550 or min(w, h) < 400:
                    return None
            elif is_article_img:
                if max(w, h) < 750 or min(w, h) < 420:
                    return None
            else:
                if not ((w >= 800 and h >= 450) or (h >= 800 and w >= 450)):
                    return None
            ar = w / float(h)
            if ar < 0.42 or ar > 2.35:
                return None

            rgb = raw_im.convert("RGB")
            stat = ImageStat.Stat(rgb.resize((64, 64)))
            if sum(stat.stddev) / 3.0 < 18.0:
                return None

            meta = analyze_opencv_fn(rgb)
            if meta["sharpness"] < min_sharpness:
                return None

            dhash = dhash_fn(rgb)
            save_im = rgb
            if max(w, h) > 1920:
                scale = 1920.0 / float(max(w, h))
                save_im = rgb.resize((int(round(w * scale)), int(round(h * scale))), Image.Resampling.LANCZOS)
            save_im = ImageEnhance.Contrast(save_im).enhance(1.04)
            save_im = ImageEnhance.Color(save_im).enhance(1.05)
            save_im = ImageEnhance.Sharpness(save_im).enhance(1.06)

            out_jpg.parent.mkdir(parents=True, exist_ok=True)
            save_im.save(out_jpg, format="JPEG", quality=92, optimize=True)

            meta["path"] = out_jpg
            meta["dhash"] = dhash
            meta["sourceUrl"] = url
            meta["normUrl"] = normalize_source_url(url)
            meta["rawSha256"] = raw_sha
            meta["savedSha256"] = sha256_file(out_jpg)
            meta["origin"] = origin
            return meta
    except Exception:
        return None


def _build_entity_contact_sheet_b64(
    tiles: list[dict[str, Any]],
    save_debug_path: Path | None = None,
) -> str:
    """Monta Contact Sheet numerado (#00, #01, ...) com foto + nome do alvo esperado em cada bloco."""
    if not tiles:
        return ""
    cols = min(5, max(1, len(tiles)))
    rows = max(1, math.ceil(len(tiles) / cols))
    tile_w, tile_h = 300, 260
    sheet = Image.new("RGB", (cols * tile_w, rows * tile_h), color=(11, 15, 25))
    draw = ImageDraw.Draw(sheet)

    try:
        font_idx = ImageFont.truetype("arialbd.ttf", 22)
        font_lbl = ImageFont.truetype("arialbd.ttf", 16)
    except Exception:
        try:
            font_idx = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 22)
            font_lbl = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 16)
        except Exception:
            font_idx = ImageFont.load_default()
            font_lbl = font_idx

    for pos_i, item in enumerate(tiles):
        r = pos_i // cols
        c = pos_i % cols
        x0, y0 = c * tile_w, r * tile_h
        try:
            with Image.open(item["path"]) as im:
                rgb = im.convert("RGB")
                contained = ImageOps.contain(rgb, (tile_w - 8, tile_h - 38), method=Image.Resampling.BILINEAR)
                ox = x0 + (tile_w - contained.width) // 2
                oy = y0 + 34 + (tile_h - 38 - contained.height) // 2
                sheet.paste(contained, (ox, oy))
        except Exception:
            pass

        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + tile_h - 1], outline=(52, 66, 92), width=2)
        draw.rectangle([x0 + 2, y0 + 2, x0 + tile_w - 3, y0 + 32], fill=(15, 23, 42))
        tag = f"#{item['tile_index']:02d}"
        draw.rectangle([x0 + 4, y0 + 4, x0 + 62, y0 + 30], fill=(250, 204, 21), outline=(0, 0, 0), width=1)
        draw.text((x0 + 8, y0 + 5), tag, fill=(5, 7, 12), font=font_idx)
        draw.text((x0 + 68, y0 + 8), str(item["subject_name"])[:24], fill=(248, 250, 252), font=font_lbl)

    buf = io.BytesIO()
    sheet.save(buf, format="JPEG", quality=85, optimize=True)
    raw = buf.getvalue()
    if save_debug_path:
        try:
            save_debug_path.write_bytes(raw)
        except Exception:
            pass
    return base64.b64encode(raw).decode("ascii")


def _verify_entity_sheet_gemini_vision(
    tiles: list[dict[str, Any]],
    club_profile: dict[str, Any] | None,
    config: dict[str, Any] | None,
    save_debug_path: Path | None = None,
    article_context: str = "",
    log_cb: LogCallback | None = None,
) -> dict[int, dict[str, Any]]:
    """
    Valida em lote (Contact Sheet numerado) via `gemini-3-flash-preview` com perguntas explícitas:
    1) A foto #X mostra claramente [NOME DA PESSOA]?
    2) A camisa/clube/época é coerente com o contexto da matéria (zero montagem/clube antigo errado)?
    3) A foto está limpa (sem texto, tarja de TV, escudo recortado colado ou marca d'água)?
    """
    if not tiles:
        return {}
    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        _log(log_cb, "[Entity Vision] Sem chave Gemini API; rejeitando candidatos não verificados por segurança.")
        return {}

    sheet_b64 = _build_entity_contact_sheet_b64(tiles, save_debug_path=save_debug_path)
    if not sheet_b64:
        return {}

    prof = club_profile or {}
    club_name = str(prof.get("club_name") or "Sports Club")
    league = str(prof.get("league") or "Sports")
    forbidden = "; ".join(prof.get("forbidden_visuals") or [])
    ctx_snippet = re.sub(r"\s+", " ", str(article_context or "")).strip()[:520]

    manifest_lines = "\n".join(
        f"  - Photo #{t['tile_index']:02d}: Expected person = \"{t['subject_name']}\" "
        f"(external_club_in_article: \"{t.get('external_club') or 'same_as_channel_or_neutral'}\", source: {t['origin']})"
        for t in tiles
    )

    prompt = f"""You are a strict sports photojournalism fact-checker verifying candidate portraits in a numbered contact sheet for a {club_name} ({league}) news video.

ARTICLE CONTEXT (GROUND TRUTH FOR CURRENT CLUB & ERA):
- {ctx_snippet or f'News story about {club_name} ({league}).'}

FOR EACH NUMBERED PHOTO BELOW (ignore ONLY our top dark header bar with yellow '#00' tag and label!):
{manifest_lines}

For EVERY single photo #X, answer these TWO EXPLICIT QUESTIONS honestly and strictly:
Q1 (`is_target_person`): The MAIN FEATURED SUBJECT in photo #X (clear face in a close-up, medium, or match-action portrait) MUST be the expected person named above, wearing attire coherent with their real role AND their REAL club in the ARTICLE CONTEXT!
  - EXTERNAL / TRANSFER-TARGET / RIVAL PERSON RULE (CRITICAL — DO NOT FALSELY REJECT!):
    * Check `external_club_in_article` and `ARTICLE CONTEXT`! If the expected person currently plays for or coaches ANOTHER club named in the article (e.g., Hugo Camberos playing for Chivas de Guadalajara, Gabriel Milito coaching Chivas, Rómulo Otero at Nacional/Santos, Lionel Messi at Inter Miami), then wearing THAT OTHER CLUB'S real jersey, polo, or training jacket is 100% EXPECTED AND VALID — APPROVE IT (`is_target_person: true`, `is_clean: true`)!
    * NEVER reject an external transfer target or rival player/coach just because they are wearing their own club's real kit (e.g., Chivas red-and-white stripes or Chivas jacket) in a {club_name} transfer/rivalry story!
  - ROLE & ATTIRE CHECK:
    * If the expected person is a HEAD COACH, MANAGER, or FRONT-OFFICE EXECUTIVE (e.g., Gabriel Milito, Joel Huiqui, André Jardine, Santiago Baños, JJ Redick, Rob Pelinka), they MUST be wearing coach/executive attire (suit, dress shirt, polo, team tracksuit/jacket on the sideline, bench, or press conference) — REJECT (`is_target_person: false`) any photo showing a uniformed player in full match kit playing on the pitch.
    * If the expected person is a PLAYER, their face must be clearly visible and match the player named above (never approve an empty pitch, medical cart, random crowd, or clearly different player).
  - WRONG-CLUB / MONTAGE CHECK (FOR CURRENT `{club_name}` PLAYERS & PHOTOSHOPS):
    * REJECT (`is_target_person: false`, `is_clean: false`) ANY photoshop/fan-edit montage putting a player in a fake jersey, pasted club crests, graphic circles, OR a current `{club_name}` player shown wearing an unrelated rival club kit.
    * REJECT if it is an unidentified crowd, bus, building, stadium, cartoon, or wrong person.
Q2 (`is_clean`): Is photo #X clean editorial photography — NO overlaid headline text, NO TV broadcast lower-third/chyron banner, NO pasted cutout club crest/sticker, NO graphic circle/arrow overlays, NO YouTube thumbnail art, NO collage/poster graphics, NO stock watermark, NO photoshop montage?
  - Natural jersey sponsors, match action backgrounds, or distant stadium ad boards are 100% OK.
  - Channel-level forbidden visuals ({forbidden or "TV studio desk, watermark, cutout logos"}) apply to generic/background visuals and `{club_name}` players — NOT to legitimate photos of an external player/coach in their own club's kit when `external_club_in_article` names that club!

Return ONLY valid JSON with an entry for EVERY tile index:
{{
  "results": [
    {{"index": 0, "is_target_person": true, "is_clean": true, "reason": "Clear editorial photo of Hugo Camberos in Chivas match kit, matching transfer target context"}},
    {{"index": 1, "is_target_person": false, "is_clean": false, "reason": "Photoshop montage with pasted club crest"}}
  ]
}}"""

    try:
        raw = call_gemini_vision(
            prompt=prompt,
            api_key=api_key,
            images_b64=[sheet_b64],
            expect_json=True,
            temperature=0.05,
            max_tokens=4096,
            timeout=65,
        )
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
        s, e = cleaned.find("{"), cleaned.rfind("}")
        parsed = json.loads(cleaned[s : e + 1])
        out: dict[int, dict[str, Any]] = {}
        for item in parsed.get("results") or []:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(str(item.get("index")).replace("#", "").strip())
            except Exception:
                continue
            out[idx] = {
                "is_target_person": bool(item.get("is_target_person", False)),
                "is_clean": bool(item.get("is_clean", False)),
                "reason": str(item.get("reason") or "").strip()[:140],
            }
        return out
    except Exception as exc:
        _log(log_cb, f"[Entity Vision] Erro na auditoria em lote ({exc}); aplicando trava conservadora.")
        return {}


def resolve_verified_entities_batch(
    requested_names: list[str],
    preset_slug: str,
    club_profile: dict[str, Any] | None,
    photos_dir: Path,
    dedup_registry: VideoImageDedupRegistry,
    analyze_opencv_fn: Callable[[Image.Image], dict[str, Any]],
    dhash_fn: Callable[[Image.Image], int],
    is_blocked_url_fn: Callable[[str], bool],
    domain_priority_fn: Callable[[str], int],
    config: dict[str, Any] | None = None,
    article_image_urls: list[str] | None = None,
    article_context: str = "",
    log_cb: LogCallback | None = None,
) -> dict[str, dict[str, Any] | None]:
    """
    Resolve em lote uma lista de `subject_name` únicos (máx 4–5 por vídeo):
    1. Checa cache verificado local `assets/cache/entities/<preset_slug>/`.
    2. Para os ausentes no cache, baixa até 4 candidatos (Wikimedia Commons/Wikipedia + Imprensa)
       e valida TODOS em lote no `gemini-3-flash-preview` via Contact Sheet numerado.
    3. Salva aprovados no cache e registra na deduplicação global (`sourceUrl` normalizada + `SHA-256`).
    4. Se nenhum candidato for aprovado para um personagem, retorna `None` (ZERO substituto aleatório!).
    """
    photos_dir.mkdir(parents=True, exist_ok=True)
    tmp_cand_dir = photos_dir / "_entity_candidates"
    tmp_cand_dir.mkdir(parents=True, exist_ok=True)

    prof = club_profile or {}
    club_name = str(prof.get("club_name") or "")
    league = str(prof.get("league") or "LIGA MX")
    lang = str(prof.get("language") or "ES-MX")

    # Deduplica nomes preservando ordem
    unique_names: list[str] = []
    seen_name_keys: set[str] = set()
    for raw_n in requested_names:
        clean_n = re.sub(r"\s+", " ", str(raw_n or "")).strip()
        key = normalize_text(clean_n)
        if len(clean_n) >= 3 and key not in seen_name_keys:
            seen_name_keys.add(key)
            unique_names.append(clean_n)

    resolved: dict[str, dict[str, Any] | None] = {n: None for n in unique_names}
    need_fetch: list[str] = []

    # 1) Primeiro checa cache local verificado de personalidades!
    for name in unique_names:
        cached_list = _load_entity_cache_entries(preset_slug, name)
        picked_cache: dict[str, Any] | None = None
        for entry in cached_list:
            if dedup_registry.is_duplicate(
                source_url=str(entry.get("sourceUrl") or ""),
                raw_sha256=str(entry.get("rawSha256") or ""),
                saved_sha256=str(entry.get("savedSha256") or ""),
                dhash=int(entry.get("dhash") or 0) or None,
            ):
                continue
            picked_cache = entry
            break

        if picked_cache is not None:
            dst = photos_dir / f"entity_{slugify(name, 28)}.jpg"
            shutil.copy2(Path(picked_cache["cachePath"]), dst)
            meta = dict(picked_cache)
            meta["path"] = dst
            meta["mediaType"] = "image"
            meta["subjectName"] = name
            meta["verifiedByVision"] = True
            meta["fromCache"] = True
            dedup_registry.register(
                source_url=str(meta.get("sourceUrl") or ""),
                raw_sha256=str(meta.get("rawSha256") or ""),
                saved_sha256=str(meta.get("savedSha256") or ""),
                dhash=int(meta.get("dhash") or 0) or None,
            )
            resolved[name] = meta
            _log(
                log_cb,
                f"[Entity Cache] ✔ '{name}' -> CACHE VERIFICADO HIT ({meta['width']}x{meta['height']} | origin={meta.get('origin', 'cache')})",
            )
        else:
            need_fetch.append(name)

    if not need_fetch:
        return resolved

    # 2) Para personalidades não cacheadas, coleta candidatos (Wikimedia/Wikipedia + Imprensa + fallback controlado da matéria confiável)
    all_tiles: list[dict[str, Any]] = []
    candidates_by_name: dict[str, list[dict[str, Any]]] = {n: [] for n in need_fetch}
    article_fallbacks = _expand_article_image_candidates(article_image_urls)
    tile_counter = 0

    for name in need_fetch:
        ext_club = _detect_subject_external_club(name, club_name, article_context)
        search_club_label = ext_club or club_name
        _log(log_cb, f"[Entity] Buscando retratos para '{name}' + '{search_club_label}' (Wikimedia/Wikipedia + Imprensa esportiva)...")
        wiki_urls = _search_wikimedia_person_urls(name, club_name=search_club_label, league=league, lang=lang)
        press_urls = _search_press_person_urls(
            subject_name=name,
            club_name=club_name,
            league=league,
            lang=lang,
            is_blocked_url_fn=is_blocked_url_fn,
            domain_priority_fn=domain_priority_fn,
            article_context=article_context,
        )
        # Inclui como fallback controlado as imagens oficiais da própria matéria confiável (ainda passam pelo Vision!)
        combined = wiki_urls + press_urls + article_fallbacks
        local_seen_sha: set[str] = set()
        local_seen_url: set[str] = set()

        for ci, (u, origin) in enumerate(combined):
            if len(candidates_by_name[name]) >= 4:
                break
            nu = normalize_source_url(u)
            if nu in local_seen_url or dedup_registry.is_duplicate(source_url=u):
                continue
            local_seen_url.add(nu)

            cand_path = tmp_cand_dir / f"{slugify(name, 22)}_cand_{ci:02d}.jpg"
            meta = _download_candidate_portrait(
                url=u,
                origin=origin,
                out_jpg=cand_path,
                analyze_opencv_fn=analyze_opencv_fn,
                dhash_fn=dhash_fn,
            )
            if not meta:
                continue
            if meta["rawSha256"] in local_seen_sha or dedup_registry.is_duplicate(
                source_url=meta["sourceUrl"],
                raw_sha256=meta["rawSha256"],
                saved_sha256=meta["savedSha256"],
                dhash=meta["dhash"],
            ):
                cand_path.unlink(missing_ok=True)
                continue
            local_seen_sha.add(meta["rawSha256"])

            tile_obj = {
                "tile_index": tile_counter,
                "subject_name": name,
                "external_club": ext_club,
                "origin": origin,
                "path": cand_path,
                "meta": meta,
            }
            tile_counter += 1
            all_tiles.append(tile_obj)
            candidates_by_name[name].append(tile_obj)

    if not all_tiles:
        for name in need_fetch:
            _log(log_cb, f"[Entity Vision] ✖ '{name}' -> Nenhum candidato HD encontrado; beat usará B-Roll neutro validado.")
        return resolved

    # 3) Auditoria em lote via Contact Sheet numerado no Gemini Vision!
    _log(
        log_cb,
        f"[Entity Vision] Validando {len(all_tiles)} retrato(s) de {len(need_fetch)} personalidade(s) em 1 chamada (`{GEMINI_VISION_MODELS[0]}`)...",
    )
    verdicts = _verify_entity_sheet_gemini_vision(
        tiles=all_tiles,
        club_profile=club_profile,
        config=config,
        save_debug_path=photos_dir / "_entity_contact_sheet.jpg",
        article_context=article_context,
        log_cb=log_cb,
    )

    # 4) Seleciona o melhor retrato aprovado para cada personagem + salva no cache local!
    for name in need_fetch:
        cands = candidates_by_name.get(name) or []
        approved: list[tuple[float, dict[str, Any], str]] = []

        for t in cands:
            ti = t["tile_index"]
            v = verdicts.get(ti) or {"is_target_person": False, "is_clean": False, "reason": "not_evaluated"}
            if v["is_target_person"] and v["is_clean"]:
                m = t["meta"]
                score = float(m.get("sharpness") or 0.0) * 0.25
                if m.get("hasFace"):
                    score += 80.0
                if "wiki" in str(t.get("origin") or ""):
                    score += 35.0
                if m.get("height", 0) >= 900:
                    score += 20.0
                approved.append((score, m, v["reason"]))
                # Salva TODOS os aprovados no cache local para futuras execuções!
                _save_to_entity_cache(preset_slug, name, m, vision_reason=v["reason"])
                _log(
                    log_cb,
                    f"  ✔ '{name}' (#{ti:02d} {t['origin']}): APROVADO — {v['reason']}",
                )
            else:
                _log(
                    log_cb,
                    f"  ✖ '{name}' (#{ti:02d} {t['origin']}): REJEITADO (person={v['is_target_person']}, clean={v['is_clean']}) — {v['reason']}",
                )

        if approved:
            approved.sort(key=lambda x: x[0], reverse=True)
            chosen_meta = None
            chosen_reason = ""
            for _, m, reason in approved:
                if not dedup_registry.is_duplicate(
                    source_url=str(m.get("sourceUrl") or ""),
                    raw_sha256=str(m.get("rawSha256") or ""),
                    saved_sha256=str(m.get("savedSha256") or ""),
                    dhash=int(m.get("dhash") or 0) or None,
                ):
                    chosen_meta = dict(m)
                    chosen_reason = reason
                    break

            if chosen_meta is not None:
                dst = photos_dir / f"entity_{slugify(name, 28)}.jpg"
                shutil.copy2(Path(chosen_meta["path"]), dst)
                chosen_meta["path"] = dst
                chosen_meta["mediaType"] = "image"
                chosen_meta["subjectName"] = name
                chosen_meta["verifiedByVision"] = True
                chosen_meta["visionReason"] = chosen_reason
                chosen_meta["fromCache"] = False
                if chosen_meta.get("hasFace") and chosen_meta.get("height", 0) >= 800 and 22.0 <= float(chosen_meta.get("focusX", 50.0)) <= 78.0:
                    chosen_meta["layoutMode"] = "fullscreen_face"
                dedup_registry.register(
                    source_url=str(chosen_meta.get("sourceUrl") or ""),
                    raw_sha256=str(chosen_meta.get("rawSha256") or ""),
                    saved_sha256=str(chosen_meta.get("savedSha256") or ""),
                    dhash=int(chosen_meta.get("dhash") or 0) or None,
                )
                resolved[name] = chosen_meta
                _log(
                    log_cb,
                    f"[Entity] ✔ '{name}' travado e salvo no cache ({chosen_meta['width']}x{chosen_meta['height']} | origin={chosen_meta['origin']} | mode={chosen_meta['layoutMode']})",
                )
        else:
            _log(
                log_cb,
                f"[Entity] ✖ '{name}' SEM foto aprovada pelo Vision -> removendo subject_name e usando B-Roll neutro validado!",
            )

    # Limpa diretório temporário de candidatos
    shutil.rmtree(tmp_cand_dir, ignore_errors=True)
    return resolved


def resolve_verified_article_fallback_photos(
    article_image_urls: list[str] | None,
    club_profile: dict[str, Any] | None,
    article_title: str,
    photos_dir: Path,
    dedup_registry: VideoImageDedupRegistry,
    analyze_opencv_fn: Callable[[Image.Image], dict[str, Any]],
    dhash_fn: Callable[[Image.Image], int],
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> list[dict[str, Any]]:
    """
    Fallback controlado: baixa fotos editoriais válidas de `article.og_image` / `article.article_images`
    e passa pelo Gemini 2.5 Flash Vision (garantindo clube certo, zero marca d'água e zero tarja de TV)
    para cobrir beats quando um jogador citado não teve retrato individual aprovado.
    """
    cands = _expand_article_image_candidates(article_image_urls)
    if not cands:
        return []
    tmp_dir = photos_dir / "_article_fallback_cands"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[dict[str, Any]] = []
    for idx, (u, origin) in enumerate(cands[:4]):
        u_low = str(u or "").lower()
        if any(tok in u_low for tok in ("chatgpt-", "chatgpt_", "dall-e", "dalle-", "midjourney", "ideogram", "ai-generated", "generada-por-ia", "imagen-ia")):
            continue
        if dedup_registry.is_duplicate(source_url=u):
            continue
        p = tmp_dir / f"art_{idx:02d}.jpg"
        meta = _download_candidate_portrait(
            url=u,
            origin=origin,
            out_jpg=p,
            analyze_opencv_fn=analyze_opencv_fn,
            dhash_fn=dhash_fn,
            min_sharpness=48.0,
        )
        if not meta:
            continue
        if dedup_registry.is_duplicate(
            source_url=meta["sourceUrl"],
            raw_sha256=meta["rawSha256"],
            saved_sha256=meta["savedSha256"],
            dhash=meta["dhash"],
        ):
            p.unlink(missing_ok=True)
            continue
        downloaded.append(
            {
                "tile_index": len(downloaded),
                "subject_name": f"{(club_profile or {}).get('club_name', 'Club')} editorial photo",
                "origin": origin,
                "path": p,
                "meta": meta,
            }
        )

    if not downloaded:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return []

    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return []

    sheet_b64 = _build_entity_contact_sheet_b64(downloaded, save_debug_path=photos_dir / "_article_fallback_sheet.jpg")
    prof = club_profile or {}
    club_name = str(prof.get("club_name") or "Target Club")
    league = str(prof.get("league") or "Sports")
    forbidden = "; ".join(prof.get("forbidden_visuals") or [])
    prompt = f"""You are auditing editorial newsroom photos extracted directly from a trusted {league} article about {club_name}: "{article_title}".
For each numbered tile (#00..#{len(downloaded)-1:02d}), return `"approved": true` ONLY if the photo:
1. Is directly relevant to this article — showing {club_name} OR the main player/club/match explicitly featured in "{article_title}" (e.g. if the article is about Lionel Messi / Inter Miami vs Cruz Azul, clean photos of Messi/Inter Miami or Cruz Azul are BOTH relevant; reject unrelated club ads, random banners, or forbidden visuals: {forbidden}).
2. Is completely clean editorial photography (NO stock watermark, NO giant TV banner/text overlay, NO broken crop cutting off heads, NO graphic poster collage, NO photoshop montage).
3. Also classify `"tone"` as `"sober"` (serious expression, press conference, pensive, match tension), `"festive"` (celebration, trophy, jumping, laughing, cheering), or `"neutral"`.
Return ONLY valid JSON: {{"results": [{{"index": 0, "approved": true, "tone": "neutral", "reason": "..."}}]}}"""

    approved_out: list[dict[str, Any]] = []
    try:
        raw = call_gemini_vision(
            prompt=prompt,
            api_key=api_key,
            images_b64=[sheet_b64],
            expect_json=True,
            temperature=0.05,
            max_tokens=2048,
            timeout=50,
        )
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
        s, e = cleaned.find("{"), cleaned.rfind("}")
        parsed = json.loads(cleaned[s : e + 1])
        verdicts = {int(str(it.get("index")).replace("#", "").strip()): it for it in (parsed.get("results") or []) if isinstance(it, dict)}
        for item in downloaded:
            ti = item["tile_index"]
            v = verdicts.get(ti) or {}
            if v.get("approved"):
                m = dict(item["meta"])
                dst = photos_dir / f"article_verified_{ti:02d}.jpg"
                shutil.copy2(Path(m["path"]), dst)
                m["path"] = dst
                m["mediaType"] = "image"
                m["verifiedByVision"] = True
                m["fromCache"] = False
                m["fromArticle"] = True
                m["subjectName"] = f"{club_name} (Matéria)"
                tone_v = str(v.get("tone") or "neutral").strip().lower()
                m["emotionalTone"] = tone_v if tone_v in ("sober", "festive", "neutral") else "neutral"
                m["visionReason"] = str(v.get("reason") or "")[:120]
                dedup_registry.register(
                    source_url=str(m.get("sourceUrl") or ""),
                    raw_sha256=str(m.get("rawSha256") or ""),
                    saved_sha256=str(m.get("savedSha256") or ""),
                    dhash=int(m.get("dhash") or 0) or None,
                )
                approved_out.append(m)
                _log(log_cb, f"[Article Fallback] ✔ Foto oficial da matéria aprovada pelo Vision (#{ti:02d} • {m['width']}x{m['height']} • tone={m['emotionalTone']}): {m['visionReason']}")
            else:
                _log(log_cb, f"[Article Fallback] ✖ Foto da matéria rejeitada pelo Vision (#{ti:02d}): {v.get('reason', '')}")
    except Exception as exc:
        _log(log_cb, f"[Article Fallback] Aviso na auditoria Vision ({exc}).")

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return approved_out


def _build_editorial_topic_query(
    beat_text: str,
    beat_image_query: str,
    club_name: str,
    league: str,
    is_en: bool,
) -> tuple[str, str]:
    """
    Constrói uma query limpa de foto editorial esportiva + rótulo curto para `preview_grid.jpg`
    a partir do conteúdo real do beat (rivais, torneios, troféus, estádios ou momento do clube).
    """
    norm = normalize_text(f"{beat_text} {beat_image_query}")
    # Mapeamento de temas/rivais/competições concretos para queries editoriais de alto acerto
    specific_topics: tuple[tuple[tuple[str, ...], str, str], ...] = (
        (("pumas", "ciudad universitaria", " cu "), f'"{club_name}" vs Pumas UNAM Estadio Olimpico match photo Liga MX', "vs Pumas"),
        (("toluca", "campeon de campeones"), f'"{club_name}" Toluca Campeon de Campeones trophy match photo Liga MX', "Campeón de Campeones"),
        (("chivas", "rebano", "guadalajara"), f'"{club_name}" vs Chivas Guadalajara final match photo Liga MX', "vs Chivas"),
        (("america", "aguilas", "clasico joven"), f'"{club_name}" vs Club America Clasico Joven match photo Liga MX', "vs América"),
        (("inter miami", "campeones cup"), f'"{club_name}" Inter Miami Campeones Cup match photo', "Inter Miami"),
        (("leagues cup",), f'"{club_name}" Leagues Cup match photo', "Leagues Cup"),
        (("concachampions", "concacaf", "vancouver"), f'"{club_name}" Concacaf Champions Cup trophy match photo', "Concachampions"),
        (("bicampeon", "bicampeonato", "once estrellas", "11 estrellas", "decima", "trofeo"), f'"{club_name}" Liga MX champion trophy celebration photo', "Título / Trofeo"),
        (("tricampeon", "2027", "clausura"), f'"{club_name}" Liga MX match action players stadium photo', "Liga MX"),
        (("penales", "once pasos"), f'"{club_name}" penalty shootout goalkeeper match photo Liga MX', "Penales"),
        (("ciudad de los deportes", "azteca", "estadio"), f'"{club_name}" Estadio Ciudad de los Deportes stadium night photo', "Estadio"),
        (("noria", "entrenamiento", "plantel", "directiva"), f'"{club_name}" La Noria training pitch players photo Liga MX', "La Noria"),
        (("aficion", "grada", "hinchada", "sangre azul"), f'"{club_name}" fans stadium crowd flags photo Liga MX', "Afición"),
    )
    for triggers, q_tpl, lbl in specific_topics:
        if any(tr in f" {norm} " for tr in triggers):
            return q_tpl, lbl

    # Fallback limpo usando a `image_query` do próprio beat ancorada no clube/liga
    clean_iq = re.sub(r"\s+", " ", str(beat_image_query or "")).strip()
    if len(clean_iq) >= 8:
        q_out = f"{clean_iq} {'photo' if is_en else 'foto'}"
        return q_out, club_name or "Editorial"
    return (
        f'"{club_name}" {league} match action photo' if is_en else f'"{club_name}" {league} partido estadio foto',
        club_name or "Editorial",
    )


def resolve_contextual_editorial_photos(
    beat_specs: list[dict[str, Any]],
    club_profile: dict[str, Any] | None,
    article_title: str,
    photos_dir: Path,
    dedup_registry: VideoImageDedupRegistry,
    analyze_opencv_fn: Callable[[Image.Image], dict[str, Any]],
    dhash_fn: Callable[[Image.Image], int],
    is_blocked_url_fn: Callable[[str], bool],
    domain_priority_fn: Callable[[str], int],
    config: dict[str, Any] | None = None,
    max_photos: int = 8,
    log_cb: LogCallback | None = None,
) -> dict[int, dict[str, Any]]:
    """
    Coleta e audita em lote (1 chamada Gemini Vision Contact Sheet) fotos editoriais frescas de imprensa esportiva
    para os temas/rivais/estádios/troféus citados nos beats, viabilizando o mix híbrido ~50% Foto + ~50% Vídeo
    e impedindo que clipes em cooldown passem de 30% do vídeo!
    Retorna `{beat_index: photo_meta}` (cada foto com `layoutMode='framed_cinema'` para Ken Burns no Remotion).
    """
    if not beat_specs or DDGS is None or max_photos <= 0:
        return {}

    prof = club_profile or {}
    club_name = str(prof.get("club_name") or "Sports Club")
    league = str(prof.get("league") or "LIGA MX")
    lang = str(prof.get("language") or "ES-MX")
    is_en = lang.lower().startswith("en")
    region = "us-en" if is_en else "mx-es"
    forbidden = "; ".join(prof.get("forbidden_visuals") or [])

    tmp_dir = photos_dir / "_contextual_editorial_cands"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # Deduplica queries repetidas entre beats mas preserva o mapeamento por `beat_index`
    selected_specs = beat_specs[: max(max_photos + 2, 10)]
    tiles: list[dict[str, Any]] = []
    specs_by_beat: dict[int, dict[str, Any]] = {}
    local_seen_urls: set[str] = set()
    local_seen_shas: set[str] = set()
    query_cache: dict[str, list[str]] = {}

    for spec in selected_specs:
        bi = int(spec["beat_index"])
        specs_by_beat[bi] = spec
        q_base, lbl = _build_editorial_topic_query(
            beat_text=str(spec.get("text") or ""),
            beat_image_query=str(spec.get("image_query") or ""),
            club_name=club_name,
            league=league,
            is_en=is_en,
        )
        q_full = f"{q_base} -youtube -thumbnail -meme -logo -escudo -photoshop -montaje -collage -infografia"
        q_key = normalize_text(q_base)

        if q_key not in query_cache:
            urls_q: list[tuple[int, str]] = []
            try:
                with DDGS() as ddgs:
                    res = (
                        ddgs.images(query=q_full, region=region, size="Large", type_image="photo", max_results=10, safesearch="moderate")
                        if _DDGS_NEW_API
                        else ddgs.images(keywords=q_full, region=region, size="Large", type_image="photo", max_results=10, safesearch="moderate")
                    )
                for item in res or []:
                    u = str(item.get("image") or "").strip()
                    if not u or is_blocked_url_fn(u):
                        continue
                    w = int(item.get("width") or 0)
                    h = int(item.get("height") or 0)
                    if w and h and not ((w >= 850 and h >= 500) or (h >= 850 and w >= 500)):
                        continue
                    blob = normalize_text(f"{item.get('title') or ''} {u}")
                    if any(
                        bad in blob
                        for bad in (
                            "youtube", "tiktok", "thumbnail", "miniatura", "meme", "collage",
                            "infografia", "photoshop", "montaje", "chatgpt", "dall-e", "midjourney",
                            "ai-generated", "vector", "clipart", "escudo", "wallpaper",
                        )
                    ):
                        continue
                    sc = domain_priority_fn(u) * 10 + (6 if (w >= 1200 or h >= 1200) else 0)
                    urls_q.append((sc, u))
            except Exception:
                pass
            urls_q.sort(key=lambda x: x[0], reverse=True)
            query_cache[q_key] = [u for _, u in urls_q[:8]]

        cand_urls = query_cache.get(q_key) or []
        got_for_beat = 0
        for ci, u in enumerate(cand_urls):
            if got_for_beat >= 2:
                break
            nu = normalize_source_url(u)
            if nu in local_seen_urls or dedup_registry.is_duplicate(source_url=u):
                continue
            local_seen_urls.add(nu)
            out_p = tmp_dir / f"ctx_b{bi:02d}_{ci:02d}.jpg"
            meta = _download_candidate_portrait(
                url=u,
                origin="article_trusted",  # aceita editorial HD >= 750x420
                out_jpg=out_p,
                analyze_opencv_fn=analyze_opencv_fn,
                dhash_fn=dhash_fn,
                min_sharpness=48.0,
            )
            if not meta:
                continue
            if meta["rawSha256"] in local_seen_shas or dedup_registry.is_duplicate(
                source_url=meta["sourceUrl"],
                raw_sha256=meta["rawSha256"],
                saved_sha256=meta["savedSha256"],
                dhash=meta["dhash"],
            ):
                out_p.unlink(missing_ok=True)
                continue
            local_seen_shas.add(meta["rawSha256"])
            tiles.append(
                {
                    "tile_index": len(tiles),
                    "beat_index": bi,
                    "subject_name": f"{lbl}",
                    "is_serious": bool(spec.get("is_serious", False)),
                    "beat_text": str(spec.get("text") or "")[:100],
                    "origin": "contextual_press",
                    "path": out_p,
                    "meta": meta,
                }
            )
            got_for_beat += 1

    if not tiles:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {}

    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return {}

    sheet_b64 = _build_entity_contact_sheet_b64(tiles, save_debug_path=photos_dir / "_contextual_editorial_sheet.jpg")
    manifest = "\n".join(
        f"  - Photo #{t['tile_index']:02d}: Topic = \"{t['subject_name']}\" | Serious/Defeat Beat = {t['is_serious']} | Context: \"{t['beat_text']}\""
        for t in tiles
    )
    prompt = f"""You are auditing candidate editorial sports press photos for a {club_name} ({league}) news video: "{article_title}".
For each numbered tile (#00..#{len(tiles)-1:02d}):
{manifest}

APPROVAL RULES (STRICT):
1. Set `"approved": true` ONLY if the photo is clean, crisp, real contemporary color sports photojournalism matching the topic/teams/stadium in the manifest.
2. REJECT (`"approved": false`) ANY photo with: stock watermarks, TV broadcast lower-third banners, overlaid headline text, poster/collage graphics, AI-generated look, black-and-white / vintage historical archive photos, empty logo/crest graphics, broken head crops, or forbidden visuals ({forbidden}).
3. Classify `"tone"` honestly as `"sober"` (serious expression, defeat, press conference, moody stadium), `"festive"` (celebration, lifting trophy, laughing/smiling, jumping crowd), or `"neutral"` (normal match action, wide stadium, training).
4. If `Serious/Defeat Beat = True`, REJECT (`"approved": false`) any `"festive"` photo showing players laughing/celebrating/lifting trophies!

Return ONLY valid JSON covering EVERY tile index:
{{"results": [{{"index": 0, "approved": true, "tone": "neutral", "reason": "Clean match action photo"}}]}}"""

    _log(
        log_cb,
        f"[Editorial Hybrid] Auditando {len(tiles)} foto(s) editorial(is) contextual(is) em 1 chamada Vision (`{GEMINI_VISION_MODELS[0]}`)...",
    )
    approved_by_beat: dict[int, dict[str, Any]] = {}
    try:
        raw = call_gemini_vision(
            prompt=prompt,
            api_key=api_key,
            images_b64=[sheet_b64],
            expect_json=True,
            temperature=0.05,
            max_tokens=4096,
            timeout=55,
        )
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE)
        s, e = cleaned.find("{"), cleaned.rfind("}")
        parsed = json.loads(cleaned[s : e + 1])
        verdicts = {
            int(str(it.get("index")).replace("#", "").strip()): it
            for it in (parsed.get("results") or [])
            if isinstance(it, dict)
        }
        # Agrupa aprovadas por beat_index e escolhe a mais nítida de cada beat (até `max_photos`)
        by_beat_ok: dict[int, list[tuple[float, dict[str, Any]]]] = {}
        for t in tiles:
            ti = t["tile_index"]
            v = verdicts.get(ti) or {}
            if not v.get("approved"):
                continue
            tone_v = str(v.get("tone") or "neutral").strip().lower()
            if tone_v not in ("sober", "festive", "neutral"):
                tone_v = "neutral"
            if t["is_serious"] and tone_v == "festive":
                continue
            m = dict(t["meta"])
            m["emotionalTone"] = tone_v
            m["visionReason"] = str(v.get("reason") or "")[:120]
            m["subjectName"] = t["subject_name"]
            sc = float(m.get("sharpness") or 0.0) * 0.3 + (40.0 if m.get("width", 0) >= 1000 else 0.0) + (20.0 if m.get("hasFace") else 0.0)
            by_beat_ok.setdefault(t["beat_index"], []).append((sc, m))

        for spec in selected_specs:
            if len(approved_by_beat) >= max_photos:
                break
            bi = int(spec["beat_index"])
            cands_b = by_beat_ok.get(bi) or []
            if not cands_b:
                continue
            cands_b.sort(key=lambda x: x[0], reverse=True)
            chosen_m = None
            for _, m in cands_b:
                if not dedup_registry.is_duplicate(
                    source_url=str(m.get("sourceUrl") or ""),
                    raw_sha256=str(m.get("rawSha256") or ""),
                    saved_sha256=str(m.get("savedSha256") or ""),
                    dhash=int(m.get("dhash") or 0) or None,
                ):
                    chosen_m = dict(m)
                    break
            if chosen_m is None:
                continue
            dst = photos_dir / f"editorial_beat_{bi:02d}.jpg"
            shutil.copy2(Path(chosen_m["path"]), dst)
            chosen_m["path"] = dst
            chosen_m["mediaType"] = "image"
            chosen_m["layoutMode"] = "framed_cinema"
            chosen_m["verifiedByVision"] = True
            chosen_m["fromCache"] = False
            chosen_m["fromEditorialHybrid"] = True
            dedup_registry.register(
                source_url=str(chosen_m.get("sourceUrl") or ""),
                raw_sha256=str(chosen_m.get("rawSha256") or ""),
                saved_sha256=str(chosen_m.get("savedSha256") or ""),
                dhash=int(chosen_m.get("dhash") or 0) or None,
            )
            approved_by_beat[bi] = chosen_m
            _log(
                log_cb,
                f"  ✔ [Editorial Hybrid] Beat #{bi + 1:02d} ({chosen_m['subjectName']} • tone={chosen_m['emotionalTone']} • {chosen_m['width']}x{chosen_m['height']}): {chosen_m['visionReason'][:72]}",
            )
    except Exception as exc:
        _log(log_cb, f"[Editorial Hybrid] Aviso na auditoria Vision ({exc}).")

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return approved_by_beat
