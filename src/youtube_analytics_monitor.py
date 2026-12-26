"""Monitoramento de Performance, Estudo Editorial e Meta de Monetização (YouTube Data API v3).

Recursos:
- Coleta 100% oficial e somente-leitura via YouTube Data API v3 (`YOUTUBE_API_KEY`).
- Multi-canal (por `@handle` ou `channel_id`, ex.: `@lanoriaencorto`), com `rpm_usd_estimado`
  editável por canal (0.05 LATAM/ES, 0.18 EN/US) e `cotacao_brl` (padrão 5.80).
- Histórico em SQLite (`assets/cache/analytics_monitor.db`) com `channels`, `channel_snapshots`
  e `video_snapshots` para cálculo real de `views_24h` e `views/hora`.
- Cruzamento automático com jobs locais (`output/sports_viral/*/sports_job_data.json` e `schedule_queue.db`)
  para anexar `qa_score`, `word_count`, `source` e horário BRT/CDMX.
- Suporte opcional pronto para YouTube Analytics API OAuth somente-leitura caso exista
  `assets/credentials/yt_analytics_client_secret.json` (puxando `averageViewPercentage` e `estimatedRevenue`).
- Metas AdSense Shorts 90d (`1.000` inscritos / `10.000.000` views + marco `500 / 3M`), estimativa de dias
  restantes e diagnóstico editorial por IA (Gemini Flash).
"""

from __future__ import annotations

from contextlib import contextmanager
import csv
import hashlib
import io
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import requests

from src import BASE_DIR, normalize_text
from src.llm_client import generate_text_llm, load_gemini_api_key, load_youtube_api_key
from src.scheduler_queue import TIKTOK_STATUSES, ScheduleQueueStore

LogCallback = Callable[[str], None]
DataChangeCallback = Callable[[], None]

ANALYTICS_DB_PATH = BASE_DIR / "assets" / "cache" / "analytics_monitor.db"
SPORTS_OUTPUT_DIR = BASE_DIR / "output" / "sports_viral"
SCHEDULE_QUEUE_DB = BASE_DIR / "assets" / "cache" / "schedule_queue.db"
CREDENTIALS_DIR = BASE_DIR / "assets" / "credentials"
YT_ANALYTICS_CLIENT_SECRET = CREDENTIALS_DIR / "yt_analytics_client_secret.json"

YT_DATA_API_BASE = "https://www.googleapis.com/youtube/v3"
YT_ANALYTICS_API_BASE = "https://youtubeanalytics.googleapis.com/v2"
YT_ANALYTICS_SCOPES = [
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly",
]

DEFAULT_RPM_BY_LANG = {
    "ES": 0.05,
    "EN": 0.18,
}
DEFAULT_BRL_RATE = 5.80

GOAL_SUBS_FULL = 1_000
GOAL_SHORTS_90D_FULL = 10_000_000
GOAL_SUBS_MID = 500
GOAL_SHORTS_90D_MID = 3_000_000


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def parse_iso8601_duration_sec(raw: str) -> int:
    """Converte duração ISO-8601 do YouTube (ex.: `PT1M3S`, `PT58S`) em segundos inteiros."""
    s = str(raw or "").strip().upper()
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", s)
    if not m:
        return 0
    hrs = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    secs = int(m.group(3) or 0)
    return hrs * 3600 + mins * 60 + secs


def _parse_iso_dt(raw: str) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def format_compact_int(value: int | float) -> str:
    n = int(round(float(value or 0)))
    if abs(n) >= 1_000_000:
        return f"{n / 1_000_000:.2f}M".replace(".", ",")
    if abs(n) >= 10_000:
        return f"{n / 1_000:.1f}k".replace(".", ",")
    return f"{n:,}".replace(",", ".")


