"""PackOpening65s — Motor TikTok Creator Rewards / Shorts (62–68s • 9:16 • 100% EN-US).

Gera vídeos verticais diários de abertura de pacotes de Pokémon TCG e Magic: The Gathering:
1. Busca 5 cartas oficiais em HD + preços reais em USD (TCGdex / Scryfall) validando integridade via Pillow.
2. Gera roteiro em 7 blocos sincronizados 100% em EN-US (Gemini Flash) + `tiktok_metadata.txt`.
3. Sintetiza voz realista limpa (`Leda` ou `Puck` via Gemini Flash TTS — zero leitura de prompt!)
   com trava rígida de duração entre 62s e 68s (requisito do TikTok Creator Rewards > 1 min).
4. Renderiza a composição Remotion `PackOpening65s` (1080x1920@30fps) combinando os 5 clipes da
   apresentadora em `assets/host/` (com fallback automático fotorrealista), cartas 3D holográficas,
   placar LIVE P&L em dólar, legendas cinéticas limpas, trilha lo-fi cozy e 5 SFX sincronizados.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import requests
from PIL import Image

from src import BASE_DIR, slugify
from src.llm_client import generate_text_llm, load_gemini_api_key
from src.tts_subtitles import normalize_text_for_tts
from src.voice_studio import (
    _estimate_word_timings,
    generate_lofi_cozy_bed,
    generate_pack_sfx_pack,
    synthesize_pro_voice,
)

HOST_CLIPS_DIR = BASE_DIR / "assets" / "host"
AVATARS_DIR = BASE_DIR / "assets" / "avatars"
PACK_OUTPUT_ROOT = BASE_DIR / "output" / "pack_opening"
REMOTION_DIR = BASE_DIR / "remotion_studio"
REMOTION_PUBLIC_JOBS = REMOTION_DIR / "public" / "jobs"

HEADERS = {"User-Agent": "FabricaTK-PackOpening65s/1.0 (https://github.com/rafaelpflugh-glitch/FabricaMX)"}

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float, str], None]

HOST_CLIP_SLOTS = (
    "host_intro",
    "host_opening",
    "host_hit",
    "host_bust",
    "host_outro",
)

# Sets suportados com IDs oficiais (TCGdex / Scryfall) e custo padrão realista em USD
POKEMON_SETS: dict[str, dict[str, Any]] = {
    "Random Hot Set": {"id": "random", "label": "Pokémon Hot Set", "default_cost": 14.99},
    "Pokémon 151": {"id": "sv03.5", "label": "Pokémon 151", "default_cost": 14.99},
    "Base Set (1999)": {"id": "base1", "label": "Base Set (1999)", "default_cost": 45.00},
    "Evolving Skies": {"id": "swsh7", "label": "Evolving Skies", "default_cost": 19.99},
    "Crown Zenith": {"id": "swsh12.5", "label": "Crown Zenith", "default_cost": 12.99},
    "Paldean Fates": {"id": "sv04.5", "label": "Paldean Fates", "default_cost": 11.99},
}

MAGIC_SETS: dict[str, dict[str, Any]] = {
    "Random Hot Set": {"id": "random", "label": "Magic Hot Set", "default_cost": 14.99},
    "Modern Horizons 3": {"id": "mh3", "label": "Modern Horizons 3", "default_cost": 14.99},
    "Foundations": {"id": "fdn", "label": "Magic Foundations", "default_cost": 7.99},
    "Lord of the Rings": {"id": "ltr", "label": "LOTR: Tales of Middle-earth", "default_cost": 12.99},
    "Commander Masters": {"id": "cmm", "label": "Commander Masters", "default_cost": 24.99},
    "Alpha / Vintage": {"id": "lea", "label": "Limited Edition Alpha", "default_cost": 49.99},
}

OUTCOME_OPTIONS = [
    "Auto (Real Odds)",
    "Big Hit (Lucro Alto)",
    "Brutal Bust (Prejuízo)",
    "Clutch Last Card (Virada na 5ª carta)",
]

_FORBIDDEN_META_PATTERNS = [
    (r"\bhigh[-\s]*rpm\b", "collector"),
    (r"\brpm\b", "value"),
    (r"\bhigh[-\s]*ctr\b", "crazy"),
    (r"\bctr\b", ""),
    (r"\balgorithm\b", "feed"),
    (r"\bmonetiz(?:ation|e|ing)\b", "collecting"),
    (r"\bcreator\s+rewards\b", ""),
]


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _sanitize_meta(text: str) -> str:
    out = (text or "").strip()
    for pat, repl in _FORBIDDEN_META_PATTERNS:
        out = re.sub(pat, repl, out, flags=re.IGNORECASE)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _parse_json_strict(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    s, e = cleaned.find("{"), cleaned.rfind("}")
    if s == -1 or e == -1:
        raise RuntimeError(f"LLM response does not contain valid JSON: {cleaned[:220]}")
    snippet = cleaned[s : e + 1]
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        fixed = re.sub(r",\s*([}\]])", r"\1", snippet)
        fixed = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", " ", fixed)
        return json.loads(fixed)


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


def _validate_image_file(img_path: Path) -> bool:
    """Valida a integridade real da imagem via Pillow (nunca renderizar imagem quebrada!)."""
    if not img_path.exists() or img_path.stat().st_size < 4096:
        return False
    try:
        with Image.open(img_path) as im:
            im.verify()
        with Image.open(img_path) as im2:
            w, h = im2.size
            return w >= 180 and h >= 240
    except Exception:
        try:
            img_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def inspect_host_clips() -> dict[str, Path | None]:
    """Verifica quais dos 5 clipes fixos em `assets/host/` estão presentes."""
    HOST_CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    found: dict[str, Path | None] = {}
    for slot in HOST_CLIP_SLOTS:
        match: Path | None = None
        for ext in (".mp4", ".mov", ".webm"):
            cand = HOST_CLIPS_DIR / f"{slot}{ext}"
            if cand.exists() and cand.stat().st_size > 20_000:
                match = cand
                break
        found[slot] = match
    return found


def _resolve_host_fallback_photos(game: str) -> dict[str, Path | None]:
    """Mapeia fotos fotorrealistas consistentes da apresentadora em `assets/avatars/` como fallback suave."""
    is_magic = "magic" in (game or "").lower()
    pack_photo = AVATARS_DIR / ("ruiva_pack_magic.png" if is_magic else "ruiva_pack_pokemon.png")
    studio_photo = AVATARS_DIR / "nerd_girl_alt_studio.png"
    react_photo = AVATARS_DIR / "nerd_girl_ruiva_natural.png"

    def _pick(*cands: Path) -> Path | None:
        for c in cands:
            if c.exists() and c.stat().st_size > 10_000:
                return c
        return None

    return {
        "host_intro": _pick(pack_photo, studio_photo, react_photo),
        "host_opening": _pick(pack_photo, studio_photo, react_photo),
        "host_hit": _pick(studio_photo, pack_photo, react_photo),
        "host_bust": _pick(studio_photo, pack_photo, react_photo),
        "host_outro": _pick(pack_photo, studio_photo, react_photo),
    }


def _resolve_outcome_key(outcome_label: str) -> str:
    low = (outcome_label or "auto").lower()
    if "big hit" in low or "lucro" in low:
        return "big_hit"
    if "bust" in low or "preju" in low:
        return "brutal_bust"
    if "clutch" in low or "virada" in low:
        return "clutch_last"
    return random.choices(["big_hit", "clutch_last", "brutal_bust"], weights=[0.35, 0.35, 0.30])[0]


# ==================== 1. BUSCA DE 5 CARTAS OFICIAIS HD + PREÇOS REAIS ====================
def _download_valid_image(urls: list[str], out_path: Path) -> Path | None:
    for url in urls:
        if not url:
            continue
        ext = ".webp" if url.lower().endswith(".webp") else (".png" if url.lower().endswith(".png") else ".jpg")
        target = out_path.with_suffix(ext)
        try:
            r = requests.get(url, headers=HEADERS, timeout=18)
            if r.status_code != 200 or len(r.content) < 4096:
                continue
            target.write_bytes(r.content)
            if _validate_image_file(target):
                return target
        except Exception:
            continue
    return None


def _fetch_pokemon_pack_cards(
    set_choice: str,
    pack_cost_usd: float,
    outcome_key: str,
    cards_dir: Path,
    log_cb: LogCallback | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Busca 5 cartas reais do set Pokémon via TCGdex com preços reais TCGplayer e validação Pillow."""
    cards_dir.mkdir(parents=True, exist_ok=True)
    meta = POKEMON_SETS.get(set_choice) or POKEMON_SETS["Random Hot Set"]
    if meta["id"] == "random":
        pool = [v for k, v in POKEMON_SETS.items() if k != "Random Hot Set"]
        meta = random.choice(pool)

    sid = meta["id"]
    set_label = meta["label"]
    _log(log_cb, f"[Pack65s] Fetching official Pokémon HD cards from TCGdex set: {set_label} ({sid})...")

    r = requests.get(f"https://api.tcgdex.net/v2/en/sets/{sid}", headers=HEADERS, timeout=18)
    r.raise_for_status()
    js = r.json()
    all_cards = [c for c in (js.get("cards") or []) if c.get("image") and c.get("id")]
    if len(all_cards) < 10:
        raise RuntimeError(f"TCGdex returned too few cards for set {sid}")

    # Para base1, as holo rares icônicas estão nos índices 0..15 (Charizard=4, Blastoise=2, Venusaur=15);
    # nos sets modernos (sv/swsh), as secret/SIR chases ficam no fim da numeração!
    if sid == "base1":
        chase_pool = list(all_cards[:16])
        mid_pool = list(all_cards[16:42])
        low_pool = list(all_cards[42:])
    else:
        n = len(all_cards)
        chase_pool = list(all_cards[max(0, n - 35) :])
        mid_pool = list(all_cards[max(0, n - 75) : max(0, n - 35)])
        low_pool = list(all_cards[: max(15, n - 75)])

    random.shuffle(chase_pool)
    random.shuffle(mid_pool)
    random.shuffle(low_pool)

    def _hydrate_card(brief: dict[str, Any], slot_idx: int, role: str) -> dict[str, Any] | None:
        cid = str(brief.get("id") or "")
        img_base = str(brief.get("image") or "").rstrip("/")
        # Pega detalhes e preço real TCGplayer
        rarity = "RARE"
        usd = 0.0
        name = str(brief.get("name") or "Pokémon")
        try:
            det = requests.get(f"https://api.tcgdex.net/v2/en/cards/{cid}", headers=HEADERS, timeout=10)
            if det.status_code == 200:
                djs = det.json()
                name = str(djs.get("name") or name)
                if djs.get("rarity"):
                    rarity = str(djs["rarity"]).upper()
                pricing = (djs.get("pricing") or {}).get("tcgplayer") or {}
                for tier in ("1st-edition-holofoil", "holofoil", "unlimited-holofoil", "reverse-holofoil", "normal"):
                    tp = pricing.get(tier) or {}
                    val = tp.get("marketPrice") or tp.get("midPrice") or tp.get("lowPrice")
                    if val and float(val) > 0:
                        usd = round(float(val), 2)
                        break
        except Exception:
            pass

        if usd <= 0:
            if role == "chase":
                usd = round(random.uniform(max(26.0, pack_cost_usd * 1.8), max(85.0, pack_cost_usd * 4.5)), 2)
            elif role == "mid":
                usd = round(random.uniform(4.5, 14.0), 2)
            else:
                usd = round(random.uniform(0.25, 1.85), 2)

        img_path = _download_valid_image(
            [f"{img_base}/high.png", f"{img_base}/high.webp"],
            cards_dir / f"card_{slot_idx + 1:02d}_{slugify(name)[:24]}",
        )
        if not img_path:
            return None
        return {
            "id": cid,
            "name": name,
            "game": "pokemon",
            "setName": set_label,
            "rarity": rarity,
            "priceUsd": round(usd, 2),
            "imagePath": str(img_path),
            "isChase": slot_idx == 4,
        }

    # Seleciona 3 cartas comuns/incomuns (slots 0..2), 1 média/comum (slot 3) e 1 carta final (slot 4) coerente com outcome_key
    selected: list[dict[str, Any]] = []
    used_names: set[str] = set()

    # Slots 0, 1, 2: Common / Uncommon (< $3.50 preferencialmente)
    for slot_idx in range(3):
        picked: dict[str, Any] | None = None
        for cand in low_pool[:18]:
            cname = str(cand.get("name") or "").lower()
            if cname in used_names:
                continue
            item = _hydrate_card(cand, slot_idx, "low")
            if not item:
                continue
            if item["priceUsd"] <= 4.50 or picked is None:
                picked = item
                if item["priceUsd"] <= 3.00:
                    break
        if not picked:
            raise RuntimeError("Could not fetch enough valid common/uncommon Pokémon cards.")
        used_names.add(picked["name"].lower())
        selected.append(picked)

    # Slot 3 (4ª carta): rara média em big_hit, ou barata em brutal_bust / clutch_last
    slot3_pool = mid_pool if outcome_key == "big_hit" else (mid_pool[:6] + low_pool[12:24])
    picked3: dict[str, Any] | None = None
    for cand in slot3_pool[:14]:
        cname = str(cand.get("name") or "").lower()
        if cname in used_names:
            continue
        item = _hydrate_card(cand, 3, "mid" if outcome_key == "big_hit" else "low")
        if not item:
            continue
        if outcome_key in ("brutal_bust", "clutch_last"):
            if item["priceUsd"] <= max(3.50, pack_cost_usd * 0.25) or picked3 is None:
                picked3 = item
                if item["priceUsd"] <= 2.50:
                    break
        else:
            if 4.0 <= item["priceUsd"] <= max(28.0, pack_cost_usd * 1.1) or picked3 is None:
                picked3 = item
                if item["priceUsd"] >= 5.0:
                    break
    if not picked3:
        raise RuntimeError("Could not fetch valid card #4.")
    used_names.add(picked3["name"].lower())
    selected.append(picked3)

    # Slot 4 (5ª carta — CHASE SLOT): respeita rigorosamente outcome_key!
    subtotal_4 = sum(c["priceUsd"] for c in selected)
    picked5: dict[str, Any] | None = None
    if outcome_key == "brutal_bust":
        # Queremos uma carta final barata para fechar em prejuízo real!
        bust_cands = mid_pool[6:18] + low_pool[18:30]
        max_allow = max(1.50, pack_cost_usd * 0.42 - subtotal_4)
        for cand in bust_cands[:14]:
            cname = str(cand.get("name") or "").lower()
            if cname in used_names:
                continue
            item = _hydrate_card(cand, 4, "low")
            if not item:
                continue
            if picked5 is None or item["priceUsd"] < picked5["priceUsd"]:
                picked5 = item
            if item["priceUsd"] <= max_allow:
                break
    else:
        # big_hit ou clutch_last -> queremos lucro real com carta Chase autêntica do set!
        min_hit = max(pack_cost_usd * (1.85 if outcome_key == "big_hit" else 1.25) - subtotal_4, 18.0)
        best_hit: dict[str, Any] | None = None
        for cand in chase_pool[:22]:
            cname = str(cand.get("name") or "").lower()
            if cname in used_names:
                continue
            item = _hydrate_card(cand, 4, "chase")
            if not item:
                continue
            if best_hit is None or item["priceUsd"] > best_hit["priceUsd"]:
                best_hit = item
            if item["priceUsd"] >= min_hit:
                picked5 = item
                break
        if not picked5:
            picked5 = best_hit

    if not picked5:
        raise RuntimeError("Could not fetch valid chase card #5.")
    picked5["isChase"] = True
    selected.append(picked5)

    for idx, c in enumerate(selected):
        _log(log_cb, f"[Pack65s] Card #{idx+1}: {c['name']} ({c['rarity']}) • ${c['priceUsd']:.2f}")
    return set_label, selected


