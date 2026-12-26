"""Agenda de Geração + Fila Persistente SQLite + Notificações Nativas Windows (Fábrica TK).

- Banco SQLite em `assets/cache/schedule_queue.db` com:
  * `queue_items`: id, club_profile, status, scheduled_for_brt, scheduled_for_cdmx, video_path,
    srt_path, youtube_title, youtube_description, pinned_comment, editorial_reason, error_msg, created_at.
  * `club_schedule_settings`: horários editáveis por clube (padrão Cruz Azul: 12:00 e 19:00 BRT,
    equivalentes a 09:00 e 16:00 CDMX [-3h], + 3º slot opcional 21:30 BRT / 18:30 CDMX),
    toggle Auto-Gerar e modo de upload (Manual / Playwright Rascunho / Playwright Programar).
- Loop leve em background (enquanto o app está aberto) disparando geração automática ~45 min
  antes de cada slot com Buscas 2.0 + notificação toast discreta no Windows.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator

from src import BASE_DIR, slugify

LogCallback = Callable[[str], None]
QueueChangeCallback = Callable[[], None]

QUEUE_DB_PATH = BASE_DIR / "assets" / "cache" / "schedule_queue.db"

VALID_STATUSES = (
    "agendado_geracao",
    "gerando",
    "pronto",
    "gerado_manual",
    "enviando",
    "programado_yt",
    "publicado",
    "expirado",
    "erro_manual",
)

TIKTOK_STATUSES = (
    "pendente",
    "agendado",
    "publicado",
)

UPLOAD_MODES = (
    "Manual",
    "Playwright Rascunho",
    "Playwright Programar",
)

DEFAULT_SLOTS_BY_CLUB: dict[str, dict[str, Any]] = {
    "Cruz Azul": {
        "slot1_brt": "12:00",
        "slot2_brt": "19:00",
        "slot3_brt": "21:30",
        "slot3_enabled": False,
    },
    "Club América": {
        "slot1_brt": "12:30",
        "slot2_brt": "19:30",
        "slot3_brt": "21:30",
        "slot3_enabled": False,
    },
    "Chivas": {
        "slot1_brt": "13:00",
        "slot2_brt": "20:00",
        "slot3_brt": "22:00",
        "slot3_enabled": False,
    },
    "LA Lakers": {
        "slot1_brt": "14:00",
        "slot2_brt": "20:00",
        "slot3_brt": "22:30",
        "slot3_enabled": False,
    },
    "Dallas Cowboys": {
        "slot1_brt": "13:30",
        "slot2_brt": "19:30",
        "slot3_brt": "22:00",
        "slot3_enabled": False,
    },
}

DEFAULT_LEAD_MINUTES = 45
CDMX_OFFSET_HOURS = -3  # CDMX está 3h atrás do horário de Brasília (BRT)


def _xml_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def send_windows_toast(title: str, message: str) -> None:
    """Envia notificação nativa discreta/silenciosa do Windows 10/11 (não bloqueante)."""
    t_esc = _xml_escape(title[:80])
    m_esc = _xml_escape(message[:220])
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
        f"$xml = '<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{t_esc}</text><text id=\"2\">{m_esc}</text></binding></visual><audio silent=\"true\"/></toast>'; "
        "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        "$doc.LoadXml($xml); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $doc; "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('FabricaTK').Show($toast)"
    )
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def normalize_hhmm(raw: str, fallback: str = "12:00") -> str:
    """Valida e normaliza horário `HH:MM` (00:00–23:59)."""
    m = re.match(r"^\s*(\d{1,2})\s*[:hH]\s*(\d{2})\s*$", str(raw or ""))
    if not m:
        return fallback
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return fallback
    return f"{hh:02d}:{mm:02d}"


def hhmm_brt_to_cdmx(hhmm_brt: str) -> str:
    """Converte `HH:MM` (BRT) para equivalente na Cidade do México (-3h)."""
    clean = normalize_hhmm(hhmm_brt, "12:00")
    hh, mm = map(int, clean.split(":"))
    cdmx_h = (hh + CDMX_OFFSET_HOURS) % 24
    return f"{cdmx_h:02d}:{mm:02d}"


def brt_datetime_to_cdmx_str(dt_brt: datetime) -> str:
    dt_cdmx = dt_brt + timedelta(hours=CDMX_OFFSET_HOURS)
    return dt_cdmx.strftime("%Y-%m-%d %H:%M")


def parse_brt_str(raw: str) -> datetime:
    return datetime.strptime(str(raw).strip()[:16], "%Y-%m-%d %H:%M")


def club_preset_to_slug(club_profile: str) -> str:
    mapping = {
        "Club América": "club_america",
        "Chivas": "chivas",
        "Cruz Azul": "cruz_azul",
        "LA Lakers": "la_lakers",
        "Dallas Cowboys": "dallas_cowboys",
        "Custom": "custom",
    }
    return mapping.get(club_profile, slugify(club_profile or "club", 28) or "club")


class ScheduleQueueStore:
    """Camada de persistência SQLite thread-safe para fila e configurações de agenda por clube."""

    def __init__(self, db_path: Path = QUEUE_DB_PATH) -> None:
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
                CREATE TABLE IF NOT EXISTS queue_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    club_profile TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'agendado_geracao',
                    scheduled_for_brt TEXT NOT NULL,
                    scheduled_for_cdmx TEXT NOT NULL,
                    video_path TEXT NOT NULL DEFAULT '',
                    srt_path TEXT NOT NULL DEFAULT '',
                    youtube_title TEXT NOT NULL DEFAULT '',
                    youtube_description TEXT NOT NULL DEFAULT '',
                    pinned_comment TEXT NOT NULL DEFAULT '',
                    editorial_reason TEXT NOT NULL DEFAULT '',
                    qa_status TEXT NOT NULL DEFAULT '',
                    qa_score INTEGER NOT NULL DEFAULT 0,
                    qa_notes TEXT NOT NULL DEFAULT '',
                    tiktok_status TEXT NOT NULL DEFAULT 'pendente',
                    tiktok_url TEXT NOT NULL DEFAULT '',
                    tiktok_scheduled_at TEXT NOT NULL DEFAULT '',
                    error_msg TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            # Migração idempotente das colunas de QA e TikTok em bancos já existentes
            existing_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(queue_items)").fetchall()}
            if "qa_status" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN qa_status TEXT NOT NULL DEFAULT ''")
            if "qa_score" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN qa_score INTEGER NOT NULL DEFAULT 0")
            if "qa_notes" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN qa_notes TEXT NOT NULL DEFAULT ''")
            if "tiktok_status" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN tiktok_status TEXT NOT NULL DEFAULT 'pendente'")
            if "tiktok_url" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN tiktok_url TEXT NOT NULL DEFAULT ''")
            if "tiktok_scheduled_at" not in existing_cols:
                conn.execute("ALTER TABLE queue_items ADD COLUMN tiktok_scheduled_at TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS club_schedule_settings (
                    club_profile TEXT PRIMARY KEY,
                    slot1_brt TEXT NOT NULL DEFAULT '12:00',
                    slot2_brt TEXT NOT NULL DEFAULT '19:00',
                    slot3_brt TEXT NOT NULL DEFAULT '21:30',
                    slot3_enabled INTEGER NOT NULL DEFAULT 0,
                    auto_generate INTEGER NOT NULL DEFAULT 0,
                    upload_mode TEXT NOT NULL DEFAULT 'Manual',
                    lead_minutes INTEGER NOT NULL DEFAULT 45,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_club_sched ON queue_items (club_profile, scheduled_for_brt)"
            )
            # Recupera eventual item preso em 'gerando' ou 'enviando' caso o app tenha fechado no meio
            conn.execute(
                "UPDATE queue_items SET status='erro_manual', error_msg='Interrompido ao fechar o app.' "
                "WHERE status IN ('gerando', 'enviando')"
            )
            conn.commit()

    def get_club_settings(self, club_profile: str) -> dict[str, Any]:
        defaults = DEFAULT_SLOTS_BY_CLUB.get(
            club_profile,
            {"slot1_brt": "12:00", "slot2_brt": "19:00", "slot3_brt": "21:30", "slot3_enabled": False},
        )
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM club_schedule_settings WHERE club_profile = ?",
                (club_profile,),
            ).fetchone()
            if row is None:
                now_iso = datetime.now().isoformat(timespec="seconds")
                conn.execute(
                    """
                    INSERT INTO club_schedule_settings (
                        club_profile, slot1_brt, slot2_brt, slot3_brt, slot3_enabled,
                        auto_generate, upload_mode, lead_minutes, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0, 'Manual', ?, ?)
                    """,
                    (
                        club_profile,
                        defaults["slot1_brt"],
                        defaults["slot2_brt"],
                        defaults["slot3_brt"],
                        1 if defaults["slot3_enabled"] else 0,
                        DEFAULT_LEAD_MINUTES,
                        now_iso,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM club_schedule_settings WHERE club_profile = ?",
                    (club_profile,),
                ).fetchone()
            d = dict(row)
            d["slot3_enabled"] = bool(d.get("slot3_enabled"))
            d["auto_generate"] = bool(d.get("auto_generate"))
            return d

    def save_club_settings(
        self,
        club_profile: str,
        *,
        slot1_brt: str | None = None,
        slot2_brt: str | None = None,
        slot3_brt: str | None = None,
        slot3_enabled: bool | None = None,
        auto_generate: bool | None = None,
        upload_mode: str | None = None,
        lead_minutes: int | None = None,
    ) -> dict[str, Any]:
        cur = self.get_club_settings(club_profile)
        s1 = normalize_hhmm(slot1_brt if slot1_brt is not None else cur["slot1_brt"], cur["slot1_brt"])
        s2 = normalize_hhmm(slot2_brt if slot2_brt is not None else cur["slot2_brt"], cur["slot2_brt"])
        s3 = normalize_hhmm(slot3_brt if slot3_brt is not None else cur["slot3_brt"], cur["slot3_brt"])
        s3_en = cur["slot3_enabled"] if slot3_enabled is None else bool(slot3_enabled)
        auto_g = cur["auto_generate"] if auto_generate is None else bool(auto_generate)
        up_m = upload_mode if (upload_mode in UPLOAD_MODES) else cur["upload_mode"]
        lead_m = max(5, min(180, int(lead_minutes if lead_minutes is not None else cur["lead_minutes"])))
        now_iso = datetime.now().isoformat(timespec="seconds")

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE club_schedule_settings
                SET slot1_brt=?, slot2_brt=?, slot3_brt=?, slot3_enabled=?,
                    auto_generate=?, upload_mode=?, lead_minutes=?, updated_at=?
                WHERE club_profile=?
                """,
                (s1, s2, s3, 1 if s3_en else 0, 1 if auto_g else 0, up_m, lead_m, now_iso, club_profile),
            )
            conn.commit()
        return self.get_club_settings(club_profile)

    def list_enabled_auto_clubs(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM club_schedule_settings WHERE auto_generate = 1"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["slot3_enabled"] = bool(d.get("slot3_enabled"))
                d["auto_generate"] = bool(d.get("auto_generate"))
                out.append(d)
            return out

    def get_active_slots_hhmm(self, club_profile: str) -> list[str]:
        st = self.get_club_settings(club_profile)
        slots = [st["slot1_brt"], st["slot2_brt"]]
        if st["slot3_enabled"] and st["slot3_brt"]:
            slots.append(st["slot3_brt"])
        # Ordena e remove duplicados
        return sorted(set(slots))

    def ensure_upcoming_slots(self, club_profile: str, days_ahead: int = 2, now: datetime | None = None) -> list[dict[str, Any]]:
        """Garante que os próximos slots (hoje + amanhã) existam na fila SQLite sem duplicar."""
        ref = now or datetime.now()
        slots = self.get_active_slots_hhmm(club_profile)
        created: list[dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            for d_off in range(days_ahead):
                day = (ref + timedelta(days=d_off)).date()
                for hhmm in slots:
                    hh, mm = map(int, hhmm.split(":"))
                    slot_dt = datetime(day.year, day.month, day.day, hh, mm)
                    # Ignora slots que já ficaram mais de 30 minutos no passado
                    if slot_dt < ref - timedelta(minutes=30):
                        continue
                    brt_s = slot_dt.strftime("%Y-%m-%d %H:%M")
                    cdmx_s = brt_datetime_to_cdmx_str(slot_dt)
                    exists = conn.execute(
                        "SELECT id FROM queue_items WHERE club_profile=? AND scheduled_for_brt=?",
                        (club_profile, brt_s),
                    ).fetchone()
                    if exists:
                        continue
                    cur = conn.execute(
                        """
                        INSERT INTO queue_items (
                            club_profile, status, scheduled_for_brt, scheduled_for_cdmx, created_at
                        ) VALUES (?, 'agendado_geracao', ?, ?, ?)
                        """,
                        (club_profile, brt_s, cdmx_s, ref.isoformat(timespec="seconds")),
                    )
                    created.append(self.get_item(int(cur.lastrowid)) or {})
            conn.commit()
        return created

    def create_slot_item(
        self,
        club_profile: str,
        scheduled_for_brt: str,
        status: str = "agendado_geracao",
    ) -> dict[str, Any]:
        dt = parse_brt_str(scheduled_for_brt)
        brt_s = dt.strftime("%Y-%m-%d %H:%M")
        cdmx_s = brt_datetime_to_cdmx_str(dt)
        st = status if status in VALID_STATUSES else "agendado_geracao"
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO queue_items (
                    club_profile, status, scheduled_for_brt, scheduled_for_cdmx, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (club_profile, st, brt_s, cdmx_s, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
            return self.get_item(int(cur.lastrowid)) or {}

    def get_item(self, item_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM queue_items WHERE id = ?", (int(item_id),)).fetchone()
            return dict(row) if row else None

    def sync_metadata_by_video_path(
        self,
        video_path: str,
        *,
        youtube_title: str | None = None,
        youtube_description: str | None = None,
        pinned_comment: str | None = None,
    ) -> int:
        """Atualiza título/descrição/comentário de qualquer item da fila SQLite associado ao `video_path`."""
        vp = str(video_path or "").strip()
        if not vp:
            return 0
        sets: list[str] = []
        vals: list[Any] = []
        if youtube_title is not None:
            sets.append("youtube_title = ?")
            vals.append(str(youtube_title))
        if youtube_description is not None:
            sets.append("youtube_description = ?")
            vals.append(str(youtube_description))
        if pinned_comment is not None:
            sets.append("pinned_comment = ?")
            vals.append(str(pinned_comment))
        if not sets:
            return 0
        vals.append(vp)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"UPDATE queue_items SET {', '.join(sets)} WHERE video_path = ?",
                tuple(vals),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def sync_tiktok_tracking(
        self,
        *,
        video_path: str = "",
        youtube_title: str = "",
        tiktok_status: str = "pendente",
        tiktok_url: str = "",
        tiktok_scheduled_at: str = "",
    ) -> int:
        """Sincroniza `tiktok_status`, `tiktok_url` e `tiktok_scheduled_at` na fila SQLite pelo `video_path` ou `youtube_title`."""
        st = str(tiktok_status or "pendente").strip().lower()
        if st not in TIKTOK_STATUSES:
            st = "pendente"
        url_c = str(tiktok_url or "").strip()
        sched_c = str(tiktok_scheduled_at or "").strip()
        vp = str(video_path or "").strip()
        yt_t = str(youtube_title or "").strip()
        with self._lock, self._connect() as conn:
            updated = 0
            if vp:
                cur = conn.execute(
                    "UPDATE queue_items SET tiktok_status=?, tiktok_url=?, tiktok_scheduled_at=? WHERE video_path=?",
                    (st, url_c, sched_c, vp),
                )
                updated = int(cur.rowcount or 0)
            if updated == 0 and yt_t:
                cur = conn.execute(
                    "UPDATE queue_items SET tiktok_status=?, tiktok_url=?, tiktok_scheduled_at=? WHERE youtube_title=?",
                    (st, url_c, sched_c, yt_t),
                )
                updated = int(cur.rowcount or 0)
            conn.commit()
            return updated

    def sync_and_clean_past_slots(
        self,
        club_profile: str,
        *,
        sports_output_dir: Path | None = None,
        tolerance_minutes: int = 30,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """
        Sincroniza e limpa slots vencidos da Agenda para `club_profile`:
        1. Se houver vídeo concluído gerado manualmente no mesmo dia em `output/sports_viral/` para o clube
           (via aba Curtos), vincula-o ao slot aberto do dia e marca `status='gerado_manual'`.
        2. Slots vazios (`agendado_geracao`) cujo horário BRT já passou há mais de `tolerance_minutes`
           (padrão 30 min) são arquivados com `status='expirado'` para nunca ficarem presos no topo da fila.
        """
        ref = now or datetime.now()
        out_root = Path(sports_output_dir) if sports_output_dir is not None else (BASE_DIR / "output" / "sports_viral")
        target_slug = club_preset_to_slug(club_profile)

        # 1) Indexa vídeos concluídos gerados na aba Curtos para este clube agrupados por dia local (YYYY-MM-DD)
        manual_by_day: dict[str, list[dict[str, Any]]] = {}
        if out_root.exists():
            for jf in sorted(out_root.glob("*/sports_job_data.json")):
                try:
                    jdir = jf.parent
                    if (jdir / "_ABORTED").exists():
                        continue
                    mp4s = [p for p in jdir.glob("*.mp4") if p.is_file() and p.stat().st_size > 50_000]
                    if not mp4s:
                        continue
                    d = json.loads(jf.read_text(encoding="utf-8"))
                    job_slug = club_preset_to_slug(str(d.get("clubProfile") or d.get("preset") or ""))
                    if job_slug != target_slug:
                        # Também aceita match por nome do diretório (`_ligamx_cruzazul_`)
                        if target_slug.replace("_", "") not in jdir.name.lower().replace("_", ""):
                            continue
                    # Extrai data local da pasta (`YYYYMMDD_HHMMSS_...`) ou mtime do .mp4
                    m_dt = re.match(r"^(\d{4})(\d{2})(\d{2})_", jdir.name)
                    if m_dt:
                        day_key = f"{m_dt.group(1)}-{m_dt.group(2)}-{m_dt.group(3)}"
                    else:
                        day_key = datetime.fromtimestamp(mp4s[0].stat().st_mtime).strftime("%Y-%m-%d")
                    srts = sorted(jdir.glob("*.srt"))
                    qa = d.get("qa_report") if isinstance(d.get("qa_report"), dict) else {}
                    manual_by_day.setdefault(day_key, []).append(
                        {
                            "video_path": str(mp4s[0]),
                            "srt_path": str(srts[0]) if srts else "",
                            "youtube_title": str(d.get("youtube_title") or (d.get("script") or {}).get("youtube_title") or "").strip(),
                            "youtube_description": str(d.get("youtube_description") or (d.get("script") or {}).get("youtube_description") or "").strip(),
                            "pinned_comment": str(d.get("pinned_comment") or (d.get("script") or {}).get("pinned_comment") or "").strip(),
                            "editorial_reason": str(d.get("editorial_reason") or "").strip(),
                            "qa_status": str(qa.get("verdict") or "").strip().upper(),
                            "qa_score": int(qa.get("score") or 0),
                            "tiktok_status": str(d.get("tiktok_status") or "pendente").strip().lower(),
                            "tiktok_url": str(d.get("tiktok_url") or "").strip(),
                            "tiktok_scheduled_at": str(d.get("tiktok_scheduled_at") or "").strip(),
                        }
                    )
                except Exception:
                    continue

        linked_count = 0
        expired_count = 0
        cutoff_dt = ref - timedelta(minutes=max(0, int(tolerance_minutes)))

        with self._lock, self._connect() as conn:
            # Coleta video_paths já vinculados a qualquer linha da fila para não vincular o mesmo vídeo em 2 slots
            already_linked = {
                str(r["video_path"]).strip().lower()
                for r in conn.execute("SELECT video_path FROM queue_items WHERE video_path != ''").fetchall()
            }
            open_rows = conn.execute(
                """
                SELECT * FROM queue_items
                WHERE club_profile = ? AND status = 'agendado_geracao' AND video_path = ''
                ORDER BY scheduled_for_brt ASC
                """,
                (club_profile,),
            ).fetchall()

            for row in open_rows:
                item_id = int(row["id"])
                sched_s = str(row["scheduled_for_brt"] or "").strip()
                day_key = sched_s[:10]
                try:
                    slot_dt = parse_brt_str(sched_s)
                except Exception:
                    slot_dt = None

                # Tenta vincular a um vídeo manual concluído no mesmo dia
                matched_job: dict[str, Any] | None = None
                for cand in manual_by_day.get(day_key) or []:
                    vp_key = cand["video_path"].strip().lower()
                    if vp_key not in already_linked:
                        matched_job = cand
                        already_linked.add(vp_key)
                        break

                if matched_job is not None:
                    tt_st = matched_job["tiktok_status"] if matched_job["tiktok_status"] in TIKTOK_STATUSES else "pendente"
                    conn.execute(
                        """
                        UPDATE queue_items
                        SET status='gerado_manual',
                            video_path=?, srt_path=?, youtube_title=?, youtube_description=?,
                            pinned_comment=?, editorial_reason=?, qa_status=?, qa_score=?,
                            tiktok_status=?, tiktok_url=?, tiktok_scheduled_at=?
                        WHERE id=?
                        """,
                        (
                            matched_job["video_path"],
                            matched_job["srt_path"],
                            matched_job["youtube_title"],
                            matched_job["youtube_description"],
                            matched_job["pinned_comment"],
                            matched_job["editorial_reason"],
                            matched_job["qa_status"],
                            int(matched_job["qa_score"]),
                            tt_st,
                            matched_job["tiktok_url"],
                            matched_job["tiktok_scheduled_at"],
                            item_id,
                        ),
                    )
                    linked_count += 1
                    continue

                # Sem vídeo vinculado: se o slot vazio já venceu além da tolerância, arquiva como 'expirado'
                if slot_dt is not None and slot_dt < cutoff_dt:
                    conn.execute("UPDATE queue_items SET status='expirado' WHERE id=?", (item_id,))
                    expired_count += 1

            conn.commit()
        return {"linked": linked_count, "expired": expired_count}

    def list_items(
        self,
        club_profile: str | None = None,
        limit: int = 40,
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        exp_filter = "" if include_expired else " AND status != 'expirado'"
        with self._lock, self._connect() as conn:
            if club_profile:
                rows = conn.execute(
                    f"""
                    SELECT * FROM queue_items
                    WHERE club_profile = ?{exp_filter}
                    ORDER BY
                        CASE status
                            WHEN 'gerando' THEN 0
                            WHEN 'enviando' THEN 1
                            WHEN 'pronto' THEN 2
                            WHEN 'erro_manual' THEN 3
                            WHEN 'agendado_geracao' THEN 4
                            WHEN 'gerado_manual' THEN 5
                            WHEN 'programado_yt' THEN 6
                            WHEN 'publicado' THEN 7
                            ELSE 8
                        END,
                        scheduled_for_brt ASC
                    LIMIT ?
                    """,
                    (club_profile, int(limit)),
                ).fetchall()
            else:
                where_all = "" if include_expired else " WHERE status != 'expirado'"
                rows = conn.execute(
                    f"SELECT * FROM queue_items{where_all} ORDER BY scheduled_for_brt DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def update_item(self, item_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "status",
            "scheduled_for_brt",
            "scheduled_for_cdmx",
            "video_path",
            "srt_path",
            "youtube_title",
            "youtube_description",
            "pinned_comment",
            "editorial_reason",
            "qa_status",
            "qa_score",
            "qa_notes",
            "tiktok_status",
            "tiktok_url",
            "tiktok_scheduled_at",
            "error_msg",
        }
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "status" and v not in VALID_STATUSES:
                continue
            if k == "tiktok_status":
                st_tt = str(v or "pendente").strip().lower()
                updates[k] = st_tt if st_tt in TIKTOK_STATUSES else "pendente"
                continue
            if k == "qa_score":
                try:
                    updates[k] = int(v or 0)
                except Exception:
                    updates[k] = 0
            else:
                updates[k] = "" if v is None else str(v)
        if not updates:
            return self.get_item(item_id)
        cols = ", ".join(f"{k}=?" for k in updates.keys())
        vals = list(updates.values()) + [int(item_id)]
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE queue_items SET {cols} WHERE id=?", vals)
            conn.commit()
        return self.get_item(item_id)

    def delete_item(self, item_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM queue_items WHERE id=?", (int(item_id),))
            conn.commit()

    def pick_next_scheduled_slot(self, club_profile: str, now: datetime | None = None) -> dict[str, Any]:
        """Retorna o próximo item `agendado_geracao` do clube (criando os slots futuros se necessário)."""
        ref = now or datetime.now()
        self.ensure_upcoming_slots(club_profile, days_ahead=2, now=ref)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM queue_items
                WHERE club_profile=? AND status='agendado_geracao'
                ORDER BY scheduled_for_brt ASC
                LIMIT 1
                """,
                (club_profile,),
            ).fetchone()
            if row:
                return dict(row)
        # Fallback: cria slot para +1h
        nxt = (ref + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        return self.create_slot_item(club_profile, nxt.strftime("%Y-%m-%d %H:%M"))

    def find_due_auto_slots(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Retorna slots `agendado_geracao` dentro da janela de ~45 min antes do horário BRT."""
        ref = now or datetime.now()
        due: list[dict[str, Any]] = []
        for st in self.list_enabled_auto_clubs():
            club = st["club_profile"]
            lead = int(st.get("lead_minutes") or DEFAULT_LEAD_MINUTES)
            self.ensure_upcoming_slots(club, days_ahead=2, now=ref)
            with self._lock, self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM queue_items
                    WHERE club_profile=? AND status='agendado_geracao'
                    ORDER BY scheduled_for_brt ASC
                    """,
                    (club,),
                ).fetchall()
            for r in rows:
                item = dict(r)
                try:
                    slot_dt = parse_brt_str(item["scheduled_for_brt"])
                except Exception:
                    continue
                trigger_at = slot_dt - timedelta(minutes=lead)
                # Dispara quando chegou na janela de -45 min e o slot não venceu há mais de 90 min
                if trigger_at <= ref <= slot_dt + timedelta(minutes=90):
                    due.append(item)
        return due


class AgendaSchedulerService:
    """Loop leve em background para disparar geração (Buscas 2.0) e upload opcional via Playwright."""

    def __init__(
        self,
        store: ScheduleQueueStore,
        get_config_fn: Callable[[], dict[str, Any]],
        get_voice_fn: Callable[[], str],
        log_cb: LogCallback | None = None,
        on_change_cb: QueueChangeCallback | None = None,
        poll_interval_sec: int = 30,
    ) -> None:
        self.store = store
        self.get_config_fn = get_config_fn
        self.get_voice_fn = get_voice_fn
        self.log_cb = log_cb
        self.on_change_cb = on_change_cb
        self.poll_interval_sec = max(10, int(poll_interval_sec))

        self._stop_event = threading.Event()
        self._exec_lock = threading.Lock()
        self._cancel_lock = threading.Lock()
        self._active_cancel_token: Any = None
        self._thread: threading.Thread | None = None

    def _log(self, msg: str) -> None:
        if self.log_cb:
            self.log_cb(msg)

    def _notify_ui(self) -> None:
        if self.on_change_cb:
            try:
                self.on_change_cb()
            except Exception:
                pass

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="FabricaTK-AgendaLoop")
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self.cancel_active_generation()

    def is_generating(self) -> bool:
        with self._cancel_lock:
            return self._active_cancel_token is not None

    def cancel_active_generation(self) -> bool:
        with self._cancel_lock:
            tok = self._active_cancel_token
        if tok is not None:
            tok.cancel()
            return True
        return False

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                due_items = self.store.find_due_auto_slots()
                for item in due_items:
                    if self._stop_event.is_set():
                        break
                    self._execute_generate_item(int(item["id"]))
            except Exception as exc:
                self._log(f"[Agenda] Aviso no loop de agendamento: {exc}")
            self._stop_event.wait(self.poll_interval_sec)

    def trigger_generate_next_slot_async(self, club_profile: str) -> dict[str, Any]:
        """Dispara geração imediata do próximo slot do clube em thread separada."""
        item = self.store.pick_next_scheduled_slot(club_profile)
        item_id = int(item["id"])
        self._notify_ui()
        threading.Thread(
            target=self._execute_generate_item,
            args=(item_id,),
            daemon=True,
            name=f"FabricaTK-GenSlot-{item_id}",
        ).start()
        return item

    def trigger_upload_item_async(self, item_id: int, mode_override: str | None = None) -> None:
        """Dispara upload via Playwright em thread separada para um item pronto/erro_manual."""
        threading.Thread(
            target=self._execute_upload_item,
            args=(int(item_id), mode_override),
            daemon=True,
            name=f"FabricaTK-Upload-{item_id}",
        ).start()

    def _execute_generate_item(self, item_id: int) -> None:
        from src.cancel_control import CancellationToken, JobCancelledError
        from src.sports_viral_engine import generate_sports_viral_65s

        with self._exec_lock:
            item = self.store.get_item(item_id)
            if not item or item.get("status") not in ("agendado_geracao", "erro_manual"):
                return
            club = str(item["club_profile"])
            slot_brt = str(item["scheduled_for_brt"])
            cancel_token = CancellationToken()
            with self._cancel_lock:
                self._active_cancel_token = cancel_token
            self.store.update_item(item_id, status="gerando", error_msg="")
            self._notify_ui()
            self._log(f"[Agenda] Gerando slot #{item_id} ({club} · {slot_brt} BRT) com Buscas 2.0...")

            try:
                cfg = dict(self.get_config_fn() or {})
                voice_choice = self.get_voice_fn()
                res = generate_sports_viral_65s(
                    preset_name=club,
                    selected_article=None,  # Buscas 2.0 + Juiz Editorial LLM escolhe a pauta #1!
                    voice_choice=voice_choice,
                    config=cfg,
                    log_cb=self.log_cb,
                    cancel_token=cancel_token,
                )
                editorial_reason = ""
                try:
                    import json as _json

                    job_json = Path(res["work_dir"]) / "sports_job_data.json"
                    if job_json.exists():
                        jd = _json.loads(job_json.read_text(encoding="utf-8"))
                        editorial_reason = str(jd.get("editorial_reason") or "")
                except Exception:
                    pass

                qa_rep = res.get("qa_report") if isinstance(res.get("qa_report"), dict) else {}
                qa_verdict = str(qa_rep.get("verdict") or "").strip().upper()
                qa_score = int(qa_rep.get("score") or 0)
                qa_issues = [str(x) for x in (qa_rep.get("issues") or []) if str(x).strip()]
                qa_notes = " | ".join(qa_issues[:3])[:340]

                self.store.update_item(
                    item_id,
                    status="erro_manual" if qa_verdict == "REPROVADO" else "pronto",
                    video_path=str(res["mp4_path"]),
                    srt_path=str(res.get("srt_path") or ""),
                    youtube_title=str(res.get("youtube_title") or ""),
                    youtube_description=str(res.get("youtube_description") or ""),
                    pinned_comment=str(res.get("pinned_comment") or ""),
                    editorial_reason=editorial_reason,
                    qa_status=qa_verdict,
                    qa_score=qa_score,
                    qa_notes=qa_notes,
                    error_msg=(f"QA Reprovado ({qa_score}/100): {qa_notes}" if qa_verdict == "REPROVADO" else ""),
                )
                self._notify_ui()
                self._log(
                    f"[Agenda] ✔ Slot #{item_id} PRONTO: {res.get('youtube_title', '')}"
                    + (f" | QA: {qa_verdict} ({qa_score}/100)" if qa_verdict and qa_verdict != "PULADO" else "")
                )

                from src.video_qa_reviewer import is_qa_auto_upload_approved

                qa_allows_auto = is_qa_auto_upload_approved(qa_rep)
                settings = self.store.get_club_settings(club)
                up_mode = str(settings.get("upload_mode") or "Manual")
                if up_mode in ("Playwright Rascunho", "Playwright Programar"):
                    if not qa_allows_auto:
                        self._log(
                            f"[Agenda] Trava QA bloqueou auto-upload do slot #{item_id} (verdict={qa_verdict}, score={qa_score} < 85). Revise manualmente."
                        )
                        send_windows_toast(
                            f"Fábrica TK · Revisar QA ({club})",
                            f"Slot {slot_brt} BRT retido pelo QA ({qa_verdict} · {qa_score}/100).",
                        )
                    else:
                        send_windows_toast(
                            f"Fábrica TK · {club} pronto (QA {qa_score})",
                            f"Iniciando {up_mode} para o slot {slot_brt} BRT.",
                        )
                        self._upload_item_locked(item_id, mode_override=up_mode)
                else:
                    send_windows_toast(
                        f"Fábrica TK · Vídeo pronto ({club})",
                        f"Slot {slot_brt} BRT pronto"
                        + (f" (QA: {qa_verdict} · {qa_score})" if qa_verdict and qa_verdict != "PULADO" else "."),
                    )
            except JobCancelledError:
                self.store.update_item(item_id, status="agendado_geracao", error_msg="")
                self._notify_ui()
                self._log(f"[Agenda] Geração interrompida pelo usuário (slot #{item_id} voltou para fila).")
            except Exception as exc:
                err = re.sub(r"\s+", " ", str(exc)).strip()[:340]
                self.store.update_item(item_id, status="erro_manual", error_msg=err)
                self._notify_ui()
                self._log(f"[Agenda] ✖ Erro no slot #{item_id}: {err}")
                send_windows_toast(
                    f"Fábrica TK · Ação manual ({club})",
                    f"Slot {slot_brt} BRT falhou: {err[:120]}",
                )
            finally:
                with self._cancel_lock:
                    if self._active_cancel_token is cancel_token:
                        self._active_cancel_token = None

    def _execute_upload_item(self, item_id: int, mode_override: str | None = None) -> None:
        with self._exec_lock:
            self._upload_item_locked(item_id, mode_override=mode_override)

    def _upload_item_locked(self, item_id: int, mode_override: str | None = None) -> None:
        from src.youtube_uploader import upload_short_to_youtube_studio

        item = self.store.get_item(item_id)
        if not item:
            return
        vp = str(item.get("video_path") or "").strip()
        if not vp or not Path(vp).exists():
            self.store.update_item(item_id, status="erro_manual", error_msg="Vídeo .mp4 ainda não foi gerado.")
            self._notify_ui()
            return

        club = str(item["club_profile"])
        club_slug = club_preset_to_slug(club)
        settings = self.store.get_club_settings(club)
        chosen_mode = mode_override or str(settings.get("upload_mode") or "Playwright Programar")
        if chosen_mode == "Manual":
            chosen_mode = "Playwright Programar"

        uploader_mode = "draft" if "Rascunho" in chosen_mode else "schedule"
        self.store.update_item(item_id, status="enviando", error_msg="")
        self._notify_ui()

        res = upload_short_to_youtube_studio(
            club_slug=club_slug,
            video_path=Path(vp),
            youtube_title=str(item.get("youtube_title") or ""),
            youtube_description=str(item.get("youtube_description") or ""),
            scheduled_for_brt=str(item.get("scheduled_for_brt") or ""),
            srt_path=Path(item["srt_path"]) if str(item.get("srt_path") or "").strip() else None,
            mode=uploader_mode,
            headless=False,
            log_cb=self.log_cb,
        )

        if res.get("ok"):
            final_st = str(res.get("final_status") or ("pronto" if uploader_mode == "draft" else "programado_yt"))
            self.store.update_item(item_id, status=final_st, error_msg="")
            self._notify_ui()
            if final_st == "programado_yt":
                send_windows_toast(
                    f"Fábrica TK · Programado no YouTube ({club})",
                    f"Slot {item['scheduled_for_brt']} BRT agendado com sucesso.",
                )
            else:
                send_windows_toast(
                    f"Fábrica TK · Rascunho salvo ({club})",
                    f"Vídeo enviado como Privado no YouTube Studio para revisão.",
                )
        else:
            err = str(res.get("error") or "Erro no upload Playwright.")
            self.store.update_item(item_id, status="erro_manual", error_msg=err)
            self._notify_ui()
            send_windows_toast(
                f"Fábrica TK · Upload precisa de ação manual ({club})",
                f"Veja upload_error.png na pasta do vídeo. ({err[:100]})",
            )