def format_age_short(published_at: str, now_utc: datetime | None = None) -> str:
    dt = _parse_iso_dt(published_at)
    if dt is None:
        return "-"
    ref = now_utc or datetime.now(timezone.utc)
    delta_h = max(0.0, (ref - dt).total_seconds() / 3600.0)
    if delta_h < 24.0:
        return f"{int(round(delta_h))}h"
    days = int(delta_h // 24)
    if days < 30:
        return f"{days}d"
    return f"{days // 30}m"


def has_yt_analytics_oauth_secret() -> bool:
    return YT_ANALYTICS_CLIENT_SECRET.exists()


def _oauth_token_path(channel_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "", str(channel_id or "default"))[:40] or "default"
    return CREDENTIALS_DIR / f"yt_analytics_token_{safe}.json"


def has_yt_analytics_oauth_token(channel_id: str) -> bool:
    return _oauth_token_path(channel_id).exists()


def connect_yt_analytics_oauth(channel_id: str, log_cb: LogCallback | None = None) -> dict[str, Any]:
    """
    Fluxo OAuth opcional somente-leitura para YouTube Analytics API (retenção + USD real).
    Funciona se `assets/credentials/yt_analytics_client_secret.json` e `google-auth-oauthlib` estiverem presentes.
    """
    if not YT_ANALYTICS_CLIENT_SECRET.exists():
        return {
            "ok": False,
            "error": f"Coloque o JSON OAuth em {YT_ANALYTICS_CLIENT_SECRET} para ativar retenção e receita real.",
        }
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore
    except ImportError:
        return {
            "ok": False,
            "error": "Pacote opcional 'google-auth-oauthlib' não instalado (pip install google-auth-oauthlib).",
        }
    try:
        CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
        flow = InstalledAppFlow.from_client_secrets_file(str(YT_ANALYTICS_CLIENT_SECRET), scopes=YT_ANALYTICS_SCOPES)
        creds = flow.run_local_server(port=0)
        tok_path = _oauth_token_path(channel_id)
        tok_path.write_text(creds.to_json(), encoding="utf-8")
        _log(log_cb, f"[Analytics OAuth] Token somente-leitura salvo em {tok_path.name}.")
        return {"ok": True, "token_path": str(tok_path)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _fetch_optional_oauth_video_metrics(channel_id: str) -> tuple[dict[str, dict[str, float]], float | None]:
    """
    Se houver token OAuth válido para o canal, busca `averageViewPercentage` por vídeo e
    `estimatedRevenue` (últimos 90 dias) via YouTube Analytics API v2. Caso contrário, retorna `({}, None)` sem erro.
    """
    tok_path = _oauth_token_path(channel_id)
    if not tok_path.exists():
        return {}, None
    try:
        from google.auth.transport.requests import Request as GoogleAuthRequest  # type: ignore
        from google.oauth2.credentials import Credentials  # type: ignore

        creds = Credentials.from_authorized_user_file(str(tok_path), scopes=YT_ANALYTICS_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(GoogleAuthRequest())
            tok_path.write_text(creds.to_json(), encoding="utf-8")
        if not creds or not creds.valid:
            return {}, None

        end_d = datetime.now(timezone.utc).date()
        start_d = end_d - timedelta(days=90)
        headers = {"Authorization": f"Bearer {creds.token}"}

        # 1) Retenção por vídeo (últimos 90d)
        r_vid = requests.get(
            f"{YT_ANALYTICS_API_BASE}/reports",
            headers=headers,
            params={
                "ids": "channel==MINE",
                "startDate": start_d.isoformat(),
                "endDate": end_d.isoformat(),
                "dimensions": "video",
                "metrics": "averageViewPercentage,estimatedRevenue",
                "maxResults": 100,
                "sort": "-views",
            },
            timeout=15,
        )
        per_vid: dict[str, dict[str, float]] = {}
        total_rev: float | None = None
        if r_vid.status_code == 200:
            rows = (r_vid.json() or {}).get("rows") or []
            rev_sum = 0.0
            for row in rows:
                if len(row) >= 3:
                    vid_id = str(row[0])
                    avg_pct = float(row[1] or 0.0)
                    est_rev = float(row[2] or 0.0)
                    per_vid[vid_id] = {"avg_view_pct": avg_pct, "est_revenue_usd": est_rev}
                    rev_sum += est_rev
            total_rev = round(rev_sum, 2)
        return per_vid, total_rev
    except Exception:
        return {}, None


def load_job_tiktok_tracking(job_dir: Path | None) -> dict[str, str]:
    """Lê `tiktok_status`, `tiktok_url` e `tiktok_scheduled_at` de `sports_job_data.json`."""
    out = {"tiktok_status": "pendente", "tiktok_url": "", "tiktok_scheduled_at": ""}
    if not job_dir:
        return out
    jf = Path(job_dir) / "sports_job_data.json"
    if not jf.exists():
        return out
    try:
        d = json.loads(jf.read_text(encoding="utf-8"))
        st = str(d.get("tiktok_status") or "pendente").strip().lower()
        out["tiktok_status"] = st if st in TIKTOK_STATUSES else "pendente"
        out["tiktok_url"] = str(d.get("tiktok_url") or "").strip()
        out["tiktok_scheduled_at"] = str(d.get("tiktok_scheduled_at") or "").strip()
    except Exception:
        pass
    return out


def save_job_tiktok_tracking(
    job_dir: Path,
    *,
    tiktok_status: str = "pendente",
    tiktok_url: str = "",
    tiktok_scheduled_at: str = "",
    queue_store: ScheduleQueueStore | None = None,
) -> dict[str, Any]:
    """
    Persiste `tiktok_status` (`pendente`, `agendado`, `publicado`), `tiktok_url` e
    `tiktok_scheduled_at` no `sports_job_data.json` do job e sincroniza com `schedule_queue.db`.
    """
    jdir = Path(job_dir)
    jf = jdir / "sports_job_data.json"
    st = str(tiktok_status or "pendente").strip().lower()
    if st not in TIKTOK_STATUSES:
        st = "pendente"
    url_c = str(tiktok_url or "").strip()
    sched_c = str(tiktok_scheduled_at or "").strip()

    video_path_str = ""
    yt_title = ""
    if jf.exists():
        d = json.loads(jf.read_text(encoding="utf-8"))
        d["tiktok_status"] = st
        d["tiktok_url"] = url_c
        d["tiktok_scheduled_at"] = sched_c
        yt_title = str(d.get("youtube_title") or (d.get("script") or {}).get("youtube_title") or "").strip()
        mp4s = sorted(jdir.glob("*.mp4"))
        if mp4s:
            video_path_str = str(mp4s[0])
        jf.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    synced_rows = 0
    try:
        qs = queue_store if queue_store is not None else ScheduleQueueStore(SCHEDULE_QUEUE_DB)
        synced_rows = qs.sync_tiktok_tracking(
            video_path=video_path_str,
            youtube_title=yt_title,
            tiktok_status=st,
            tiktok_url=url_c,
            tiktok_scheduled_at=sched_c,
        )
    except Exception:
        synced_rows = 0

    return {
        "tiktok_status": st,
        "tiktok_url": url_c,
        "tiktok_scheduled_at": sched_c,
        "synced_queue_rows": synced_rows,
    }


_TITLE_MATCH_STOPS = {
    "que", "por", "para", "con", "del", "los", "las", "una", "uno", "ante",
    "tras", "sobre", "the", "and", "for", "with", "from", "this", "that", "shorts",
}


def _extract_title_match_tokens(raw_title: str) -> tuple[str, set[str]]:
    clean_t = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(raw_title or "")).strip()
    t_norm = re.sub(r"[^a-z0-9\s]+", " ", normalize_text(clean_t))
    t_norm = re.sub(r"\s+", " ", t_norm).strip()
    toks = {t for t in t_norm.split() if len(t) >= 3 and t not in _TITLE_MATCH_STOPS}
    return t_norm, toks


def _load_local_fabrica_jobs() -> list[dict[str, Any]]:
    """Indexa jobs locais da Fábrica TK (`sports_job_data.json` + `schedule_queue.db`) para cruzamento tolerante com YouTube e TikTok."""
    jobs: list[dict[str, Any]] = []
    if SPORTS_OUTPUT_DIR.exists():
        for jf in sorted(SPORTS_OUTPUT_DIR.glob("*/sports_job_data.json"), reverse=True)[:150]:
            try:
                d = json.loads(jf.read_text(encoding="utf-8"))
                yt_t = str(d.get("youtube_title") or (d.get("script") or {}).get("youtube_title") or "").strip()
                art = d.get("article") or {}
                qa = d.get("qa_report") or {}
                audit = d.get("audit") or {}
                t_norm, toks = _extract_title_match_tokens(yt_t)
                alt_raws = [
                    str((d.get("script") or {}).get("youtube_title") or ""),
                    str(qa.get("previous_youtube_title") or ""),
                    str(qa.get("improved_title") or ""),
                    str(art.get("title") or ""),
                ]
                alt_norms: list[str] = []
                all_toks = set(toks)
                for ar in alt_raws:
                    an, at = _extract_title_match_tokens(ar)
                    if an and an != t_norm and an not in alt_norms:
                        alt_norms.append(an)
                    all_toks.update(at)
                if not all_toks:
                    continue
                tt_st = str(d.get("tiktok_status") or "pendente").strip().lower()
                if tt_st not in TIKTOK_STATUSES:
                    tt_st = "pendente"
                jobs.append(
                    {
                        "title_norm": t_norm,
                        "alt_titles": alt_norms,
                        "tokens": toks or all_toks,
                        "all_tokens": all_toks,
                        "ts": jf.stat().st_mtime,
                        "job_dir": str(jf.parent),
                        "qa_score": int(qa.get("score") or 0),
                        "word_count": int(audit.get("wordCount") or (d.get("script") or {}).get("word_count") or 0),
                        "duration_sec": float(d.get("durationSec") or 0.0),
                        "source": str(art.get("source") or ""),
                        "slot_brt": "",
                        "tiktok_status": tt_st,
                        "tiktok_url": str(d.get("tiktok_url") or "").strip(),
                        "tiktok_scheduled_at": str(d.get("tiktok_scheduled_at") or "").strip(),
                    }
                )
            except Exception:
                continue

    if SCHEDULE_QUEUE_DB.exists():
        try:
            conn = sqlite3.connect(str(SCHEDULE_QUEUE_DB), timeout=5.0)
            conn.row_factory = sqlite3.Row
            try:
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(queue_items)").fetchall()}
                tt_sel = (
                    ", tiktok_status, tiktok_url, tiktok_scheduled_at"
                    if {"tiktok_status", "tiktok_url", "tiktok_scheduled_at"}.issubset(cols)
                    else ""
                )
                rows = conn.execute(
                    f"SELECT youtube_title, scheduled_for_brt, qa_score, created_at{tt_sel} FROM queue_items WHERE youtube_title != '' ORDER BY id DESC LIMIT 100"
                ).fetchall()
            finally:
                conn.close()
            for r in rows:
                t_norm, toks = _extract_title_match_tokens(str(r["youtube_title"] or ""))
                if not toks:
                    continue
                r_dict = dict(r)
                q_tt_st = str(r_dict.get("tiktok_status") or "pendente").strip().lower()
                if q_tt_st not in TIKTOK_STATUSES:
                    q_tt_st = "pendente"
                q_tt_url = str(r_dict.get("tiktok_url") or "").strip()
                q_tt_sched = str(r_dict.get("tiktok_scheduled_at") or "").strip()
                matched_existing = False
                for j in jobs:
                    if j["title_norm"] == t_norm or t_norm in (j.get("alt_titles") or []):
                        j["slot_brt"] = str(r_dict.get("scheduled_for_brt") or "")
                        if not j["qa_score"] and r_dict.get("qa_score"):
                            j["qa_score"] = int(r_dict["qa_score"])
                        if j["tiktok_status"] == "pendente" and q_tt_st != "pendente":
                            j["tiktok_status"] = q_tt_st
                        if not j["tiktok_url"] and q_tt_url:
                            j["tiktok_url"] = q_tt_url
                        if not j["tiktok_scheduled_at"] and q_tt_sched:
                            j["tiktok_scheduled_at"] = q_tt_sched
                        matched_existing = True
                        break
                if not matched_existing:
                    jobs.append(
                        {
                            "title_norm": t_norm,
                            "alt_titles": [],
                            "tokens": toks,
                            "all_tokens": set(toks),
                            "ts": datetime.now(timezone.utc).timestamp(),
                            "job_dir": "",
                            "qa_score": int(r_dict.get("qa_score") or 0),
                            "word_count": 0,
                            "duration_sec": 0.0,
                            "source": "",
                            "slot_brt": str(r_dict.get("scheduled_for_brt") or ""),
                            "tiktok_status": q_tt_st,
                            "tiktok_url": q_tt_url,
                            "tiktok_scheduled_at": q_tt_sched,
                        }
                    )
        except Exception:
            pass
    return jobs


def _match_local_job_for_video(title: str, published_at: str, local_jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Vincula vídeo do YouTube/TikTok ao job local correspondente por título normalizado (tolerante) + proximidade de data."""
    if not local_jobs:
        return None
    t_norm, v_toks = _extract_title_match_tokens(title)
    if not v_toks and not t_norm:
        return None
    pub_dt = _parse_iso_dt(published_at)
    pub_ts = pub_dt.timestamp() if pub_dt else 0.0

    best_job: dict[str, Any] | None = None
    best_score = 0.0
    for j in local_jobs:
        cand_norms = [str(j.get("title_norm") or "")] + [str(a) for a in (j.get("alt_titles") or [])]
        status_bonus = 0.03 if str(j.get("tiktok_status") or "pendente") != "pendente" else 0.0
        for cn in cand_norms:
            if not cn:
                continue
            if t_norm == cn or (len(t_norm) >= 22 and len(cn) >= 22 and (t_norm[:24] == cn[:24] or t_norm in cn or cn in t_norm)):
                sc_ex = 1.0 + status_bonus
                if sc_ex > best_score:
                    best_score = sc_ex
                    best_job = j
                break
        if best_score >= 1.03:
            return best_job

        j_toks = j.get("tokens") or set()
        j_all = j.get("all_tokens") or j_toks
        inter_main = v_toks & j_toks
        inter_all = v_toks & j_all
        if len(inter_all) < 2:
            continue
        min_len = max(1, min(len(v_toks), len(j_toks or j_all)))
        overlap_main = len(inter_main) / float(min_len)
        jacc_main = len(inter_main) / float(max(1, len(v_toks | j_toks)))
        overlap_all = len(inter_all) / float(max(1, len(v_toks)))
        sim = max(jacc_main, overlap_main * 0.92, overlap_all * 0.78)

        # Se a data estiver muito distante (>21d), exige alta similaridade de título
        if pub_ts > 0 and j["ts"] > 0 and abs(pub_ts - j["ts"]) > 21 * 86400.0 and sim < 0.72:
            continue

        if (jacc_main >= 0.35 or overlap_main >= 0.55 or overlap_all >= 0.65) and (sim + status_bonus) > best_score:
            best_score = sim + status_bonus
            best_job = j
    return best_job


class AnalyticsMonitorStore:
    """Persistência SQLite thread-safe de canais, snapshots e métricas de vídeos."""

    def __init__(self, db_path: Path = ANALYTICS_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channels (
                    channel_id TEXT PRIMARY KEY,
                    handle TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    uploads_playlist_id TEXT NOT NULL DEFAULT '',
                    niche_lang TEXT NOT NULL DEFAULT 'ES',
                    rpm_usd_estimado REAL NOT NULL DEFAULT 0.05,
                    cotacao_brl REAL NOT NULL DEFAULT 5.80,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT NOT NULL,
                    subscribers INTEGER NOT NULL DEFAULT 0,
                    total_views INTEGER NOT NULL DEFAULT 0,
                    video_count INTEGER NOT NULL DEFAULT 0,
                    oauth_revenue_90d_usd REAL,
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS video_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    is_short INTEGER NOT NULL DEFAULT 1,
                    views INTEGER NOT NULL DEFAULT 0,
                    likes INTEGER NOT NULL DEFAULT 0,
                    comments INTEGER NOT NULL DEFAULT 0,
                    avg_view_pct REAL NOT NULL DEFAULT 0.0,
                    est_revenue_usd REAL NOT NULL DEFAULT 0.0,
                    local_qa_score INTEGER NOT NULL DEFAULT 0,
                    local_word_count INTEGER NOT NULL DEFAULT 0,
                    local_source TEXT NOT NULL DEFAULT '',
                    local_slot_brt TEXT NOT NULL DEFAULT '',
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tiktok_video_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel_id TEXT NOT NULL,
                    tiktok_video_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    tiktok_url TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    views INTEGER NOT NULL DEFAULT 0,
                    likes INTEGER NOT NULL DEFAULT 0,
                    comments INTEGER NOT NULL DEFAULT 0,
                    shares INTEGER NOT NULL DEFAULT 0,
                    avg_watch_time_sec REAL NOT NULL DEFAULT 0.0,
                    local_qa_score INTEGER NOT NULL DEFAULT 0,
                    local_job_dir TEXT NOT NULL DEFAULT '',
                    local_slot_brt TEXT NOT NULL DEFAULT '',
                    captured_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ch_snap_chan_time ON channel_snapshots (channel_id, captured_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_vid_snap_chan_vid_time ON video_snapshots (channel_id, video_id, captured_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tt_snap_chan_vid_time ON tiktok_video_snapshots (channel_id, tiktok_video_id, captured_at)"
            )

    def list_channels(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM channels ORDER BY created_at ASC").fetchall()
            return [dict(r) for r in rows]

    def get_channel(self, channel_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
            return dict(row) if row else None

    def upsert_channel(
        self,
        *,
        channel_id: str,
        handle: str,
        title: str,
        uploads_playlist_id: str,
        niche_lang: str = "ES",
        rpm_usd_estimado: float | None = None,
        cotacao_brl: float = DEFAULT_BRL_RATE,
    ) -> dict[str, Any]:
        lang_clean = "EN" if str(niche_lang or "").upper().startswith("EN") else "ES"
        rpm = float(rpm_usd_estimado if rpm_usd_estimado is not None else DEFAULT_RPM_BY_LANG[lang_clean])
        brl = max(0.5, float(cotacao_brl or DEFAULT_BRL_RATE))
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT channel_id FROM channels WHERE channel_id = ?", (channel_id,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE channels
                    SET handle=?, title=?, uploads_playlist_id=?, niche_lang=?,
                        rpm_usd_estimado=?, cotacao_brl=?, updated_at=?
                    WHERE channel_id=?
                    """,
                    (handle, title, uploads_playlist_id, lang_clean, rpm, brl, now_iso, channel_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO channels (
                        channel_id, handle, title, uploads_playlist_id, niche_lang,
                        rpm_usd_estimado, cotacao_brl, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (channel_id, handle, title, uploads_playlist_id, lang_clean, rpm, brl, now_iso, now_iso),
                )
        return self.get_channel(channel_id) or {}

    def update_channel_financials(self, channel_id: str, rpm_usd_estimado: float, cotacao_brl: float) -> dict[str, Any]:
        rpm = max(0.001, float(rpm_usd_estimado))
        brl = max(0.5, float(cotacao_brl))
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE channels SET rpm_usd_estimado=?, cotacao_brl=?, updated_at=? WHERE channel_id=?",
                (rpm, brl, now_iso, channel_id),
            )
        return self.get_channel(channel_id) or {}

    def insert_channel_snapshot(
        self,
        channel_id: str,
        subscribers: int,
        total_views: int,
        video_count: int,
        oauth_revenue_90d_usd: float | None = None,
        captured_at: str | None = None,
    ) -> None:
        ts_iso = captured_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO channel_snapshots (
                    channel_id, subscribers, total_views, video_count, oauth_revenue_90d_usd, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (channel_id, int(subscribers), int(total_views), int(video_count), oauth_revenue_90d_usd, ts_iso),
            )

    def insert_video_snapshots(self, channel_id: str, videos: list[dict[str, Any]], captured_at: str | None = None) -> None:
        ts_iso = captured_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            for v in videos:
                conn.execute(
                    """
                    INSERT INTO video_snapshots (
                        channel_id, video_id, title, published_at, duration_sec, is_short,
                        views, likes, comments, avg_view_pct, est_revenue_usd,
                        local_qa_score, local_word_count, local_source, local_slot_brt, captured_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        channel_id,
                        str(v["video_id"]),
                        str(v.get("title") or ""),
                        str(v.get("published_at") or ""),
                        int(v.get("duration_sec") or 0),
                        1 if v.get("is_short") else 0,
                        int(v.get("views") or 0),
                        int(v.get("likes") or 0),
                        int(v.get("comments") or 0),
                        float(v.get("avg_view_pct") or 0.0),
                        float(v.get("est_revenue_usd") or 0.0),
                        int(v.get("local_qa_score") or 0),
                        int(v.get("local_word_count") or 0),
                        str(v.get("local_source") or ""),
                        str(v.get("local_slot_brt") or ""),
                        ts_iso,
                    ),
                )

    def get_channel_snapshots(self, channel_id: str, limit: int = 90) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM channel_snapshots WHERE channel_id=? ORDER BY captured_at DESC LIMIT ?",
                (channel_id, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_latest_videos_with_deltas(self, channel_id: str) -> list[dict[str, Any]]:
        """Retorna o snapshot mais recente de cada vídeo do canal + cálculo de `views_24h`, `views_per_hour` e engajamento."""
        now_utc = datetime.now(timezone.utc)
        cutoff_24h = (now_utc - timedelta(hours=24)).isoformat(timespec="seconds")

        with self._lock, self._connect() as conn:
            latest_rows = conn.execute(
                """
                SELECT vs.*
                FROM video_snapshots vs
                INNER JOIN (
                    SELECT video_id, MAX(id) AS max_id
                    FROM video_snapshots
                    WHERE channel_id = ?
                    GROUP BY video_id
                ) latest ON vs.id = latest.max_id
                ORDER BY vs.published_at DESC
                LIMIT 60
                """,
                (channel_id,),
            ).fetchall()

            # Pega o snapshot mais antigo dentro das últimas ~24h (ou anterior mais próximo) para cada vídeo
            old_rows = conn.execute(
                """
                SELECT video_id, views, captured_at
                FROM video_snapshots
                WHERE channel_id = ? AND captured_at >= ?
                ORDER BY captured_at ASC
                """,
                (channel_id, cutoff_24h),
            ).fetchall()

        earliest_24h: dict[str, tuple[int, str]] = {}
        for r in old_rows:
            vid = str(r["video_id"])
            if vid not in earliest_24h:
                earliest_24h[vid] = (int(r["views"] or 0), str(r["captured_at"] or ""))

        out: list[dict[str, Any]] = []
        for r in latest_rows:
            d = dict(r)
            views = int(d.get("views") or 0)
            likes = int(d.get("likes") or 0)
            comments = int(d.get("comments") or 0)
            pub_dt = _parse_iso_dt(str(d.get("published_at") or ""))
            age_h = max(0.5, (now_utc - pub_dt).total_seconds() / 3600.0) if pub_dt else 24.0

            # Ganho 24h e velocidade views/h
            vid_id = str(d["video_id"])
            if age_h <= 24.0:
                views_24h = views
                vph = views / max(0.5, age_h)
            elif vid_id in earliest_24h:
                old_v, old_ts = earliest_24h[vid_id]
                old_dt = _parse_iso_dt(old_ts)
                cur_dt = _parse_iso_dt(str(d.get("captured_at") or ""))
                span_h = max(0.0, (cur_dt - old_dt).total_seconds() / 3600.0) if (old_dt and cur_dt) else 0.0
                if span_h >= 0.5:
                    views_24h = max(0, views - old_v)
                    vph = views_24h / span_h
                else:
                    views_24h = 0
                    vph = views / max(1.0, age_h)
            else:
                views_24h = 0
                vph = views / max(1.0, age_h)

            eng_pct = ((likes + comments) / float(views) * 100.0) if views > 0 else 0.0
            c_per_1k = (comments / (float(views) / 1000.0)) if views > 0 else 0.0

            d["is_short"] = bool(d.get("is_short"))
            d["views_24h"] = int(views_24h)
            d["views_per_hour"] = round(vph, 1)
            d["engagement_pct"] = round(eng_pct, 2)
            d["comments_per_1k"] = round(c_per_1k, 2)
            d["age_hours"] = round(age_h, 1)
            d["age_label"] = format_age_short(str(d.get("published_at") or ""), now_utc=now_utc)
            out.append(d)
        return out

    def insert_tiktok_video_snapshots(
        self,
        channel_id: str,
        videos: list[dict[str, Any]],
        captured_at: str | None = None,
    ) -> None:
        ts_iso = captured_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connect() as conn:
            for v in videos:
                conn.execute(
                    """
                    INSERT INTO tiktok_video_snapshots (
                        channel_id, tiktok_video_id, title, tiktok_url, published_at,
                        duration_sec, views, likes, comments, shares, avg_watch_time_sec,
                        local_qa_score, local_job_dir, local_slot_brt, captured_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        channel_id,
                        str(v["tiktok_video_id"]),
                        str(v.get("title") or ""),
                        str(v.get("tiktok_url") or ""),
                        str(v.get("published_at") or ""),
                        int(v.get("duration_sec") or 0),
                        int(v.get("views") or 0),
                        int(v.get("likes") or 0),
                        int(v.get("comments") or 0),
                        int(v.get("shares") or 0),
                        float(v.get("avg_watch_time_sec") or 0.0),
                        int(v.get("local_qa_score") or 0),
                        str(v.get("local_job_dir") or ""),
                        str(v.get("local_slot_brt") or ""),
                        ts_iso,
                    ),
                )

    def get_latest_tiktok_videos_with_deltas(self, channel_id: str) -> list[dict[str, Any]]:
        """Retorna o snapshot mais recente de cada vídeo TikTok importado + cálculo de `views_24h` e engajamento."""
        now_utc = datetime.now(timezone.utc)
        cutoff_24h = (now_utc - timedelta(hours=24)).isoformat(timespec="seconds")

        with self._lock, self._connect() as conn:
            latest_rows = conn.execute(
                """
                SELECT ts.*
                FROM tiktok_video_snapshots ts
                INNER JOIN (
                    SELECT tiktok_video_id, MAX(id) AS max_id
                    FROM tiktok_video_snapshots
                    WHERE channel_id = ?
                    GROUP BY tiktok_video_id
                ) latest ON ts.id = latest.max_id
                ORDER BY ts.published_at DESC, ts.id DESC
                LIMIT 80
                """,
                (channel_id,),
            ).fetchall()

            old_rows = conn.execute(
                """
                SELECT tiktok_video_id, views, captured_at
                FROM tiktok_video_snapshots
                WHERE channel_id = ? AND captured_at >= ?
                ORDER BY captured_at ASC
                """,
                (channel_id, cutoff_24h),
            ).fetchall()

        earliest_24h: dict[str, tuple[int, str]] = {}
        for r in old_rows:
            vid = str(r["tiktok_video_id"])
            if vid not in earliest_24h:
                earliest_24h[vid] = (int(r["views"] or 0), str(r["captured_at"] or ""))

        out: list[dict[str, Any]] = []
        for r in latest_rows:
            d = dict(r)
            views = int(d.get("views") or 0)
            likes = int(d.get("likes") or 0)
            comments = int(d.get("comments") or 0)
            shares = int(d.get("shares") or 0)
            pub_dt = _parse_iso_dt(str(d.get("published_at") or ""))
            age_h = max(0.5, (now_utc - pub_dt).total_seconds() / 3600.0) if pub_dt else 24.0

            vid_id = str(d["tiktok_video_id"])
            if age_h <= 24.0:
                views_24h = views
                vph = views / max(0.5, age_h)
            elif vid_id in earliest_24h:
                old_v, old_ts = earliest_24h[vid_id]
                old_dt = _parse_iso_dt(old_ts)
                cur_dt = _parse_iso_dt(str(d.get("captured_at") or ""))
                span_h = max(0.0, (cur_dt - old_dt).total_seconds() / 3600.0) if (old_dt and cur_dt) else 0.0
                if span_h >= 0.5:
                    views_24h = max(0, views - old_v)
                    vph = views_24h / span_h
                else:
                    views_24h = 0
                    vph = views / max(1.0, age_h)
            else:
                views_24h = 0
                vph = views / max(1.0, age_h)

            eng_pct = ((likes + comments + shares) / float(views) * 100.0) if views > 0 else 0.0
            c_per_1k = (comments / (float(views) / 1000.0)) if views > 0 else 0.0

            d["video_id"] = vid_id
            d["platform"] = "tiktok"
            d["is_short"] = True
            d["views_24h"] = int(views_24h)
            d["views_per_hour"] = round(vph, 1)
            d["engagement_pct"] = round(eng_pct, 2)
            d["comments_per_1k"] = round(c_per_1k, 2)
            d["age_hours"] = round(age_h, 1)
            d["age_label"] = format_age_short(str(d.get("published_at") or ""), now_utc=now_utc)
            out.append(d)
        return out


def fetch_youtube_channel_by_handle_or_id(
    handle_or_id: str,
    api_key: str,
) -> dict[str, Any]:
    """Resolve canal via YouTube Data API v3 (`forHandle` ou `id`) sem scraping."""
    raw = str(handle_or_id or "").strip()
    if not raw:
        raise ValueError("Informe o @handle (ex.: @lanoriaencorto) ou channel_id (UC...).")
    if not api_key:
        raise RuntimeError("Configure a YouTube Data API Key em Configurações antes de buscar canais.")

    params: dict[str, str] = {
        "part": "snippet,statistics,contentDetails",
        "key": api_key,
    }
    if re.match(r"^UC[A-Za-z0-9_-]{20,}$", raw):
        params["id"] = raw
    else:
        handle_clean = raw if raw.startswith("@") else f"@{raw}"
        params["forHandle"] = handle_clean

    r = requests.get(f"{YT_DATA_API_BASE}/channels", params=params, timeout=12)
    if r.status_code != 200:
        raise RuntimeError(f"YouTube Data API v3 erro HTTP {r.status_code}: {r.text[:220]}")
    items = (r.json() or {}).get("items") or []
    if not items:
        raise RuntimeError(f"Canal '{raw}' não encontrado na YouTube Data API v3.")

    ch = items[0]
    snip = ch.get("snippet") or {}
    stats = ch.get("statistics") or {}
    cd = (ch.get("contentDetails") or {}).get("relatedPlaylists") or {}
    custom_url = str(snip.get("customUrl") or "").strip()
    if custom_url and not custom_url.startswith("@"):
        custom_url = f"@{custom_url}"
    return {
        "channel_id": str(ch["id"]),
        "handle": custom_url or (raw if raw.startswith("@") else ""),
        "title": str(snip.get("title") or raw),
        "uploads_playlist_id": str(cd.get("uploads") or ""),
        "subscribers": int(stats.get("subscriberCount") or 0),
        "total_views": int(stats.get("viewCount") or 0),
        "video_count": int(stats.get("videoCount") or 0),
    }


def refresh_channel_metrics(
    store: AnalyticsMonitorStore,
    channel_id: str,
    api_key: str | None = None,
    max_videos: int = 50,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """Coleta métricas oficiais do canal + até 50 vídeos recentes via YouTube Data API v3 e grava snapshots no SQLite."""
    key = (api_key or "").strip() or load_youtube_api_key()
    if not key:
        raise RuntimeError("Configure a YouTube Data API Key em Configurações antes de atualizar métricas.")

    ch_rec = store.get_channel(channel_id)
    if not ch_rec:
        raise RuntimeError(f"Canal {channel_id} não cadastrado.")

    _log(log_cb, f"[Métricas] Atualizando {ch_rec.get('title') or ch_rec.get('handle')} via YouTube Data API v3...")
    live_ch = fetch_youtube_channel_by_handle_or_id(channel_id, api_key=key)
    uploads_pid = live_ch["uploads_playlist_id"] or str(ch_rec.get("uploads_playlist_id") or "")

    store.upsert_channel(
        channel_id=live_ch["channel_id"],
        handle=live_ch["handle"] or str(ch_rec.get("handle") or ""),
        title=live_ch["title"],
        uploads_playlist_id=uploads_pid,
        niche_lang=str(ch_rec.get("niche_lang") or "ES"),
        rpm_usd_estimado=float(ch_rec.get("rpm_usd_estimado") or 0.05),
        cotacao_brl=float(ch_rec.get("cotacao_brl") or DEFAULT_BRL_RATE),
    )

    # 1) Lista até 50 vídeos da playlist `uploads`
    video_ids: list[str] = []
    if uploads_pid:
        r_pl = requests.get(
            f"{YT_DATA_API_BASE}/playlistItems",
            params={
                "part": "contentDetails",
                "playlistId": uploads_pid,
                "maxResults": min(50, max(1, int(max_videos))),
                "key": key,
            },
            timeout=12,
        )
        if r_pl.status_code == 200:
            for item in (r_pl.json() or {}).get("items") or []:
                vid = str(((item.get("contentDetails") or {}).get("videoId")) or "").strip()
                if vid and vid not in video_ids:
                    video_ids.append(vid)

    # 2) OAuth opcional (retenção + USD real, se conectado)
    oauth_per_vid, oauth_rev_90d = _fetch_optional_oauth_video_metrics(channel_id)

    # 3) Batch details em `videos` (máx. 50 IDs por chamada) + cruzamento com jobs locais da Fábrica TK
    local_jobs = _load_local_fabrica_jobs()
    parsed_videos: list[dict[str, Any]] = []
    if video_ids:
        r_v = requests.get(
            f"{YT_DATA_API_BASE}/videos",
            params={
                "part": "snippet,contentDetails,statistics",
                "id": ",".join(video_ids[:50]),
                "key": key,
            },
            timeout=15,
        )
        if r_v.status_code != 200:
            raise RuntimeError(f"YouTube Data API v3 /videos HTTP {r_v.status_code}: {r_v.text[:220]}")
        for item in (r_v.json() or {}).get("items") or []:
            vid_id = str(item.get("id") or "")
            snip = item.get("snippet") or {}
            cd = item.get("contentDetails") or {}
            stats = item.get("statistics") or {}
            title = str(snip.get("title") or "")
            pub_at = str(snip.get("publishedAt") or "")
            dur_s = parse_iso8601_duration_sec(str(cd.get("duration") or ""))
            is_short = dur_s <= 180

            matched_job = _match_local_job_for_video(title, pub_at, local_jobs)
            oauth_m = oauth_per_vid.get(vid_id) or {}

            parsed_videos.append(
                {
                    "video_id": vid_id,
                    "title": title,
                    "published_at": pub_at,
                    "duration_sec": dur_s,
                    "is_short": is_short,
                    "views": int(stats.get("viewCount") or 0),
                    "likes": int(stats.get("likeCount") or 0),
                    "comments": int(stats.get("commentCount") or 0),
                    "avg_view_pct": float(oauth_m.get("avg_view_pct") or 0.0),
                    "est_revenue_usd": float(oauth_m.get("est_revenue_usd") or 0.0),
                    "local_qa_score": int((matched_job or {}).get("qa_score") or 0),
                    "local_word_count": int((matched_job or {}).get("word_count") or 0),
                    "local_source": str((matched_job or {}).get("source") or ""),
                    "local_slot_brt": str((matched_job or {}).get("slot_brt") or ""),
                }
            )

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.insert_channel_snapshot(
        channel_id=channel_id,
        subscribers=live_ch["subscribers"],
        total_views=live_ch["total_views"],
        video_count=live_ch["video_count"],
        oauth_revenue_90d_usd=oauth_rev_90d,
        captured_at=now_iso,
    )
    if parsed_videos:
        store.insert_video_snapshots(channel_id, parsed_videos, captured_at=now_iso)

    _log(
        log_cb,
        f"[Métricas] ✔ {live_ch['title']}: {live_ch['subscribers']} inscritos • {live_ch['total_views']} views • {len(parsed_videos)} vídeo(s) sincronizado(s).",
    )
    return build_channel_dashboard_summary(store, channel_id)


_TZ_BRT = timezone(timedelta(hours=-3))
_TZ_CDMX = timezone(timedelta(hours=-6))
MATURATION_HOURS = 24.0

METRICS_SOURCES = ("YouTube", "TikTok", "Consolidado")

_TIKTOK_CSV_COL_ALIASES: dict[str, tuple[str, ...]] = {
    "title": (
        "video title",
        "title",
        "titulo",
        "titulo do video",
        "titulo del video",
        "description",
        "descricao",
        "descripcion",
        "caption",
        "legenda",
        "nome do video",
        "video name",
        "video",
    ),
    "url": (
        "video link",
        "link",
        "url",
        "video url",
        "link do video",
        "enlace",
        "enlace del video",
        "permalink",
    ),
    "post_time": (
        "post time",
        "posted",
        "post date",
        "publish time",
        "published",
        "published at",
        "time posted",
        "create time",
        "horario",
        "horario de publicacao",
        "data de publicacao",
        "hora de publicacao",
        "publicado em",
        "data",
        "fecha de publicacion",
        "hora de publicacion",
        "publicado el",
        "fecha",
        "date",
    ),
    "views": (
        "total views",
        "video views",
        "views",
        "visualizacoes",
        "visualizaciones",
        "reproducoes",
        "reproducciones",
        "plays",
        "vistas",
    ),
    "likes": (
        "total likes",
        "likes",
        "curtidas",
        "me gusta",
        "gostos",
    ),
    "comments": (
        "total comments",
        "comments",
        "comentarios",
    ),
    "shares": (
        "total shares",
        "shares",
        "compartilhamentos",
        "compartidos",
        "veces compartido",
        "partilhas",
    ),
    "avg_watch_time": (
        "average watch time",
        "avg watch time",
        "average view duration",
        "tempo medio de exibicao",
        "tempo medio de visualizacao",
        "tempo medio assistido",
        "tiempo medio de reproduccion",
        "tiempo promedio de visualizacion",
        "tiempo promedio de reproduccion",
        "duracion media",
    ),
    "duration": (
        "video duration",
        "duration",
        "duracao",
        "duracao do video",
        "duracion",
        "duracion del video",
        "length",
    ),
}

_MONTH_MAP_MULTI = {
    "jan": 1, "ene": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4,
    "mai": 5, "may": 5, "jun": 6, "jul": 7, "ago": 8, "aug": 8,
    "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dic": 12, "dec": 12,
}


def _norm_csv_header(raw: str) -> str:
    s = normalize_text(str(raw or "").strip().lstrip("\ufeff"))
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _map_tiktok_csv_headers(headers: list[str]) -> dict[str, str]:
    """Mapeia cabeçalhos tolerantes PT/ES/EN do CSV do TikTok Studio para nomes canônicos."""
    mapped: dict[str, str] = {}
    norm_to_raw = [(h, _norm_csv_header(h)) for h in headers]
    for canon, aliases in _TIKTOK_CSV_COL_ALIASES.items():
        # 1) Match exato
        for raw_h, nh in norm_to_raw:
            if nh in aliases:
                mapped[canon] = raw_h
                break
        if canon in mapped:
            continue
        # 2) Match parcial (ex.: "Average watch time (s)" ou "Visualizações totais")
        for raw_h, nh in norm_to_raw:
            if any(al in nh for al in aliases if len(al) >= 4):
                mapped[canon] = raw_h
                break
    return mapped


def _parse_metric_int(raw: Any) -> int:
    """Interpreta inteiros com separadores PT/EN ou sufixos K/M (ex.: `1.234`, `1,234`, `12.5K`, `1,2M`)."""
    s = str(raw or "").strip().upper()
    if not s or s in ("-", "--", "N/A", "NULL", "NONE"):
        return 0
    s = s.replace("\u00a0", "").replace(" ", "")
    mult = 1.0
    if s.endswith("K"):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith("M"):
        mult = 1_000_000.0
        s = s[:-1]
    elif s.endswith("B"):
        mult = 1_000_000_000.0
        s = s[:-1]
    # Remove texto extra mantendo dígitos, ponto e vírgula
    s = re.sub(r"[^0-9.,]", "", s)
    if not s:
        return 0
    if mult > 1.0:
        s = s.replace(",", ".")
        try:
            return int(round(float(s) * mult))
        except Exception:
            return 0
    # Sem sufixo: decide se `.` ou `,` são separador de milhar
    if "," in s and "." in s:
        # Último separador seguido de exatamente 2 dígitos = decimal; senão remove ambos
        if re.search(r"[.,]\d{1,2}$", s):
            sep = "," if s.rfind(",") > s.rfind(".") else "."
            other = "." if sep == "," else ","
            s = s.replace(other, "").replace(sep, ".")
        else:
            s = s.replace(",", "").replace(".", "")
    elif re.match(r"^\d{1,3}([.,]\d{3})+$", s):
        s = s.replace(",", "").replace(".", "")
    else:
        s = s.replace(",", ".")
    try:
        return int(round(float(s)))
    except Exception:
        return 0


def _parse_duration_or_watch_sec(raw: Any) -> float:
    """Converte tempo médio ou duração (`18.4s`, `18,4 s`, `0:18`, `00:01:05`, `24`) para segundos float."""
    s = str(raw or "").strip().lower()
    if not s or s in ("-", "--", "n/a"):
        return 0.0
    # Formato HH:MM:SS ou MM:SS
    m_col = re.match(r"^(\d+):(\d{1,2})(?::(\d{1,2}(?:[.,]\d+)?))?$", s)
    if m_col:
        if m_col.group(3) is not None:
            return int(m_col.group(1)) * 3600.0 + int(m_col.group(2)) * 60.0 + float(m_col.group(3).replace(",", "."))
        return int(m_col.group(1)) * 60.0 + float(m_col.group(2).replace(",", "."))
    # Formato "1m 12s"
    m_ms = re.match(r"^(\d+)\s*m(?:in)?\s*(\d+(?:[.,]\d+)?)?\s*s?$", s)
    if m_ms:
        return int(m_ms.group(1)) * 60.0 + float((m_ms.group(2) or "0").replace(",", "."))
    # Número simples com ou sem "s"/"seg"
    m_num = re.search(r"(\d+(?:[.,]\d+)?)", s)
    if m_num:
        try:
            return round(float(m_num.group(1).replace(",", ".")), 2)
        except Exception:
            return 0.0
    return 0.0


def _parse_flexible_post_time(raw: Any) -> str:
    """Converte datas PT/ES/EN do TikTok Studio para ISO-8601 UTC (timestamps sem fuso assumem BRT UTC-3)."""
    s = str(raw or "").strip()
    if not s or s in ("-", "--", "N/A"):
        return ""
    # 1) ISO direto
    dt = _parse_iso_dt(s)
    if dt is not None:
        # Se a string original não tinha fuso (`Z` ou `+/-HH:MM`), assume BRT para coerência local
        if not re.search(r"(?:Z|[+-]\d{2}:?\d{2})$", s, re.IGNORECASE):
            dt = dt.replace(tzinfo=_TZ_BRT)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

    # 2) Formatos numéricos comuns (PT/ES/EN)
    fmts = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %H:%M",
        "%d/%m/%Y",
        "%Y-%m-%d",
        "%b %d, %Y %I:%M %p",
        "%b %d, %Y %H:%M",
        "%B %d, %Y %I:%M %p",
        "%b %d, %Y",
    )
    for fmt in fmts:
        try:
            parsed = datetime.strptime(s, fmt).replace(tzinfo=_TZ_BRT)
            return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
        except Exception:
            continue

    # 3) Datas textuais PT/ES (ex.: "25 dez 2026 19:00" ou "25 dic 2026, 16:00")
    s_norm = normalize_text(s)
    m_txt = re.search(
        r"(\d{1,2})\s+(?:de\s+)?([a-z]{3,})\s+(?:de\s+)?(\d{4})(?:[,\s]+(\d{1,2}):(\d{2}))?",
        s_norm,
    )
    if m_txt:
        day = int(m_txt.group(1))
        mon = _MONTH_MAP_MULTI.get(m_txt.group(2)[:3])
        yr = int(m_txt.group(3))
        hh = int(m_txt.group(4) or 12)
        mm = int(m_txt.group(5) or 0)
        if mon:
            try:
                parsed = datetime(yr, mon, day, hh, mm, tzinfo=_TZ_BRT)
                return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")
            except Exception:
                pass
    return ""


def _extract_tiktok_video_id(url: str, title: str, published_at: str) -> str:
    m = re.search(r"/video/(\d{8,})", str(url or ""))
    if m:
        return f"tt_{m.group(1)}"
    clean_t = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(title or "")).strip()
    key = f"{normalize_text(clean_t)[:80]}|{str(published_at or '')[:10]}"
    return "tt_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:14]


def import_tiktok_studio_csv(
    store: AnalyticsMonitorStore,
    channel_id: str,
    csv_path: str | Path,
    *,
    log_cb: LogCallback | None = None,
    queue_store: ScheduleQueueStore | None = None,
) -> dict[str, Any]:
    """
    Importa CSV exportado do TikTok Studio (colunas PT/ES/EN), faz match por título/data com
    jobs locais do clube, grava snapshot histórico no SQLite e atualiza `tiktok_status='publicado'`
    nos jobs vinculados. 100% offline/seguro (zero scraping).
    """
    ch_rec = store.get_channel(channel_id)
    if not ch_rec:
        raise RuntimeError("Selecione ou cadastre um canal antes de importar o CSV do TikTok Studio.")

    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Arquivo CSV não encontrado: {path}")

    raw_bytes = path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text.strip():
        raise ValueError("Arquivo CSV está vazio.")

    sample = "\n".join(text.splitlines()[:8])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except Exception:
        delimiter = ";" if sample.count(";") > sample.count(",") else ","

    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise ValueError("Cabeçalho CSV inválido ou ausente.")

    col_map = _map_tiktok_csv_headers(list(reader.fieldnames))
    if "title" not in col_map and "views" not in col_map:
        raise ValueError(
            f"Colunas do TikTok Studio não reconhecidas no CSV ({', '.join(reader.fieldnames[:6])}). "
            "Esperado colunas como Video title/Título, Views/Visualizações, Likes/Curtidas, Post time/Horário."
        )

    local_jobs = _load_local_fabrica_jobs()
    parsed: list[dict[str, Any]] = []
    matched_jobs_count = 0

    for row in reader:
        if not row:
            continue
        title = str(row.get(col_map.get("title", ""), "") or "").strip()
        url = str(row.get(col_map.get("url", ""), "") or "").strip()
        views = _parse_metric_int(row.get(col_map.get("views", ""), 0))
        likes = _parse_metric_int(row.get(col_map.get("likes", ""), 0))
        comments = _parse_metric_int(row.get(col_map.get("comments", ""), 0))
        shares = _parse_metric_int(row.get(col_map.get("shares", ""), 0))
        avg_watch = _parse_duration_or_watch_sec(row.get(col_map.get("avg_watch_time", ""), 0))
        dur_sec = int(round(_parse_duration_or_watch_sec(row.get(col_map.get("duration", ""), 0))))
        pub_at = _parse_flexible_post_time(row.get(col_map.get("post_time", ""), ""))

        if not title and not url and views == 0:
            continue
        if not title:
            title = url or "Vídeo TikTok"

        tt_vid = _extract_tiktok_video_id(url, title, pub_at)
        matched_job = _match_local_job_for_video(title, pub_at, local_jobs)
        job_dir_str = str((matched_job or {}).get("job_dir") or "")
        if matched_job:
            matched_jobs_count += 1
            if not dur_sec and matched_job.get("duration_sec"):
                dur_sec = int(round(float(matched_job["duration_sec"])))
            # Atualiza tracking do job para 'publicado' caso ainda estivesse pendente/agendado
            if job_dir_str and Path(job_dir_str).exists():
                cur_st = str(matched_job.get("tiktok_status") or "pendente")
                cur_url = str(matched_job.get("tiktok_url") or "")
                if cur_st != "publicado" or (url and not cur_url):
                    try:
                        save_job_tiktok_tracking(
                            Path(job_dir_str),
                            tiktok_status="publicado",
                            tiktok_url=url or cur_url,
                            tiktok_scheduled_at=str(matched_job.get("tiktok_scheduled_at") or ""),
                            queue_store=queue_store,
                        )
                    except Exception:
                        pass

        parsed.append(
            {
                "tiktok_video_id": tt_vid,
                "title": title,
                "tiktok_url": url,
                "published_at": pub_at,
                "duration_sec": dur_sec,
                "views": views,
                "likes": likes,
                "comments": comments,
                "shares": shares,
                "avg_watch_time_sec": avg_watch,
                "local_qa_score": int((matched_job or {}).get("qa_score") or 0),
                "local_job_dir": job_dir_str,
                "local_slot_brt": str((matched_job or {}).get("slot_brt") or ""),
            }
        )

    if not parsed:
        raise ValueError("Nenhuma linha de vídeo válida encontrada no CSV do TikTok Studio.")

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.insert_tiktok_video_snapshots(channel_id, parsed, captured_at=now_iso)
    _log(
        log_cb,
        f"[TikTok CSV] ✔ {len(parsed)} vídeo(s) importado(s) ({matched_jobs_count} vinculado(s) a jobs locais) em {path.name}.",
    )
    return {
        "ok": True,
        "imported_count": len(parsed),
        "matched_jobs_count": matched_jobs_count,
        "detected_columns": col_map,
        "captured_at": now_iso,
    }


def _match_video_records(v1: dict[str, Any], v2: dict[str, Any]) -> bool:
    """Determina se um vídeo YouTube e um vídeo TikTok representam o mesmo conteúdo (por job local ou título+data)."""
    j1 = str(v1.get("local_job_dir") or "").strip()
    j2 = str(v2.get("local_job_dir") or "").strip()
    if j1 and j2 and j1 == j2:
        return True
    c1 = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(v1.get("title") or "")).strip()
    c2 = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", str(v2.get("title") or "")).strip()
    n1, n2 = normalize_text(c1), normalize_text(c2)
    if not n1 or not n2:
        return False
    if n1 == n2 or (len(n1) >= 24 and n1[:26] == n2[:26]):
        return True
    dt1 = _parse_iso_dt(str(v1.get("published_at") or ""))
    dt2 = _parse_iso_dt(str(v2.get("published_at") or ""))
    if dt1 and dt2 and abs((dt1 - dt2).total_seconds()) > 7 * 86400.0:
        return False
    t1 = {t for t in re.findall(r"[a-z0-9]+", n1) if len(t) >= 4}
    t2 = {t for t in re.findall(r"[a-z0-9]+", n2) if len(t) >= 4}
    if not t1 or not t2:
        return False
    inter = t1 & t2
    if len(inter) < 2:
        return False
    return (len(inter) / float(len(t1 | t2))) >= 0.45


def build_channel_dashboard_summary(
    store: AnalyticsMonitorStore,
    channel_id: str,
    source: str = "YouTube",
) -> dict[str, Any]:
    """
    Calcula KPIs de monetização AdSense Shorts (90d), métricas do TikTok importado e tabela de vídeos
    com indicador de espelhamento (`YT + TT`, `TT Agend.`, `Só YT`, `Só TT`) para `source` em
    `"YouTube"` | `"TikTok"` | `"Consolidado"`.
    """
    ch = store.get_channel(channel_id)
    if not ch:
        return {}

    src_clean = source if source in METRICS_SOURCES else "YouTube"
    snaps = store.get_channel_snapshots(channel_id, limit=60)
    latest_snap = snaps[0] if snaps else {"subscribers": 0, "total_views": 0, "video_count": 0, "oauth_revenue_90d_usd": None, "captured_at": ""}
    yt_videos = store.get_latest_videos_with_deltas(channel_id)
    tt_videos = store.get_latest_tiktok_videos_with_deltas(channel_id)
    local_jobs = _load_local_fabrica_jobs()

    # Anexa informações do job local (inclusive tiktok_status manual) aos vídeos YT
    for v in yt_videos:
        v["platform"] = "youtube"
        mj = _match_local_job_for_video(str(v.get("title") or ""), str(v.get("published_at") or ""), local_jobs)
        v["local_job_dir"] = str((mj or {}).get("job_dir") or "")
        v["job_tiktok_status"] = str((mj or {}).get("tiktok_status") or "pendente")
        v["job_tiktok_url"] = str((mj or {}).get("tiktok_url") or "")
        v["job_tiktok_scheduled_at"] = str((mj or {}).get("tiktok_scheduled_at") or "")
        if not v.get("local_qa_score") and (mj or {}).get("qa_score"):
            v["local_qa_score"] = int(mj["qa_score"])

    # Cruza YT x TikTok CSV para indicador de espelhamento e visão Consolidada
    matched_tt_ids: set[str] = set()
    yt_to_tt: dict[str, dict[str, Any]] = {}
    for yv in yt_videos:
        found_tt: dict[str, Any] | None = None
        for tv in tt_videos:
            tv_id = str(tv.get("tiktok_video_id") or "")
            if tv_id in matched_tt_ids:
                continue
            if _match_video_records(yv, tv):
                found_tt = tv
                matched_tt_ids.add(tv_id)
                break
        if found_tt is not None:
            yt_to_tt[str(yv["video_id"])] = found_tt
            yv["mirror_status"] = "mirrored"
            yv["mirror_badge"] = "YT + TT"
            yv["tiktok_views"] = int(found_tt.get("views") or 0)
            yv["tiktok_url"] = str(found_tt.get("tiktok_url") or yv.get("job_tiktok_url") or "")
            yv["avg_watch_time_sec"] = float(found_tt.get("avg_watch_time_sec") or 0.0)
        elif yv.get("job_tiktok_status") == "publicado":
            yv["mirror_status"] = "mirrored"
            yv["mirror_badge"] = "YT + TT"
            yv["tiktok_views"] = 0
            yv["tiktok_url"] = str(yv.get("job_tiktok_url") or "")
            yv["avg_watch_time_sec"] = 0.0
        elif yv.get("job_tiktok_status") == "agendado":
            yv["mirror_status"] = "scheduled"
            yv["mirror_badge"] = "TT Agend."
            yv["tiktok_views"] = 0
            yv["tiktok_url"] = str(yv.get("job_tiktok_url") or "")
            yv["avg_watch_time_sec"] = 0.0
        else:
            yv["mirror_status"] = "yt_only"
            yv["mirror_badge"] = "Só YT"
            yv["tiktok_views"] = 0
            yv["tiktok_url"] = ""
            yv["avg_watch_time_sec"] = 0.0

    for tv in tt_videos:
        tv_id = str(tv.get("tiktok_video_id") or "")
        if tv_id in matched_tt_ids:
            tv["mirror_status"] = "mirrored"
            tv["mirror_badge"] = "YT + TT"
        else:
            tv["mirror_status"] = "tt_only"
            tv["mirror_badge"] = "Só TT"

    # Monta lista consolidada (YouTube + match TikTok somado + TikTok exclusivos)
    consolidated_videos: list[dict[str, Any]] = []
    for yv in yt_videos:
        vid_id = str(yv["video_id"])
        tv = yt_to_tt.get(vid_id)
        if tv is not None:
            tot_v = int(yv.get("views") or 0) + int(tv.get("views") or 0)
            tot_l = int(yv.get("likes") or 0) + int(tv.get("likes") or 0)
            tot_c = int(yv.get("comments") or 0) + int(tv.get("comments") or 0)
            tot_sh = int(tv.get("shares") or 0)
            tot_24 = int(yv.get("views_24h") or 0) + int(tv.get("views_24h") or 0)
            eng_p = round(((tot_l + tot_c + tot_sh) / float(tot_v) * 100.0), 2) if tot_v > 0 else 0.0
            c1k = round((tot_c / (float(tot_v) / 1000.0)), 2) if tot_v > 0 else 0.0
            row_c = dict(yv)
            row_c.update(
                {
                    "platform": "consolidated",
                    "views": tot_v,
                    "yt_views": int(yv.get("views") or 0),
                    "tiktok_views": int(tv.get("views") or 0),
                    "views_24h": tot_24,
                    "likes": tot_l,
                    "comments": tot_c,
                    "shares": tot_sh,
                    "engagement_pct": eng_p,
                    "comments_per_1k": c1k,
                    "avg_watch_time_sec": float(tv.get("avg_watch_time_sec") or 0.0),
                    "mirror_status": "mirrored",
                    "mirror_badge": "YT + TT",
                }
            )
            consolidated_videos.append(row_c)
        else:
            row_c = dict(yv)
            row_c["platform"] = "consolidated"
            row_c["yt_views"] = int(yv.get("views") or 0)
            row_c["shares"] = 0
            consolidated_videos.append(row_c)

    for tv in tt_videos:
        if str(tv.get("tiktok_video_id") or "") not in matched_tt_ids:
            row_c = dict(tv)
            row_c["platform"] = "consolidated"
            row_c["yt_views"] = 0
            row_c["tiktok_views"] = int(tv.get("views") or 0)
            consolidated_videos.append(row_c)

    now_utc = datetime.now(timezone.utc)
    cutoff_90d = now_utc - timedelta(days=90)

    shorts_90d: list[dict[str, Any]] = []
    for v in yt_videos:
        pdt = _parse_iso_dt(str(v.get("published_at") or ""))
        if v.get("is_short") and (pdt is None or pdt >= cutoff_90d):
            shorts_90d.append(v)

    tt_90d: list[dict[str, Any]] = []
    for v in tt_videos:
        pdt = _parse_iso_dt(str(v.get("published_at") or ""))
        if pdt is None or pdt >= cutoff_90d:
            tt_90d.append(v)

    subs = int(latest_snap.get("subscribers") or 0)
    total_views = int(latest_snap.get("total_views") or 0)
    yt_views_90d = sum(int(v.get("views") or 0) for v in shorts_90d)
    tt_views_90d = sum(int(v.get("views") or 0) for v in tt_90d)
    tt_shares_total = sum(int(v.get("shares") or 0) for v in tt_videos)
    tt_watch_vals = [float(v.get("avg_watch_time_sec") or 0.0) for v in tt_videos if float(v.get("avg_watch_time_sec") or 0.0) > 0]
    tt_avg_watch_sec = round(sum(tt_watch_vals) / len(tt_watch_vals), 1) if tt_watch_vals else 0.0
    tt_last_cap = max((str(v.get("captured_at") or "") for v in tt_videos), default="")
    mirrored_count = sum(1 for v in yt_videos if v.get("mirror_status") == "mirrored")
    scheduled_tt_count = sum(1 for v in yt_videos if v.get("mirror_status") == "scheduled")

    if src_clean == "TikTok":
        active_videos = tt_videos
        views_90d = tt_views_90d
        last_captured_at = tt_last_cap or str(latest_snap.get("captured_at") or "")
    elif src_clean == "Consolidado":
        active_videos = consolidated_videos
        views_90d = yt_views_90d + tt_views_90d
        last_captured_at = max(str(latest_snap.get("captured_at") or ""), tt_last_cap)
    else:
        active_videos = yt_videos
        views_90d = yt_views_90d
        last_captured_at = str(latest_snap.get("captured_at") or "")

    active_days_90d = 1.0
    ref_list_90d = tt_90d if src_clean == "TikTok" else (shorts_90d + tt_90d if src_clean == "Consolidado" else shorts_90d)
    if ref_list_90d:
        dts = [_parse_iso_dt(str(v.get("published_at") or "")) for v in ref_list_90d]
        valid_dts = [d for d in dts if d is not None]
        if valid_dts:
            oldest = min(valid_dts)
            active_days_90d = max(1.0, min(90.0, (now_utc - oldest).total_seconds() / 86400.0))

    daily_views_avg = views_90d / active_days_90d if views_90d > 0 else 0.0

    daily_subs_avg = 0.0
    if len(snaps) >= 2:
        newest_dt = _parse_iso_dt(str(snaps[0].get("captured_at") or ""))
        oldest_dt = _parse_iso_dt(str(snaps[-1].get("captured_at") or ""))
        if newest_dt and oldest_dt and (newest_dt - oldest_dt).total_seconds() >= 12 * 3600:
            span_d = (newest_dt - oldest_dt).total_seconds() / 86400.0
            diff_s = max(0, int(snaps[0].get("subscribers") or 0) - int(snaps[-1].get("subscribers") or 0))
            daily_subs_avg = diff_s / span_d
    if daily_subs_avg <= 0 and subs > 0:
        daily_subs_avg = subs / active_days_90d

    subs_rem_full = max(0, GOAL_SUBS_FULL - subs)
    views_rem_full = max(0, GOAL_SHORTS_90D_FULL - yt_views_90d)
    subs_rem_mid = max(0, GOAL_SUBS_MID - subs)
    views_rem_mid = max(0, GOAL_SHORTS_90D_MID - yt_views_90d)

    est_days_subs = int(round(subs_rem_full / daily_subs_avg)) if (subs_rem_full > 0 and daily_subs_avg > 0.01) else (0 if subs_rem_full == 0 else None)
    yt_daily_avg = yt_views_90d / active_days_90d if yt_views_90d > 0 else 0.0
    est_days_views = int(round(views_rem_full / yt_daily_avg)) if (views_rem_full > 0 and yt_daily_avg >= 1.0) else (0 if views_rem_full == 0 else None)

    with_views = [v for v in active_videos if int(v.get("views") or 0) > 0]
    avg_eng_pct = round(sum(float(v["engagement_pct"]) for v in with_views) / len(with_views), 2) if with_views else 0.0
    avg_c_per_1k = round(sum(float(v["comments_per_1k"]) for v in with_views) / len(with_views), 2) if with_views else 0.0

    rpm_usd = float(ch.get("rpm_usd_estimado") or 0.05)
    brl_rate = float(ch.get("cotacao_brl") or DEFAULT_BRL_RATE)
    oauth_rev = latest_snap.get("oauth_revenue_90d_usd")
    is_real_revenue = oauth_rev is not None and has_yt_analytics_oauth_token(channel_id)

    if is_real_revenue:
        usd_90d = round(float(oauth_rev or 0.0), 2)
    else:
        usd_90d = round((yt_views_90d / 1000.0) * rpm_usd, 2)
    brl_90d = round(usd_90d * brl_rate, 2)
    avg_usd_per_video = round(usd_90d / max(1, len(shorts_90d)), 3) if shorts_90d else 0.0

    return {
        "source": src_clean,
        "channel": ch,
        "subscribers": subs,
        "total_views": total_views,
        "video_count": int(latest_snap.get("video_count") or len(yt_videos)),
        "last_captured_at": last_captured_at,
        "shorts_90d_count": len(shorts_90d),
        "views_90d": views_90d,
        "yt_views_90d": yt_views_90d,
        "tiktok_views_90d": tt_views_90d,
        "tiktok_videos_count": len(tt_videos),
        "tiktok_avg_watch_sec": tt_avg_watch_sec,
        "tiktok_shares_total": tt_shares_total,
        "mirrored_count": mirrored_count,
        "scheduled_tt_count": scheduled_tt_count,
        "subs_pct": min(1.0, subs / float(GOAL_SUBS_FULL)),
        "views_90d_pct": min(1.0, yt_views_90d / float(GOAL_SHORTS_90D_FULL)),
        "subs_rem_full": subs_rem_full,
        "views_rem_full": views_rem_full,
        "subs_rem_mid": subs_rem_mid,
        "views_rem_mid": views_rem_mid,
        "est_days_subs": est_days_subs,
        "est_days_views": est_days_views,
        "daily_views_avg": round(daily_views_avg, 1),
        "avg_engagement_pct": avg_eng_pct,
        "avg_comments_per_1k": avg_c_per_1k,
        "is_real_revenue": is_real_revenue,
        "usd_90d": usd_90d,
        "brl_90d": brl_90d,
        "avg_usd_per_video": avg_usd_per_video,
        "rpm_usd": rpm_usd,
        "brl_rate": brl_rate,
        "videos": active_videos,
    }


def format_published_brt_cdmx(published_at: str, local_slot_brt: str = "") -> str:
    """Converte `published_at` (UTC) ou `local_slot_brt` para o formato explícito `HH:MM BRT (HH:MM CDMX)`."""
    pub_dt = _parse_iso_dt(published_at)
    if pub_dt is not None:
        brt_dt = pub_dt.astimezone(_TZ_BRT)
        cdmx_dt = pub_dt.astimezone(_TZ_CDMX)
        return f"{brt_dt.strftime('%H:%M')} BRT ({cdmx_dt.strftime('%H:%M')} CDMX)"
    raw_slot = str(local_slot_brt or "").strip()
    m_hm = re.search(r"(\d{2}):(\d{2})", raw_slot)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        cdmx_hh = (hh - 3) % 24
        return f"{hh:02d}:{mm:02d} BRT ({cdmx_hh:02d}:{mm:02d} CDMX)"
    return "horário indefinido"


def analyze_channel_performance_ai(
    summary: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> str:
    """
    Envia resumo da tabela de vídeos (YouTube, TikTok ou Consolidado) ao Gemini Flash e retorna
    diagnóstico curto (4 bullets) em português:
    - Exclui vídeos com `Idade < 24h` das conclusões de fracasso/sucesso (listando-os apenas como em maturação);
    - Converte todos os horários de publicação de UTC para `HH:MM BRT (HH:MM CDMX)`.
    """
    videos = summary.get("videos") or []
    ch = summary.get("channel") or {}
    src_mode = str(summary.get("source") or "YouTube")
    if not videos:
        if src_mode == "TikTok":
            return "• Nenhum vídeo do TikTok importado ainda. Clique em 'Importar CSV TikTok' primeiro."
        return "• Ainda não há vídeos sincronizados neste canal. Clique em Atualizar Métricas primeiro."

    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        return "• Configure sua Chave Gemini API em Configurações para gerar o diagnóstico por IA."

    now_utc = datetime.now(timezone.utc)
    mature_lines: list[str] = []
    maturing_lines: list[str] = []

    for v in videos[:30]:
        age_h = v.get("age_hours")
        if age_h is None:
            pub_dt = _parse_iso_dt(str(v.get("published_at") or ""))
            age_h = max(0.0, (now_utc - pub_dt).total_seconds() / 3600.0) if pub_dt else 24.0
        age_h_f = float(age_h)

        qa_s = f"QA={v['local_qa_score']}" if v.get("local_qa_score") else "QA=-"
        time_s = format_published_brt_cdmx(
            str(v.get("published_at") or ""),
            str(v.get("local_slot_brt") or ""),
        )
        mirror_s = str(v.get("mirror_badge") or "").strip()
        extra_bits: list[str] = []
        if mirror_s:
            extra_bits.append(f"Espelho={mirror_s}")
        if float(v.get("avg_watch_time_sec") or 0.0) > 0:
            extra_bits.append(f"TempoMéd={float(v['avg_watch_time_sec']):.1f}s")
        if int(v.get("shares") or 0) > 0:
            extra_bits.append(f"Shares={int(v['shares'])}")
        if src_mode == "Consolidado" and (v.get("yt_views") or v.get("tiktok_views")):
            extra_bits.append(f"YT={int(v.get('yt_views') or 0)}/TT={int(v.get('tiktok_views') or 0)}")
        elif src_mode == "YouTube" and int(v.get("tiktok_views") or 0) > 0:
            extra_bits.append(f"TikTokViews={int(v['tiktok_views'])}")
        extra_str = (" | " + " | ".join(extra_bits)) if extra_bits else ""

        row_str = (
            f"- [{v.get('age_label', f'{int(age_h_f)}h')} | {v.get('duration_sec', 0)}s | {time_s} | {qa_s}] "
            f"Views={v.get('views', 0)} (24h={v.get('views_24h', 0)}) | Likes={v.get('likes', 0)} | "
            f"Coment={v.get('comments', 0)} | Eng={v.get('engagement_pct', 0)}% | "
            f"C/1k={v.get('comments_per_1k', 0)}{extra_str} | Título: {v.get('title', '')}"
        )
        if age_h_f < MATURATION_HOURS:
            maturing_lines.append(row_str)
        else:
            mature_lines.append(row_str)

    mature_block = (
        "\n".join(mature_lines)
        if mature_lines
        else "(Nenhum vídeo com >= 24h de maturação ainda — aguarde completar 24h antes de concluir sucesso ou fracasso.)"
    )
    maturing_block = (
        "\n".join(maturing_lines)
        if maturing_lines
        else "(Nenhum vídeo recém-publicado nas últimas 24h.)"
    )

    if src_mode == "TikTok":
        header_ctx = (
            f"Você é estrategista de crescimento de TikTok para o canal **{ch.get('title') or ch.get('handle')}**.\n"
            f"Métricas TikTok (90d): {summary.get('tiktok_videos_count', 0)} vídeos | {summary.get('tiktok_views_90d', 0)} views | "
            f"Tempo médio de exibição: {summary.get('tiktok_avg_watch_sec', 0)}s | Engajamento médio: {summary.get('avg_engagement_pct', 0)}%."
        )
    elif src_mode == "Consolidado":
        header_ctx = (
            f"Você é estrategista de crescimento multiplataforma (YouTube Shorts + TikTok) para **{ch.get('title') or ch.get('handle')}**.\n"
            f"Consolidado 90d: YT={summary.get('yt_views_90d', 0)} views + TikTok={summary.get('tiktok_views_90d', 0)} views "
            f"({summary.get('mirrored_count', 0)} vídeos espelhados) | Engajamento médio: {summary.get('avg_engagement_pct', 0)}%."
        )
    else:
        tt_extra_hdr = ""
        if int(summary.get("tiktok_videos_count") or 0) > 0:
            tt_extra_hdr = (
                f"\nMétricas TikTok importadas (90d): {summary.get('tiktok_videos_count', 0)} vídeos | "
                f"{summary.get('tiktok_views_90d', 0)} views | Tempo médio: {summary.get('tiktok_avg_watch_sec', 0)}s | "
                f"{summary.get('mirrored_count', 0)} espelhados."
            )
        header_ctx = (
            f"Você é estrategista de crescimento de YouTube Shorts para o canal **{ch.get('title') or ch.get('handle')}**.\n"
            f"Métricas 90d: {summary.get('subscribers', 0)} inscritos | {summary.get('views_90d', 0)} views em Shorts | "
            f"Engajamento médio: {summary.get('avg_engagement_pct', 0)}%.{tt_extra_hdr}"
        )

    prompt = (
        f"{header_ctx}\n\n"
        f"VÍDEOS MADUROS (>= 24h — BASE ÚNICA PARA CONCLUSÕES DE SUCESSO E FRACASSO):\n{mature_block}\n\n"
        f"VÍDEOS EM MATURAÇÃO / RECÉM-PUBLICADOS (< 24h — PROIBIDO USAR PARA CONCLUSÕES DE FRACASSO OU SUCESSO):\n{maturing_block}\n\n"
        f"REGRAS OBRIGATÓRIAS:\n"
        f"- NUNCA penalize nem tire conclusões de fracasso/sucesso a partir de vídeos com menos de 24h (ex.: vídeo recém-postado com 0 ou poucas views); se citá-los, mencione apenas como 'em maturação / recém-publicados'.\n"
        f"- SEMPRE que citar horários de publicação, use EXATAMENTE o formato `HH:MM BRT (HH:MM CDMX)` (NUNCA cite UTC!).\n\n"
        f"Entregue um diagnóstico ULTRA-OBJETIVO em português com EXATAMENTE 4 bullets curtos (começando com `• `):\n"
        f"1. Qual gancho/tema ou padrão de título (entre os vídeos maduros >= 24h) está trazendo mais views e comentários.\n"
        f"2. O que está travando alcance ou engajamento nos vídeos maduros mais fracos (duração, retenção/tempo médio, horário em BRT/CDMX, título).\n"
        f"3. Correlação visível entre comentários/1k views, espelhamento YT/TikTok, duração ou horário `HH:MM BRT (HH:MM CDMX)` (citando eventual vídeo em maturação apenas como recém-publicado).\n"
        f"4. Ação prática exata para replicar nos próximos 3 vídeos.\n"
        f"Sem introdução longa, sem markdown de título, apenas os 4 bullets diretos."
    )

    cfg = dict(config or {})
    cfg["provedor_ia"] = "gemini"
    cfg["gemini_api_key"] = api_key
    cfg.setdefault("gemini_modelo", "gemini-3-flash-preview")
    raw = generate_text_llm(
        prompt=prompt,
        config=cfg,
        expect_json=False,
        temperature=0.35,
        max_tokens=700,
        timeout=35,
    )
    return raw.strip()


class AnalyticsBackgroundService:
    """Atualiza métricas dos canais cadastrados em background a cada 2 horas enquanto o app estiver aberto."""

    def __init__(
        self,
        store: AnalyticsMonitorStore,
        log_cb: LogCallback | None = None,
        on_change_cb: DataChangeCallback | None = None,
        interval_sec: int = 7200,
    ) -> None:
        self.store = store
        self.log_cb = log_cb
        self.on_change_cb = on_change_cb
        self.interval_sec = max(300, int(interval_sec))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="FabricaTK-MetricsLoop")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _loop(self) -> None:
        # Espera 2h antes da primeira atualização automática em background (evita queimar cota no boot)
        while not self._stop_event.wait(self.interval_sec):
            if self._stop_event.is_set():
                break
            api_key = load_youtube_api_key()
            if not api_key:
                continue
            for ch in self.store.list_channels():
                if self._stop_event.is_set():
                    break
                try:
                    refresh_channel_metrics(self.store, ch["channel_id"], api_key=api_key, log_cb=self.log_cb)
                    if self.on_change_cb:
                        self.on_change_cb()
                except Exception as exc:
                    _log(self.log_cb, f"[Métricas Auto] Aviso em {ch.get('handle') or ch.get('channel_id')}: {exc}")
