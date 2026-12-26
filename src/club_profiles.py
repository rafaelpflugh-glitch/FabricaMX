"""Carregador e resolvedor de Perfis de Cultura de Clube e Torcida (`config/club_profiles.json`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import webbrowser
from pathlib import Path
from typing import Any

from src import BASE_DIR, normalize_text

CLUB_PROFILES_PATH = BASE_DIR / "config" / "club_profiles.json"

_PROFILES_CACHE: dict[str, Any] | None = None


def load_club_profiles_data(force_reload: bool = False) -> dict[str, Any]:
    """Lê `config/club_profiles.json` com cache em memória."""
    global _PROFILES_CACHE
    if _PROFILES_CACHE is not None and not force_reload:
        return _PROFILES_CACHE
    if not CLUB_PROFILES_PATH.exists():
        return {"league_trusted_domains": {}, "profiles": {}}
    data = json.loads(CLUB_PROFILES_PATH.read_text(encoding="utf-8"))
    _PROFILES_CACHE = data if isinstance(data, dict) else {"league_trusted_domains": {}, "profiles": {}}
    return _PROFILES_CACHE


def get_league_trusted_domains(lang: str = "es-MX", league: str = "") -> list[str]:
    """Retorna a lista branca oficial de domínios esportivos para a liga/idioma."""
    data = load_club_profiles_data()
    league_map = data.get("league_trusted_domains") or {}
    league_u = (league or "").upper()
    if "LIGA MX" in league_u or not (lang or "").lower().startswith("en"):
        doms = list(league_map.get("LIGA MX") or [])
        if doms:
            return doms
        return [
            "espn.com.mx",
            "espndeportes.espn.com",
            "mediotiempo.com",
            "record.com.mx",
            "clarosports.com",
            "mexico.as.com",
            "tudn.com",
            "foxsports.com.mx",
        ]
    doms = list(league_map.get("NBA") or league_map.get("NFL") or [])
    if doms:
        return doms
    return [
        "espn.com",
        "cbssports.com",
        "sports.yahoo.com",
        "nba.com",
        "nfl.com",
        "bleacherreport.com",
        "si.com",
    ]


def resolve_club_profile(
    preset_cfg: dict[str, Any],
    article: dict[str, Any] | None = None,
    custom_topic: str = "",
) -> dict[str, Any]:
    """
    Resolve automaticamente o perfil cultural completo do clube em `config/club_profiles.json`
    a partir do preset escolhido e do contexto da matéria/tópico.
    """
    data = load_club_profiles_data()
    profiles: dict[str, dict[str, Any]] = data.get("profiles") or {}

    preset_id = str(preset_cfg.get("id") or "").strip().lower()
    lang = str(preset_cfg.get("lang") or "es-MX")
    league = str(preset_cfg.get("league") or "LIGA MX")

    context_parts = [
        custom_topic or "",
        str((article or {}).get("title") or ""),
        str((article or {}).get("summary") or ""),
        str((article or {}).get("full_text") or "")[:400],
    ]
    context_norm = normalize_text(" ".join(context_parts))

    # 1) Match direto por preset_id único (ex: ligamx_america -> club_america)
    preset_matches = [
        p for p in profiles.values()
        if preset_id and preset_id in [str(x).lower() for x in (p.get("preset_ids") or [])]
    ]
    if len(preset_matches) == 1:
        return dict(preset_matches[0])

    # 2) Se há múltiplos perfis para o preset (ex: Chivas/Cruz Azul ou Lakers/Cowboys), desempata pelo texto!
    pool = preset_matches if preset_matches else list(profiles.values())
    best_profile: dict[str, Any] | None = None
    best_hits = 0
    for prof in pool:
        tokens = [normalize_text(t) for t in (prof.get("match_tokens") or []) if t]
        tokens.append(normalize_text(str(prof.get("club_name") or "")))
        hits = sum(2 if tok in context_norm and len(tok) >= 5 else (1 if tok in context_norm else 0) for tok in tokens if tok)
        if hits > best_hits:
            best_hits = hits
            best_profile = prof

    if best_profile is not None:
        return dict(best_profile)
    if preset_matches:
        return dict(preset_matches[0])

    # 3) Fallback dinâmico limpo para clubes Custom não cadastrados ainda
    topic = (custom_topic or str(preset_cfg.get("focus") or "Sports Club")).strip()
    is_en = lang.lower().startswith("en")
    trusted = get_league_trusted_domains(lang=lang, league=league)
    return {
        "id": f"custom_{normalize_text(topic).replace(' ', '_')[:24] or 'club'}",
        "preset_ids": [preset_id],
        "is_club": not any(
            nt in normalize_text(topic)
            for nt in ("seleccion", "el tri", "national team", "team usa", "mundial", "world cup")
        ),
        "club_name": topic,
        "league": league,
        "language": "EN-US" if is_en else "ES-MX",
        "editorial_dna": {
            "channel_brand": f"{topic} Insider" if is_en else f"{topic} En Corto",
            "stance": (
                f"Passionate pro-{topic} fan channel voice: loyal, authentic terrace/insider tone, constructive debate without ever mocking or attacking the club."
                if is_en
                else f"Canal apasionado de la afición de {topic}: orgullo por el club, tono cercano de grada y debate constructivo sin sonar nunca como rival ni atacar gratuitamente a la institución."
            ),
            "banned_title_frames": [
                f"Failed at {topic}",
                f"{topic} Embarrassment",
            ]
            if is_en
            else [
                f"Fracasó en {topic}",
                f"Ridículo de {topic}",
                f"Vergüenza en {topic}",
            ],
            "reframe_rules": (
                "Never copy deprecatory rival press headlines verbatim; reframe negative or ex-player stories through the club fanbase's curious, proud perspective."
                if is_en
                else "Prohibido copiar titulares depreciativos o derrotistas de la prensa; reenfoca noticias negativas o de exjugadores bajo la óptica orgullosa y curiosa de la afición del club."
            ),
        },
        "nicknames": [topic],
        "stadium": f"{topic} stadium",
        "training_ground": f"{topic} training facility",
        "fanbase": {
            "names": [f"{topic} fans" if is_en else f"La afición de {topic}"],
            "identity": (
                f"Passionate {topic} supporters who demand accountability, effort, and trophies."
                if is_en
                else f"Afición apasionada de {topic} que exige entrega, títulos y decisiones valientes en la cancha."
            ),
            "crisis_and_signing_reaction": (
                "Fans erupt on social media and in the stands over front-office moves, coaching pressure, and blockbuster signings."
                if is_en
                else "La afición explota en redes y en la tribuna ante crisis, cambios de directiva y rumores de fichajes bomba."
            ),
            "fan_broll_queries": (
                [f"{topic} fans stadium crowd chants atmosphere", f"{topic} supporters arena flags"]
                if is_en
                else [f"aficion {topic} estadio tribuna banderas cantando", f"porra {topic} recibimiento estadio"]
            ),
        },
        "rivals": [],
        "colors_primary": [str(preset_cfg.get("primary_color") or "#FACC15")],
        "forbidden_visuals": [
            "TV debate desks, studio commentators, newsroom panels",
            "National team jerseys unrelated to club news",
            "Cutout club logos pasted over photos or watermarked stock art",
        ],
        "forbidden_broll_keywords": [
            "seleccion mexicana",
            "el tri",
            "mundial",
            "copa america",
        ]
        if not is_en
        else ["team usa", "olympics", "first take", "undisputed"],
        "slang_and_tone": (
            ["locker room", "front office", "hot seat", "all-in", "the fanbase"]
            if is_en
            else ["vestidor", "directiva", "la grada", "la afición", "fichaje bomba", "sin rodeos"]
        ),
        "trusted_domains": trusted,
        "match_tokens": [tok for tok in normalize_text(topic).split() if len(tok) >= 3],
    }


def format_club_profile_for_script_prompt(profile: dict[str, Any]) -> str:
    """Formata o perfil completo do clube + DNA editorial pró-clube em bloco rico para injeção no prompt do roteirista."""
    fan = profile.get("fanbase") or {}
    dna = profile.get("editorial_dna") or {}
    fan_names = ", ".join(fan.get("names") or [])
    rivals = "; ".join(profile.get("rivals") or []) or "Main league rivals"
    nicknames = ", ".join(profile.get("nicknames") or [])
    slang = ", ".join(profile.get("slang_and_tone") or [])
    colors = ", ".join(profile.get("colors_primary") or [])
    forbidden = "; ".join(profile.get("forbidden_visuals") or [])
    banned_frames = ", ".join(f'"{x}"' for x in (dna.get("banned_title_frames") or []))

    dna_block = ""
    if dna:
        dna_block = (
            f"PRO-CLUB EDITORIAL DNA (MANDATORY CHANNEL VOICE — NEVER SOUND LIKE A RIVAL!):\n"
            f"- Channel Identity: {dna.get('channel_brand', profile.get('club_name', ''))}\n"
            f"- Editorial Stance: {dna.get('stance', '')}\n"
            f"- FORBIDDEN DEPRECATORY/DEFEATIST HEADLINES (NEVER COPY FROM PRESS): {banned_frames or 'Attacking or mocking the club'}\n"
            f"- How to Reframe Negative or Ex-Player Press Angles: {dna.get('reframe_rules', '')}\n\n"
        )

    return (
        f"{dna_block}"
        f"CLUB CULTURE & FANBASE PROFILE (STAY 100% GROUNDED IN THE SOURCE ARTICLE — NEVER INVENT UNSTATED RIVALRIES OR TITLES!):\n"
        f"- Club: {profile.get('club_name')} ({profile.get('league')} • {profile.get('language')})\n"
        f"- Nicknames: {nicknames}\n"
        f"- Stadium: {profile.get('stadium')} | Training Ground: {profile.get('training_ground')}\n"
        f"- Fanbase Identity ({fan_names}): {fan.get('identity', '')}\n"
        f"- Fan Pulse: {fan.get('crisis_and_signing_reaction', '')}\n"
        f"- Known League Rivals (mention ONLY if relevant to the source article): {rivals}\n"
        f"- Authentic Local Press & Fan Vocabulary (use naturally, ZERO stiff translation): {slang}\n"
        f"- Primary Colors: {colors}\n"
        f"- Visuals STRICTLY FORBIDDEN for this club: {forbidden}\n"
    )


def format_editorial_dna_for_qa(profile: dict[str, Any] | None) -> str:
    """Resumo enxuto do DNA Editorial Pró-Clube para o Revisor QA auditar o tom do canal."""
    if not profile:
        return "Pro-club fan channel voice; never deprecatory or rival-sounding."
    dna = profile.get("editorial_dna") or {}
    brand = str(dna.get("channel_brand") or profile.get("club_name") or "")
    stance = str(dna.get("stance") or "")
    banned = ", ".join(f'"{x}"' for x in (dna.get("banned_title_frames") or []))
    return (
        f"Brand: {brand} | Club: {profile.get('club_name', '')} | Stance: {stance} | "
        f"Banned anti-club frames: {banned or 'none'}"
    )


def find_chromium_browser_exe() -> Path | None:
    """Localiza o executável do Google Chrome (preferencial) ou Microsoft Edge no Windows."""
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        candidates = [
            Path(prog_files) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(prog_files) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
        for p in candidates:
            if p.is_file():
                return p
    for bin_name in ("chrome", "google-chrome", "msedge", "chromium"):
        found = shutil.which(bin_name)
        if found:
            return Path(found)
    return None


DEFAULT_TIKTOK_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"


def _normalize_tiktok_profile_url(raw_handle: str) -> tuple[str, str]:
    """Retorna `(handle_limpo, profile_url)` aceitando `@handle`, `handle` ou URL completa do TikTok."""
    val = str(raw_handle or "").strip()
    if not val:
        return "", "https://www.tiktok.com"
    if val.lower().startswith(("http://", "https://")):
        # Tenta extrair o @handle da URL, preservando a URL exata
        parts = [p for p in val.rstrip("/").split("/") if p]
        h = parts[-1].lstrip("@") if parts else ""
        return h, val
    h = val.lstrip("@").strip()
    return h, f"https://www.tiktok.com/@{h}" if h else "https://www.tiktok.com"


def resolve_club_studio_config(
    preset_name: str,
    config: dict[str, Any] | None = None,
    custom_topic: str = "",
) -> dict[str, Any]:
    """
    Resolve `youtube_channel_id`, `tiktok_handle`, `tiktok_upload_url`, `browser_profile_dir`,
    `chrome_profile_name` e `browser_exe` (opcional) para o clube ativo, combinando
    `config/club_profiles.json` com eventuais overrides em `config.json` (`club_studio_profiles`).
    """
    data = load_club_profiles_data()
    profiles: dict[str, dict[str, Any]] = data.get("profiles") or {}

    pname_norm = normalize_text(preset_name or "")
    matched: dict[str, Any] | None = None

    # Match direto pelo nome do clube ou slug/tokens do preset selecionado
    for pid, prof in profiles.items():
        club_norm = normalize_text(str(prof.get("club_name") or ""))
        pid_norm = normalize_text(pid.replace("_", " "))
        if pname_norm and (pname_norm in club_norm or club_norm in pname_norm or pname_norm in pid_norm or pid_norm in pname_norm):
            matched = dict(prof)
            break
    if matched is None and pname_norm:
        for prof in profiles.values():
            toks = [normalize_text(t) for t in (prof.get("match_tokens") or []) if len(str(t)) >= 4]
            if any(t in pname_norm for t in toks):
                matched = dict(prof)
                break

    if matched is not None:
        club_id = str(matched.get("id") or "default")
        club_name = str(matched.get("club_name") or preset_name)
        channel_brand = str(((matched.get("editorial_dna") or {}).get("channel_brand")) or club_name)
        yt_cid = str(matched.get("youtube_channel_id") or "").strip()
        raw_tiktok = str(matched.get("tiktok_handle") or "").strip()
        tt_upload = str(matched.get("tiktok_upload_url") or DEFAULT_TIKTOK_UPLOAD_URL).strip() or DEFAULT_TIKTOK_UPLOAD_URL
        raw_pdir = str(matched.get("browser_profile_dir") or "").strip()
        chrome_prof = str(matched.get("chrome_profile_name") or "").strip()
        browser_exe_ov = str(matched.get("browser_exe") or "").strip()
    else:
        topic = (custom_topic or preset_name or "custom").strip()
        slug = normalize_text(topic).replace(" ", "_")[:24] or "custom"
        club_id = f"custom_{slug}"
        club_name = topic
        channel_brand = topic
        yt_cid = ""
        raw_tiktok = ""
        tt_upload = DEFAULT_TIKTOK_UPLOAD_URL
        raw_pdir = ""
        chrome_prof = ""
        browser_exe_ov = ""

    # Aplica overrides opcionais em `config.json` -> `"club_studio_profiles": {"cruz_azul": {...}}`
    overrides_all = (config or {}).get("club_studio_profiles")
    if isinstance(overrides_all, dict):
        ov = overrides_all.get(club_id) or overrides_all.get(preset_name)
        if isinstance(ov, dict):
            if str(ov.get("youtube_channel_id") or "").strip():
                yt_cid = str(ov["youtube_channel_id"]).strip()
            if str(ov.get("tiktok_handle") or "").strip():
                raw_tiktok = str(ov["tiktok_handle"]).strip()
            if str(ov.get("tiktok_upload_url") or "").strip():
                tt_upload = str(ov["tiktok_upload_url"]).strip()
            if str(ov.get("browser_profile_dir") or "").strip():
                raw_pdir = str(ov["browser_profile_dir"]).strip()
            if str(ov.get("chrome_profile_name") or "").strip():
                chrome_prof = str(ov["chrome_profile_name"]).strip()
            if str(ov.get("browser_exe") or "").strip():
                browser_exe_ov = str(ov["browser_exe"]).strip()

    tt_handle, tt_profile_url = _normalize_tiktok_profile_url(raw_tiktok)

    profile_dir: Path | None = None
    if raw_pdir:
        p = Path(raw_pdir)
        profile_dir = p if p.is_absolute() else (BASE_DIR / p)
        # Compatibilidade suave: se `assets/browser_profiles/<club>` ainda não existir/estiver vazio
        # mas o usuário já fez login anteriormente em `assets/profiles/yt_<club>`, preserva a sessão existente!
        if (not profile_dir.exists() or not any(profile_dir.iterdir())) and club_id and not club_id.startswith("custom_"):
            legacy_dir = BASE_DIR / "assets" / "profiles" / f"yt_{club_id}"
            if legacy_dir.exists() and any(legacy_dir.iterdir()):
                profile_dir = legacy_dir

    return {
        "club_id": club_id,
        "club_name": club_name,
        "channel_brand": channel_brand,
        "youtube_channel_id": yt_cid,
        "tiktok_handle": tt_handle,
        "tiktok_profile_url": tt_profile_url,
        "tiktok_upload_url": tt_upload,
        "browser_profile_dir": profile_dir,
        "chrome_profile_name": chrome_prof,
        "browser_exe": browser_exe_ov,
    }


def open_club_youtube_studio(
    studio_cfg: dict[str, Any],
    target: str = "studio",
) -> dict[str, Any]:
    """
    Abre YouTube Studio, Panorama (Analytics), TikTok Perfil ou TikTok Upload em janela isolada do
    Chrome/Edge/navegador configurado com `--user-data-dir=<perfil_do_clube>` (ou `--profile-directory`),
    sem misturar com a conta pessoal. Faz fallback limpo para `webbrowser.open` se não houver perfil.

    `target`: `"studio"` | `"analytics"` | `"tiktok_profile"` | `"tiktok_upload"`
    """
    cid = str(studio_cfg.get("youtube_channel_id") or "").strip()
    if target == "analytics" and cid:
        url = f"https://studio.youtube.com/channel/{cid}/analytics"
    elif target == "tiktok_profile":
        url = str(studio_cfg.get("tiktok_profile_url") or "").strip()
        if not url:
            _, url = _normalize_tiktok_profile_url(str(studio_cfg.get("tiktok_handle") or ""))
    elif target == "tiktok_upload":
        url = str(studio_cfg.get("tiktok_upload_url") or DEFAULT_TIKTOK_UPLOAD_URL).strip() or DEFAULT_TIKTOK_UPLOAD_URL
    else:
        url = "https://studio.youtube.com"

    profile_dir: Path | None = studio_cfg.get("browser_profile_dir")
    chrome_prof = str(studio_cfg.get("chrome_profile_name") or "").strip()
    browser_exe_ov = str(studio_cfg.get("browser_exe") or "").strip()
    browser_exe = Path(browser_exe_ov) if (browser_exe_ov and Path(browser_exe_ov).is_file()) else find_chromium_browser_exe()

    if browser_exe is not None and profile_dir is not None:
        is_first_login = (not profile_dir.exists()) or (not any(profile_dir.iterdir()))
        profile_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(browser_exe),
            f"--user-data-dir={profile_dir.resolve()}",
            "--new-window",
            url,
        ]
        subprocess.Popen(cmd, close_fds=True)
        return {
            "ok": True,
            "url": url,
            "browser": browser_exe.name,
            "profile_dir": str(profile_dir.resolve()),
            "first_login": is_first_login,
            "used_fallback": False,
        }

    if browser_exe is not None and chrome_prof:
        cmd = [
            str(browser_exe),
            f"--profile-directory={chrome_prof}",
            "--new-window",
            url,
        ]
        subprocess.Popen(cmd, close_fds=True)
        return {
            "ok": True,
            "url": url,
            "browser": browser_exe.name,
            "profile_dir": chrome_prof,
            "first_login": False,
            "used_fallback": False,
        }

    webbrowser.open(url)
    return {
        "ok": True,
        "url": url,
        "browser": "default",
        "profile_dir": "",
        "first_login": False,
        "used_fallback": True,
    }