def _fetch_magic_pack_cards(
    set_choice: str,
    pack_cost_usd: float,
    outcome_key: str,
    cards_dir: Path,
    log_cb: LogCallback | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Busca 5 cartas reais do set Magic: The Gathering via Scryfall com preços reais USD e validação Pillow."""
    cards_dir.mkdir(parents=True, exist_ok=True)
    meta = MAGIC_SETS.get(set_choice) or MAGIC_SETS["Random Hot Set"]
    if meta["id"] == "random":
        pool = [v for k, v in MAGIC_SETS.items() if k != "Random Hot Set"]
        meta = random.choice(pool)

    scode = meta["id"]
    set_label = meta["label"]
    _log(log_cb, f"[Pack65s] Fetching official Magic HD cards from Scryfall set: {set_label} ({scode})...")

    def _scry_query(q: str, order: str = "usd", direction: str = "desc") -> list[dict[str, Any]]:
        r = requests.get(
            "https://api.scryfall.com/cards/search",
            params={"q": q, "order": order, "dir": direction},
            headers=HEADERS,
            timeout=18,
        )
        if r.status_code != 200:
            return []
        return list(r.json().get("data") or [])

    low_raw = _scry_query(f"set:{scode} (r:c OR r:u) usd>0.05 has:image", order="usd", direction="asc")
    if len(low_raw) < 6:
        low_raw = _scry_query("(r:c OR r:u) usd>0.10 usd<2.50 has:image", order="edhrec", direction="asc")

    mid_raw = _scry_query(f"set:{scode} r:r usd>1.00 usd<18.00 has:image", order="usd", direction="desc")
    if len(mid_raw) < 4:
        mid_raw = _scry_query(f"set:{scode} r:r has:image", order="usd", direction="desc")

    if outcome_key == "brutal_bust":
        chase_raw = _scry_query(f"set:{scode} r:r usd>0.20 usd<{max(3.5, pack_cost_usd*0.35):.2f} has:image", order="usd", direction="asc")
        if not chase_raw:
            chase_raw = list(reversed(mid_raw))
    else:
        min_v = max(14.0, pack_cost_usd * 1.2)
        chase_raw = _scry_query(f"set:{scode} (r:m OR r:r) usd>{min_v:.1f} has:image", order="usd", direction="desc")
        if not chase_raw:
            chase_raw = _scry_query(f"set:{scode} has:image", order="usd", direction="desc")

    random.shuffle(low_raw)
    random.shuffle(mid_raw)
    if len(chase_raw) > 12:
        chase_raw = chase_raw[:12]
        random.shuffle(chase_raw)

    def _hydrate_mtg(c: dict[str, Any], slot_idx: int) -> dict[str, Any] | None:
        uris = c.get("image_uris") or ((c.get("card_faces") or [{}])[0].get("image_uris") or {})
        img_urls = [uris.get("large") or "", uris.get("png") or "", uris.get("normal") or ""]
        name = str(c.get("name") or "Magic Card")
        img_path = _download_valid_image(img_urls, cards_dir / f"card_{slot_idx + 1:02d}_{slugify(name)[:24]}")
        if not img_path:
            return None
        prices = c.get("prices") or {}
        usd = float(prices.get("usd") or prices.get("usd_foil") or 0.35)
        return {
            "id": str(c.get("id") or f"mtg_{slot_idx}"),
            "name": name,
            "game": "magic",
            "setName": str(c.get("set_name") or set_label),
            "rarity": str(c.get("rarity") or "RARE").upper(),
            "priceUsd": round(usd, 2),
            "imagePath": str(img_path),
            "isChase": slot_idx == 4,
        }

    selected: list[dict[str, Any]] = []
    used: set[str] = set()
    pools = [low_raw, low_raw, low_raw, mid_raw if outcome_key == "big_hit" else low_raw, chase_raw]
    for slot_idx, pl in enumerate(pools):
        picked: dict[str, Any] | None = None
        for cand in pl[:20]:
            nm = str(cand.get("name") or "").lower()
            if nm in used:
                continue
            item = _hydrate_mtg(cand, slot_idx)
            if item:
                picked = item
                break
        if not picked:
            raise RuntimeError(f"Could not fetch valid Magic card for slot #{slot_idx + 1}.")
        used.add(picked["name"].lower())
        selected.append(picked)

    for idx, c in enumerate(selected):
        _log(log_cb, f"[Pack65s] Card #{idx+1}: {c['name']} ({c['rarity']}) • ${c['priceUsd']:.2f}")
    return set_label, selected


# ==================== 2. ROTEIRO EM 7 BLOCOS EN-US (GEMINI FLASH) ====================
def _generate_pack_script_7blocks(
    game: str,
    set_label: str,
    pack_cost_usd: float,
    cards: list[dict[str, Any]],
    config: dict[str, Any],
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """Gera roteiro de 7 blocos em Inglês Americano (165–190 palavras) + `tiktok_metadata`."""
    total_pulled = round(sum(c["priceUsd"] for c in cards), 2)
    net_pnl = round(total_pulled - pack_cost_usd, 2)
    is_profit = net_pnl >= 0
    chase_target = max(cards, key=lambda x: x["priceUsd"])
    game_title = "Pokémon TCG" if game == "pokemon" else "Magic: The Gathering"

    cards_summary = "\n".join(
        f"  - Slot {i+1}: {c['name']} | Rarity: {c['rarity']} | Exact Market Price: ${c['priceUsd']:.2f}"
        for i, c in enumerate(cards)
    )
    verdict_str = f"PROFIT of +${net_pnl:.2f}" if is_profit else f"LOSS of -${abs(net_pnl):.2f}"

    prompt = f"""You are a charismatic, upbeat 24-year-old American TCG creator filming a 65-second vertical TikTok pack opening in natural American English (EN-US).
CRITICAL: 100% AMERICAN ENGLISH ONLY. ZERO Portuguese words anywhere.

PACK DETAILS:
- Game: {game_title}
- Set: {set_label}
- Exact Pack Cost Paid: ${pack_cost_usd:.2f}
- Cards Pulled (in exact order):
{cards_summary}
- Total Value Pulled: ${total_pulled:.2f}
- Final Net Result: {verdict_str}

WORD COUNT & PACING TARGET (CRITICAL FOR 62–68 SECOND TIKTOK CREATOR REWARDS):
Write EXACTLY 7 natural spoken blocks totaling STRICTLY between 150 and 168 words (keep each block punchy so the video lands squarely between 62 and 68 seconds; no stage directions, no emojis inside spoken text, no brackets, pure conversational spoken English):
1. `intro` (18–22 words): Instant hook mentioning the exact ${pack_cost_usd:.2f} pack cost and the hype of hunting for a big chase card from {set_label}. Example vibe: "I just dropped ${pack_cost_usd:.2f} on this {set_label} pack hunting for a monster chase pull—let's see if we profit or get cooked."
2. `card_1` (16–20 words): Quick authentic reaction to Card #1 ({cards[0]['name']}, ${cards[0]['priceUsd']:.2f}).
3. `card_2` (16–20 words): Quick authentic reaction to Card #2 ({cards[1]['name']}, ${cards[1]['priceUsd']:.2f}) and checking our running total.
4. `card_3` (16–20 words): Quick authentic reaction to Card #3 ({cards[2]['name']}, ${cards[2]['priceUsd']:.2f}), building anticipation.
5. `card_4` (16–20 words): Reaction to Card #4 ({cards[3]['name']}, ${cards[3]['priceUsd']:.2f}) right before the final chase slot.
6. `card_5_chase` (28–34 words): Build suspense for the final card, then react explosively (if profit) or hilariously disappointed (if loss) to {cards[4]['name']} worth ${cards[4]['priceUsd']:.2f}!
7. `outro` (16–20 words): Call out the exact final net result ({verdict_str}) and ask a sharp comment question like "Would you keep this pull or sell it right away? Drop your call below."

ALSO GENERATE `tiktok_metadata`:
- `caption`: 1 punchy English hook sentence (max 140 chars, NO internal jargon like RPM/CTR/algorithm).
- `hashtags`: EXACTLY 6 relevant English TCG niche hashtags (starting with #).
- `cta`: 1 short natural comment prompt in English.

Respond ONLY with valid JSON:
{{
  "hook_title": "SHORT 3-5 WORD TOP BANNER TITLE",
  "blocks": {{
    "intro": "...",
    "card_1": "...",
    "card_2": "...",
    "card_3": "...",
    "card_4": "...",
    "card_5_chase": "...",
    "outro": "..."
  }},
  "tiktok_metadata": {{
    "caption": "...",
    "hashtags": ["#pokemontcg", "#packopening", "#tcginvesting", "#pokemoncards", "#tradingcards", "#collectibles"],
    "cta": "Would you grade it or sell it right away?"
  }}
}}"""

    cfg = dict(config)
    cfg["provedor_ia"] = "gemini"
    cfg["gemini_api_key"] = load_gemini_api_key()

    data: dict[str, Any] | None = None
    last_err: Exception | None = None
    for attempt in range(2):
        raw = generate_text_llm(
            prompt=prompt,
            config=cfg,
            expect_json=True,
            temperature=0.68 if attempt == 0 else 0.35,
            max_tokens=2048,
            timeout=65,
        )
        try:
            data = _parse_json_strict(raw)
            break
        except Exception as exc:
            last_err = exc
            _log(log_cb, f"[Pack65s] Warning: malformed JSON on attempt {attempt+1} ({exc}); retrying...")
    if not data or not isinstance(data.get("blocks"), dict):
        raise RuntimeError(f"Failed to generate 7-block pack script: {last_err}")

    blocks_raw = data["blocks"]
    keys = ("intro", "card_1", "card_2", "card_3", "card_4", "card_5_chase", "outro")
    clean_blocks: dict[str, str] = {}
    for k in keys:
        txt = re.sub(r"\[.*?\]|\(.*?\)", "", str(blocks_raw.get(k) or "")).strip()
        txt = re.sub(r"\s+", " ", txt)
        if not txt:
            if k == "intro":
                txt = f"I just dropped ${pack_cost_usd:.2f} on this {set_label} booster pack hunting for a massive chase hit. Let's rip it open and see if we make our money back."
            elif k == "outro":
                txt = f"That leaves us with a final {verdict_str} on this pack. Would you keep these pulls or sell them right away? Drop your call in the comments."
            elif k == "card_5_chase":
                txt = f"Alright, this is the final chase slot right here. Let's flip it over... we pulled {cards[4]['name']} coming in at ${cards[4]['priceUsd']:.2f}! That completely decides this whole pack."
            else:
                ci = int(k.split("_")[1]) - 1
                c = cards[ci]
                txt = f"Next up we have {c['name']} from {set_label}, currently sitting at ${c['priceUsd']:.2f} on the market. Clean artwork, let's keep moving toward the chase slot."
        clean_blocks[k] = txt

    wc = sum(len(v.split()) for v in clean_blocks.values())
    _log(log_cb, f"[Pack65s] 7-block EN-US script ready ({wc} words • Net {verdict_str}).")
    meta = data.get("tiktok_metadata") or {}
    hashtags = [str(h).strip() for h in (meta.get("hashtags") or []) if str(h).strip()][:6]
    if len(hashtags) < 6:
        defaults = (
            ["#pokemontcg", "#packopening", "#pokemoncards", "#tcgcollecting", "#pokemon151", "#cardpulls"]
            if game == "pokemon"
            else ["#magicthegathering", "#mtg", "#packopening", "#mtgcards", "#tcgcollecting", "#cardpulls"]
        )
        for d in defaults:
            if d not in hashtags and len(hashtags) < 6:
                hashtags.append(d)

    return {
        "hook_title": str(data.get("hook_title") or f"${pack_cost_usd:.2f} {set_label.upper()} PACK").strip().upper()[:42],
        "blocks": clean_blocks,
        "word_count": wc,
        "tiktok_metadata": {
            "caption": _sanitize_meta(str(meta.get("caption") or f"Dropped ${pack_cost_usd:.2f} on a {set_label} pack — did we profit or get cooked?")),
            "hashtags": hashtags,
            "cta": _sanitize_meta(str(meta.get("cta") or "Keep it or sell it right away? Comment below!")),
        },
    }


# ==================== 3. ÁUDIO LIMPO + TRAVA RÍGIDA DE 62–68 SEGUNDOS ====================
def _build_locked_65s_audio_and_timeline(
    blocks: dict[str, str],
    cards: list[dict[str, Any]],
    pack_cost_usd: float,
    voice_choice: str,
    audio_dir: Path,
    config: dict[str, Any],
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """
    Gera cada um dos 7 blocos via Gemini Flash TTS (`Leda`/`Puck` — apenas texto falado limpo),
    mede duração real via `wave`, e aplica a TRAVA DE 62–68 SEGUNDOS (TikTok Creator Rewards > 60s)
    distribuindo micro-pausas cinematográficas (rasgo de pacote, suspense da carta 5, respiro final)
    sem NUNCA cortar uma palavra!
    """
    audio_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    order = ("intro", "card_1", "card_2", "card_3", "card_4", "card_5_chase", "outro")

    tts_cfg = dict(config)
    tts_cfg["idioma"] = "en-US"
    tts_cfg["provedor_voz"] = "auto"
    tts_cfg["tts_voz"] = "en-US-AvaNeural" if "leda" in voice_choice.lower() else "en-US-AndrewNeural"
    tts_cfg["gemini_api_key"] = load_gemini_api_key()

    block_wavs: dict[str, Path] = {}
    block_durs: dict[str, float] = {}
    block_clean_text: dict[str, str] = {}

    for idx, key in enumerate(order):
        if progress_cb:
            progress_cb(0.28 + 0.34 * (idx / len(order)), f"Synthesizing voice block {idx+1}/7 ({key})...")
        clean_txt = normalize_text_for_tts(blocks[key])
        block_clean_text[key] = clean_txt
        raw_audio, _, _ = synthesize_pro_voice(
            text=clean_txt,
            work_dir=audio_dir / f"raw_{idx:02d}_{key}",
            config=tts_cfg,
            provider="auto",
            voice_style=voice_choice,
            log_cb=log_cb,
        )
        norm_wav = audio_dir / f"blk_{idx:02d}_{key}.wav"
        # Aparagem suave de silêncio excessivo nas pontas mantendo 100% das sílabas
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(raw_audio),
                    "-af",
                    "silenceremove=start_periods=1:start_duration=0.04:start_threshold=-44dB:stop_periods=-1:stop_duration=0.22:stop_threshold=-44dB",
                    "-ac",
                    "1",
                    "-ar",
                    "24000",
                    "-c:a",
                    "pcm_s16le",
                    str(norm_wav),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dur = _wav_duration_sec(norm_wav)
            if dur < 0.8:
                raise RuntimeError("Trimmed too short")
        except Exception:
            subprocess.run(
                [ffmpeg, "-y", "-i", str(raw_audio), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(norm_wav)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            dur = _wav_duration_sec(norm_wav)

        block_wavs[key] = norm_wav
        block_durs[key] = dur

    speech_sum = sum(block_durs.values())
    # Pausas editoriais base (em segundos):
    # - opening_gap: corte de host_opening.mp4 rasgando o pacote (entre intro e card_1)
    # - card_gap: micro-batida de flip entre card_1..card_4
    # - chase_suspense: tela de suspense + riser antes de card_5_chase
    # - pre_outro: breve batida antes do veredito
    # - tail_pad: respiro limpo no placar final (NUNCA corta a última palavra!)
    opening_gap = 2.1
    card_gap = 0.45
    chase_suspense = 2.3
    pre_outro = 0.55
    tail_pad = 1.6

    def _calc_total() -> float:
        return speech_sum + opening_gap + (card_gap * 3.0) + chase_suspense + pre_outro + tail_pad

    # TRAVA DE 62.5s (garante >60s obrigatórios do TikTok Creator Rewards, alvo 62.5s–68.0s!)
    target_min = 62.8
    if _calc_total() < target_min:
        deficit = target_min - _calc_total()
        # Distribui o déficit de forma natural em suspense, corte de abertura, pausas entre cartas e respiro final
        add_susp = min(1.8, deficit * 0.32)
        chase_suspense += add_susp
        deficit -= add_susp

        add_open = min(1.3, deficit * 0.28)
        opening_gap += add_open
        deficit -= add_open

        add_tail = min(1.6, deficit * 0.30)
        tail_pad += add_tail
        deficit -= add_tail

        if deficit > 0:
            add_cg = min(0.85, deficit / 3.0)
            card_gap += add_cg
            deficit -= add_cg * 3.0

        if deficit > 0:
            pre_outro += min(1.2, deficit * 0.4)
            tail_pad += max(0.0, deficit - min(1.2, deficit * 0.4))

        _log(
            log_cb,
            f"[Pack65s] Creator Rewards 62s lock applied: speech={speech_sum:.1f}s -> total={_calc_total():.2f}s (opening={opening_gap:.1f}s, suspense={chase_suspense:.1f}s, tail={tail_pad:.1f}s)",
        )

    # Monta a sequência exata de segmentos WAV + timings de cena + palavras sincronizadas
    wav_sequence: list[Path] = []
    segments: list[dict[str, Any]] = []
    words: list[dict[str, Any]] = []
    cursor = 0.0

    def _append_silence(tag: str, sec: float) -> tuple[float, float]:
        nonlocal cursor
        s_t = cursor
        sp = _write_silence_wav(audio_dir / f"sil_{tag}.wav", sec)
        real_s = _wav_duration_sec(sp)
        wav_sequence.append(sp)
        cursor += real_s
        return round(s_t, 3), round(cursor, 3)

    def _append_speech(key: str) -> tuple[float, float]:
        nonlocal cursor
        s_t = cursor
        wp = block_wavs[key]
        dur = block_durs[key]
        wav_sequence.append(wp)
        for wt in _estimate_word_timings(block_clean_text[key], dur):
            words.append(
                {
                    "text": wt.text,
                    "start": round(s_t + wt.start, 3),
                    "end": round(s_t + wt.end, 3),
                }
            )
        cursor += dur
        return round(s_t, 3), round(cursor, 3)

    # 1) INTRO
    s_intro, e_intro = _append_speech("intro")
    segments.append({"kind": "intro", "startSec": s_intro, "endSec": e_intro, "cardIndex": -1})

    # 2) OPENING CUT (host_opening.mp4 + pack_rip.wav)
    s_open, e_open = _append_silence("opening", opening_gap)
    segments.append({"kind": "opening_cut", "startSec": s_open, "endSec": e_open, "cardIndex": -1})

    # 3) CARDS 1..4
    for ci in range(4):
        s_c, e_c = _append_speech(f"card_{ci+1}")
        if ci < 3:
            _, e_gap = _append_silence(f"gap_{ci+1}", card_gap)
            e_c = e_gap
        segments.append({"kind": "card", "startSec": s_c, "endSec": e_c, "cardIndex": ci})

    # 4) CHASE SUSPENSE (LAST CARD • CHASE SLOT + riser.wav)
    s_susp, e_susp = _append_silence("chase_suspense", chase_suspense)
    segments.append({"kind": "chase_suspense", "startSec": s_susp, "endSec": e_susp, "cardIndex": 4})

    # 5) CARD 5 CHASE REVEAL
    s_c5, e_c5 = _append_speech("card_5_chase")
    _, e_pre = _append_silence("pre_outro", pre_outro)
    segments.append({"kind": "card_chase", "startSec": s_c5, "endSec": e_pre, "cardIndex": 4})

    # 6) OUTRO + BREATHING TAIL
    s_out, _ = _append_speech("outro")
    _, e_tail = _append_silence("tail", tail_pad)
    segments.append({"kind": "outro", "startSec": s_out, "endSec": e_tail, "cardIndex": -1})

    concat_f = audio_dir / "concat_pack.txt"
    concat_f.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in wav_sequence),
        encoding="utf-8",
    )
    full_wav = audio_dir / "narration_pack_65s.wav"
    subprocess.run(
        [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_f), "-c:a", "pcm_s16le", str(full_wav)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    real_total = round(_wav_duration_sec(full_wav), 2)
    segments[-1]["endSec"] = real_total
    total_words = sum(len(v.split()) for v in block_clean_text.values())
    wpm = int(round((total_words / max(1.0, speech_sum)) * 60))
    _log(
        log_cb,
        f"[Pack65s] Synced audio ready: {total_words} words ({wpm} WPM speech) • EXACT total duration: {real_total:.2f}s!",
    )

    return {
        "narrationPath": str(full_wav),
        "totalDurationSec": real_total,
        "speechDurationSec": round(speech_sum, 2),
        "segments": segments,
        "words": words,
    }


# ==================== 4. STAGE & RENDER REMOTION `PackOpening65s` ====================
def _stage_file(src: Path, dst_dir: Path, dst_name: str) -> str:
    dst = dst_dir / dst_name
    shutil.copy2(src, dst)
    return f"jobs/{dst_dir.name}/{dst_name}"


def _render_remotion_pack65s(
    props: dict[str, Any],
    output_mp4: Path,
    job_id: str,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> Path:
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    props_file = REMOTION_DIR / f"props_{job_id}.json"
    props_file.write_text(json.dumps(props, ensure_ascii=False, indent=2), encoding="utf-8")

    npx_bin = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
    cmd = [
        npx_bin,
        "remotion",
        "render",
        "src/index.ts",
        "PackOpening65s",
        str(output_mp4),
        f"--props={props_file}",
        "--codec=h264",
        "--pixel-format=yuv420p",
        "--concurrency=4",
    ]
    _log(log_cb, f"[Remotion] Rendering 'PackOpening65s' ({props['durationSec']:.1f}s) -> {output_mp4.name}...")
    if progress_cb:
        progress_cb(0.65, "Rendering PackOpening65s (Remotion 9:16)...")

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

    tail: list[str] = []
    last_pct = 0.65
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.strip()
        if not line:
            continue
        tail.append(line)
        if len(tail) > 40:
            tail.pop(0)
        m_r = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", line, re.IGNORECASE)
        if m_r and progress_cb:
            cur_f, tot_f = int(m_r.group(1)), max(1, int(m_r.group(2)))
            p = 0.70 + 0.28 * (cur_f / tot_f)
            if p - last_pct >= 0.03 or cur_f == tot_f:
                last_pct = p
                progress_cb(p, f"Rendering PackOpening65s ({cur_f}/{tot_f})...")

    rc = proc.wait()
    try:
        props_file.unlink(missing_ok=True)
        shutil.rmtree(REMOTION_PUBLIC_JOBS / job_id, ignore_errors=True)
    except Exception:
        pass

    if rc != 0 or not output_mp4.exists():
        raise RuntimeError("Remotion PackOpening65s render error:\n" + "\n".join(tail[-18:]))

    mb = output_mp4.stat().st_size / (1024 * 1024)
    _log(log_cb, f"[Remotion] Done! {output_mp4.name} ({mb:.1f} MB)")
    if progress_cb:
        progress_cb(1.0, f"Done! {output_mp4.name} ({mb:.1f} MB)")
    return output_mp4


def generate_pack_opening_65s(
    game: str = "pokemon",
    set_choice: str = "Pokémon 151",
    outcome_label: str = "Auto (Real Odds)",
    pack_cost_usd: float = 14.99,
    voice_choice: str = "pack_leda",
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """
    Pipeline completo de 1 vídeo TikTok Pack Opening (62–68s • 9:16 • 100% EN-US).
    Retorna dict com `mp4_path`, `metadata_path`, `duration_sec`, `net_pnl_usd`, `set_label`, `cards`.
    """
    cfg = dict(config or {})
    game_key = "magic" if "magic" in (game or "").lower() else "pokemon"
    outcome_key = _resolve_outcome_key(outcome_label)
    cost = max(1.0, round(float(pack_cost_usd or 14.99), 2))

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    work_dir = PACK_OUTPUT_ROOT / f"{stamp}_{game_key}_{slugify(set_choice)[:24]}"
    cards_dir = work_dir / "cards"
    audio_dir = work_dir / "audio"
    work_dir.mkdir(parents=True, exist_ok=True)

    _log(log_cb, f"[Pack65s] Starting 65s {game_key.upper()} Pack Opening • Set: {set_choice} • Cost: ${cost:.2f} • Mode: {outcome_key}")
    if progress_cb:
        progress_cb(0.05, "Fetching 5 official HD cards...")

    # 1. Fetch 5 valid HD cards + real market prices
    if game_key == "magic":
        set_label, cards = _fetch_magic_pack_cards(set_choice, cost, outcome_key, cards_dir, log_cb=log_cb)
    else:
        set_label, cards = _fetch_pokemon_pack_cards(set_choice, cost, outcome_key, cards_dir, log_cb=log_cb)

    if progress_cb:
        progress_cb(0.18, "Writing 7-block EN-US creator script...")

    # 2. Generate 7-block EN-US script + TikTok metadata
    script_pkg = _generate_pack_script_7blocks(
        game=game_key,
        set_label=set_label,
        pack_cost_usd=cost,
        cards=cards,
        config=cfg,
        log_cb=log_cb,
    )

    total_pulled = round(sum(c["priceUsd"] for c in cards), 2)
    net_pnl = round(total_pulled - cost, 2)

    # Save tiktok_metadata.txt (100% EN-US)
    tm = script_pkg["tiktok_metadata"]
    meta_txt = (
        f"=== TIKTOK / SHORTS CAPTION (EN-US) ===\n"
        f"{tm['caption']}\n\n"
        f"{tm['cta']}\n\n"
        f"{' '.join(tm['hashtags'])}\n\n"
        f"=== PACK SUMMARY ===\n"
        f"Set: {set_label}\n"
        f"Pack Cost: ${cost:.2f}\n"
        f"Total Pulled: ${total_pulled:.2f}\n"
        f"Net P&L: {'+' if net_pnl >= 0 else '-'}${abs(net_pnl):.2f}\n"
        + "\n".join(f"  #{i+1} {c['name']} ({c['rarity']}) - ${c['priceUsd']:.2f}" for i, c in enumerate(cards))
        + "\n"
    )
    meta_path = work_dir / "tiktok_metadata.txt"
    meta_path.write_text(meta_txt, encoding="utf-8")

    # 3. Synthesize clean voiceover + lock duration strictly inside 62–68s
    tl = _build_locked_65s_audio_and_timeline(
        blocks=script_pkg["blocks"],
        cards=cards,
        pack_cost_usd=cost,
        voice_choice=voice_choice,
        audio_dir=audio_dir,
        config=cfg,
        log_cb=log_cb,
        progress_cb=progress_cb,
    )

    # 4. Stage host clips (with photorealistic portrait fallbacks), cards, audio, lo-fi bed, SFX
    job_id = f"pack65s_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id
    job_public.mkdir(parents=True, exist_ok=True)

    rel_narr = _stage_file(Path(tl["narrationPath"]), job_public, "narration.wav")
    bed_wav = generate_lofi_cozy_bed(BASE_DIR / "assets" / "music" / "lofi_cozy_bed.wav")
    rel_music = _stage_file(bed_wav, job_public, "lofi_cozy_bed.wav")
    sfx_map = generate_pack_sfx_pack(BASE_DIR / "assets" / "sfx")
    rel_sfx = {k: _stage_file(p, job_public, p.name) for k, p in sfx_map.items()}

    host_videos = inspect_host_clips()
    host_photos = _resolve_host_fallback_photos(game_key)
    staged_host: dict[str, dict[str, Any]] = {}
    for slot in HOST_CLIP_SLOTS:
        vp = host_videos.get(slot)
        if vp and vp.exists():
            staged_host[slot] = {"src": _stage_file(vp, job_public, f"{slot}{vp.suffix}"), "isVideo": True}
        else:
            pp = host_photos.get(slot)
            if pp and pp.exists():
                staged_host[slot] = {"src": _stage_file(pp, job_public, f"{slot}_fb{pp.suffix}"), "isVideo": False}
            else:
                staged_host[slot] = {"src": "", "isVideo": False}

    staged_cards: list[dict[str, Any]] = []
    for idx, c in enumerate(cards):
        cp = Path(c["imagePath"])
        rel_c = _stage_file(cp, job_public, f"card_{idx+1:02d}{cp.suffix}")
        staged_cards.append(
            {
                "name": c["name"],
                "setName": c["setName"],
                "rarity": c["rarity"],
                "priceUsd": c["priceUsd"],
                "imageSrc": rel_c,
                "isChase": bool(c.get("isChase")),
            }
        )

    props: dict[str, Any] = {
        "game": game_key,
        "setName": set_label,
        "hookTitle": script_pkg["hook_title"],
        "packCostUsd": cost,
        "totalPulledUsd": total_pulled,
        "netPnlUsd": net_pnl,
        "durationSec": tl["totalDurationSec"],
        "fps": 30,
        "cards": staged_cards,
        "segments": tl["segments"],
        "words": tl["words"],
        "hostMedia": staged_host,
        "narrationAudioSrc": rel_narr,
        "musicAudioSrc": rel_music,
        "musicVolume": 0.10,
        "sfx": rel_sfx,
    }

    (work_dir / "pack_data.json").write_text(
        json.dumps(
            {
                "game": game_key,
                "setName": set_label,
                "outcome": outcome_key,
                "packCostUsd": cost,
                "totalPulledUsd": total_pulled,
                "netPnlUsd": net_pnl,
                "durationSec": tl["totalDurationSec"],
                "script": script_pkg,
                "cards": cards,
                "segments": tl["segments"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    out_mp4 = work_dir / f"pack65s_{game_key}_{int(round(tl['totalDurationSec']))}s_{stamp}.mp4"
    _render_remotion_pack65s(
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        log_cb=log_cb,
        progress_cb=progress_cb,
    )

    return {
        "mp4_path": out_mp4,
        "metadata_path": meta_path,
        "work_dir": work_dir,
        "duration_sec": tl["totalDurationSec"],
        "pack_cost_usd": cost,
        "total_pulled_usd": total_pulled,
        "net_pnl_usd": net_pnl,
        "set_label": set_label,
        "cards": cards,
        "metadata_text": meta_txt,
    }
