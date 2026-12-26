"""Fábrica TK — Estúdio Desktop Minimalista (Curtos 9:16 + YouTube 16:9).

Interface CustomTkinter escura, sóbria e direta em 2 visões:
1. Curtos (9:16) — SportsViral65s com fila (1–3 pautas), cache local de B-roll/personalidades e preview 5x4.
2. YouTube (16:9) — Vault Ledger Documentary (intocado) em 4 passos + Short 9:16 de chamada.
"""

from __future__ import annotations

import json
import os
import random
import threading
from tkinter import filedialog
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import customtkinter as ctk
from PIL import Image

from src import load_config, save_config
from src.cancel_control import CancellationToken, JobCancelledError
from src.club_profiles import open_club_youtube_studio, resolve_club_studio_config
from src.entity_photo_resolver import ENTITY_CACHE_ROOT
from src.phone_mirror import PhoneMirrorManager, push_video_to_phone
from src.llm_client import (
    GEMINI_MODELS,
    load_gemini_api_key,
    load_youtube_api_key,
    save_gemini_api_key,
    save_youtube_api_key,
)
from src.scheduler_queue import (
    UPLOAD_MODES,
    AgendaSchedulerService,
    ScheduleQueueStore,
    club_preset_to_slug,
    hhmm_brt_to_cdmx,
    normalize_hhmm,
)
from src.sports_viral_engine import (
    PRESET_NAMES,
    SPORTS_OUTPUT_ROOT,
    fetch_hot_sports_news,
    generate_sports_viral_65s,
)
from src.tcg_doc_engine import (
    SUGGESTED_TOPICS,
    inspect_flow_clips,
    list_projects,
    step1_generate_script,
    step2_fetch_assets,
    step3_generate_narration,
    step4_export_short_9x16,
    step4_render_documentary_16x9,
)
from src.video_broll_fetcher import BROLL_CACHE_ROOT
from src.video_qa_reviewer import (
    _repair_youtube_title_safely,
    apply_improved_title_to_job_folder,
    detect_title_truncation_defect,
    reaudit_saved_job_folder,
)
from src.youtube_analytics_monitor import (
    DEFAULT_BRL_RATE,
    DEFAULT_RPM_BY_LANG,
    METRICS_SOURCES,
    AnalyticsBackgroundService,
    AnalyticsMonitorStore,
    analyze_channel_performance_ai,
    build_channel_dashboard_summary,
    connect_yt_analytics_oauth,
    fetch_youtube_channel_by_handle_or_id,
    format_compact_int,
    has_yt_analytics_oauth_secret,
    import_tiktok_studio_csv,
    load_job_tiktok_tracking,
    refresh_channel_metrics,
    save_job_tiktok_tracking,
)
from src.youtube_uploader import check_playwright_ready, connect_youtube_account

# Paleta Dark Slate — Contraste nítido entre camadas sem aspecto "preto chapado"
BG_APP = "#131720"
BG_CARD = "#1A202C"
BG_INPUT = "#222A38"
BG_ROW = "#222A38"
BG_ROW_SELECTED = "#1E2C45"
BG_PREVIEW = "#161B24"
BORDER = "#2E3748"
BORDER_INPUT = "#364154"
BORDER_PREVIEW = "#323C4E"
TEXT_MAIN = "#F3F6FA"
TEXT_BODY = "#E8EDF5"
TEXT_MUTED = "#B8C2D4"
TEXT_SUB = "#A8B3C7"
TEXT_DIM = "#8D99AE"
ACCENT = "#3B82F6"
ACCENT_HOVER = "#2563EB"
ACCENT_SOFT = "#60A5FA"
BTN_NEUTRAL = "#283142"
BTN_NEUTRAL_HOVER = "#334056"
BTN_BORDER = "#3E4B63"
BTN_TEXT = "#EEF2F7"
BTN_DISABLED_BG = "#1D2330"
BTN_DISABLED_BORDER = "#2B3344"
BTN_DISABLED_TEXT = "#6B768A"
STATUS_OK = "#34D399"
STATUS_WARN = "#FBBF24"
STATUS_ERR = "#F87171"
BTN_STOP_BG = "#7F1D1D"
BTN_STOP_HOVER = "#991B1B"
BTN_STOP_BORDER = "#B91C1C"
BTN_STOP_TEXT = "#FEE2E2"
BTN_STOPPING_BG = "#4B1D1D"
BTN_STOPPING_BORDER = "#7F1D1D"
BTN_STOPPING_TEXT = "#FCA5A5"


def _apply_secondary_btn_state(btn: ctk.CTkButton, enabled: bool) -> None:
    """Diferencia visualmente botões secundários ativos vs desabilitados com clareza imediata."""
    if enabled:
        btn.configure(
            state="normal",
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
        )
    else:
        btn.configure(
            state="disabled",
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
        )


# ==================== SINCRONIA DO PASSO 2 (BARRA DE PROGRESSO × CHECKLIST 5 ETAPAS) ====================
# Faixas canônicas por etapa: Roteiro (~15%), B-Roll (~20–46%), Voz (~50–66%), Remotion (~70–91%), Auditoria (~95%), Finalizado (100%)
_PROD_STAGE_MIN_RATIO: dict[int, float] = {
    0: 0.05,
    1: 0.22,
    2: 0.50,
    3: 0.70,
    4: 0.94,
    5: 1.00,
}
_PROD_STAGE_MAX_RATIO: dict[int, float] = {
    0: 0.17,
    1: 0.47,
    2: 0.66,
    3: 0.91,
    4: 0.98,
    5: 1.00,
}


def resolve_production_stage_state(ratio: float, label: str = "") -> tuple[int, float]:
    """
    Sincroniza etapa ativa (`-1`..`5`) e percentual da barra de progresso no Passo 2 (`Produção`):
    - Evita falso positivo de `"auditoria Vision"` durante B-Roll (que marcava etapa 5 com barra em 14%!).
    - Garante que o percentual da barra avance sempre em sincronia com os 5 cards:
      `0: Roteiro (~5–17%)`, `1: B-Roll (~22–47%)`, `2: Voz (~50–66%)`, `3: Remotion (~70–91%)`,
      `4: Auditoria (~94–98%)`, `5: Concluído (100%)`.
    """
    clamped = max(0.0, min(1.0, float(ratio or 0.0)))
    lbl_l = (label or "").lower()

    if clamped <= 0.0 and (
        "interrompida" in lbl_l
        or "erro" in lbl_l
        or "aguardando" in lbl_l
        or "prontas" in lbl_l
        or "nenhuma pauta" in lbl_l
        or "cole um texto" in lbl_l
        or not lbl_l
    ):
        return -1, 0.0

    is_remotion_lbl = any(k in lbl_l for k in ("remotion", "renderizando", "renderização", "sfx", "trilha tensa", "preparando clipes"))
    is_broll_lbl = any(k in lbl_l for k in ("b-roll", "bastidores", "personalidade", "vision", "buscando fotos", "contact sheet"))
    is_voice_lbl = any(k in lbl_l for k in ("voz", "whisper", "narra", "tts", "sintetizando"))
    is_qa_lbl = (
        ("qa" in lbl_l or "olho" in lbl_l or "auditando vídeo" in lbl_l)
        or ("audit" in lbl_l and not is_broll_lbl and clamped >= 0.85)
    )
    is_done_lbl = (
        clamped >= 0.999
        or (("concluído" in lbl_l or "concluídos" in lbl_l or "finalizado" in lbl_l) and not is_remotion_lbl and not is_qa_lbl)
    )

    if is_done_lbl:
        return 5, 1.0
    if is_qa_lbl or clamped >= 0.92:
        active_idx = 4
    elif is_remotion_lbl or clamped >= 0.67:
        active_idx = 3
    elif is_voice_lbl or clamped >= 0.48:
        active_idx = 2
    elif is_broll_lbl or clamped >= 0.18:
        active_idx = 1
    else:
        active_idx = 0

    lo = _PROD_STAGE_MIN_RATIO[active_idx]
    hi = _PROD_STAGE_MAX_RATIO[active_idx]
    synced = max(lo, min(hi, clamped))
    return active_idx, synced


def resolve_qa_badge_display(qa_rep: dict[str, Any] | None) -> dict[str, Any]:
    """
    Resolve texto, cor e estado do badge QA (Passo 3 e QAAuditModal):
    - Quando houver erro de rede/API (`error` presente com `score == 0`, ou `verdict == 'ERRO'`),
      NUNCA exibe `AJUSTAR METADADOS`; exibe sempre `ERRO QA` (vermelho) com a mensagem limpa!
    """
    rep = qa_rep if isinstance(qa_rep, dict) else {}
    verdict = str(rep.get("verdict") or "").strip().upper()
    try:
        score = int(rep.get("score") or 0)
    except Exception:
        score = 0
    err_msg = str(rep.get("error") or "").strip()
    is_error = bool(
        verdict == "ERRO"
        or str(rep.get("verdict_action") or "").strip().upper() == "ERRO QA"
        or (err_msg and score <= 0)
    )
    if is_error:
        clean_err = " ".join(err_msg.split()).strip()
        if len(clean_err) > 160:
            clean_err = clean_err[:157].rstrip() + "..."
        return {
            "is_error": True,
            "action": "ERRO QA",
            "verdict": "ERRO",
            "score": 0,
            "score_text": "Erro na API QA",
            "bg_color": "#2F191C",
            "text_color": STATUS_ERR,
            "error_message": clean_err or "Falha de comunicação com a API Gemini QA.",
        }

    action = str(rep.get("verdict_action") or "").strip().upper()
    if not action and verdict in ("APROVADO", "REVISAR", "REPROVADO"):
        action = (
            "POSTAR DIRETO"
            if (verdict == "APROVADO" and score >= 85)
            else ("REGERAR VÍDEO" if (verdict == "REPROVADO" or score < 75) else "AJUSTAR METADADOS")
        )

    if action == "POSTAR DIRETO":
        bg_c, fg_c = "#122B24", STATUS_OK
    elif action == "AJUSTAR METADADOS":
        bg_c, fg_c = "#2E2514", STATUS_WARN
    elif action == "REGERAR VÍDEO":
        bg_c, fg_c = "#2F191C", STATUS_ERR
    else:
        bg_c, fg_c = BG_INPUT, TEXT_MUTED

    return {
        "is_error": False,
        "action": action,
        "verdict": verdict,
        "score": score,
        "score_text": f"{score}/100 · {verdict}" if (verdict and verdict != "PULADO") else "",
        "bg_color": bg_c,
        "text_color": fg_c,
        "error_message": "",
    }


def _apply_stop_btn_state(btn: ctk.CTkButton, enabled: bool, stopping: bool = False) -> None:
    """Controla o visual sóbrio Dark Slate do botão Parar (ocioso / ativo / parando)."""
    if stopping:
        btn.configure(
            text="Parando...",
            state="disabled",
            fg_color=BTN_STOPPING_BG,
            hover_color=BTN_STOPPING_BG,
            border_color=BTN_STOPPING_BORDER,
            text_color=BTN_STOPPING_TEXT,
        )
    elif enabled:
        btn.configure(
            text="Parar",
            state="normal",
            fg_color=BTN_STOP_BG,
            hover_color=BTN_STOP_HOVER,
            border_color=BTN_STOP_BORDER,
            text_color=BTN_STOP_TEXT,
        )
    else:
        btn.configure(
            text="Parar",
            state="disabled",
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
        )


class SettingsModal(ctk.CTkToplevel):
    """Modal limpo de Configurações: API, modelo, voz, ritmo e pastas de cache/saída."""

    def __init__(self, master: TcgStudioApp) -> None:
        super().__init__(master)
        self.app = master
        self.title("Configurações")
        self.geometry("540x740")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(master)
        self.grab_set()

        card = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.grid_columnconfigure(0, weight=1)

        # Chave Gemini API
        ctk.CTkLabel(
            card, text="Chave Gemini API", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN, anchor="w"
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 4))

        self.key_entry = ctk.CTkEntry(
            card,
            placeholder_text="AIza... ou AQ...",
            placeholder_text_color=TEXT_DIM,
            show="*",
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_MAIN,
            border_width=1,
            height=38,
            font=ctk.CTkFont(size=14),
        )
        cur_k = load_gemini_api_key()
        if cur_k:
            self.key_entry.insert(0, cur_k)
        self.key_entry.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))

        # YouTube Data API v3 Key (para aba Métricas)
        ctk.CTkLabel(
            card, text="YouTube Data API Key", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN, anchor="w"
        ).grid(row=2, column=0, sticky="w", padx=18, pady=(0, 4))

        self.yt_key_entry = ctk.CTkEntry(
            card,
            placeholder_text="AIza... (YouTube Data API v3 somente-leitura)",
            placeholder_text_color=TEXT_DIM,
            show="*",
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_MAIN,
            border_width=1,
            height=38,
            font=ctk.CTkFont(size=14),
        )
        cur_ytk = load_youtube_api_key()
        if cur_ytk:
            self.yt_key_entry.insert(0, cur_ytk)
        self.yt_key_entry.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 3))

        ctk.CTkLabel(
            card,
            text="Google Cloud Console → APIs e Serviços → Ativar YouTube Data API v3 → Credenciais",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SUB,
            anchor="w",
            wraplength=470,
            justify="left",
        ).grid(row=4, column=0, sticky="w", padx=18, pady=(0, 12))

        # Modelo
        ctk.CTkLabel(
            card, text="Modelo de Roteiro", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN, anchor="w"
        ).grid(row=5, column=0, sticky="w", padx=18, pady=(0, 4))

        cur_model = str(master.global_cfg.get("gemini_modelo") or GEMINI_MODELS[0])
        if cur_model not in GEMINI_MODELS:
            cur_model = GEMINI_MODELS[0]
        self.model_var = ctk.StringVar(value=cur_model)
        ctk.CTkOptionMenu(
            card,
            values=GEMINI_MODELS,
            variable=self.model_var,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            height=36,
            font=ctk.CTkFont(size=13),
        ).grid(row=6, column=0, sticky="ew", padx=18, pady=(0, 12))

        # Voz e Velocidade em 2 colunas
        vr = ctk.CTkFrame(card, fg_color="transparent")
        vr.grid(row=7, column=0, sticky="ew", padx=18, pady=(0, 14))
        vr.grid_columnconfigure(0, weight=1)
        vr.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(vr, text="Voz (Curtos)", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN, anchor="w").grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(vr, text="Ritmo TTS", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN, anchor="w").grid(
            row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 4)
        )

        self.voice_var = ctk.StringVar(value=master.sports_voice_choice)
        ctk.CTkOptionMenu(
            vr,
            values=["Puck (Dinâmico)", "Charon (Grave)"],
            variable=self.voice_var,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            height=36,
            font=ctk.CTkFont(size=13),
        ).grid(row=1, column=0, sticky="ew")

        cur_spd = str(master.global_cfg.get("tts_velocidade") or "+10%")
        speeds = ["+6%", "+8%", "+10%", "+12%", "+14%"]
        if cur_spd not in speeds:
            cur_spd = "+10%"
        self.speed_var = ctk.StringVar(value=cur_spd)
        ctk.CTkOptionMenu(
            vr,
            values=speeds,
            variable=self.speed_var,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            height=36,
            font=ctk.CTkFont(size=13),
        ).grid(row=1, column=1, sticky="ew", padx=(10, 0))

        # QA Multimodal Automático Pós-Render (ativado por padrão) + Seletor Flash / Pro
        qa_row = ctk.CTkFrame(card, fg_color="transparent")
        qa_row.grid(row=8, column=0, sticky="ew", padx=18, pady=(0, 8))
        self.qa_auto_var = ctk.BooleanVar(value=bool(self.app.global_cfg.get("qa_auto_review_enabled", True)))
        ctk.CTkSwitch(
            qa_row,
            text="QA Automático Pós-Render (Olho Clínico)",
            variable=self.qa_auto_var,
            progress_color=ACCENT,
            button_color=TEXT_MAIN,
            fg_color=BG_INPUT,
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MAIN,
        ).pack(side="left")

        qa_mode_row = ctk.CTkFrame(card, fg_color="transparent")
        qa_mode_row.grid(row=9, column=0, sticky="ew", padx=18, pady=(0, 12))
        qa_mode_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            qa_mode_row, text="Auditor QA:", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))
        cur_qa_m = str(self.app.global_cfg.get("qa_auditor_mode") or "flash").strip().lower()
        self.qa_mode_var = ctk.StringVar(value="Rigoroso: Pro" if "pro" in cur_qa_m else "Padrão: Flash")
        ctk.CTkSegmentedButton(
            qa_mode_row,
            values=["Padrão: Flash", "Rigoroso: Pro"],
            variable=self.qa_mode_var,
            height=36,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            unselected_hover_color=BTN_NEUTRAL,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=1, sticky="ew")

        # Pastas & Atalhos
        ctk.CTkLabel(
            card, text="Pastas & Cache", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MUTED, anchor="w"
        ).grid(row=10, column=0, sticky="w", padx=18, pady=(2, 6))

        folders = ctk.CTkFrame(card, fg_color="transparent")
        folders.grid(row=11, column=0, sticky="ew", padx=18, pady=(0, 14))
        folders.grid_columnconfigure(0, weight=1)
        folders.grid_columnconfigure(1, weight=1)

        ctk.CTkButton(
            folders,
            text="Cache B-Roll",
            height=36,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self.app._open_folder(BROLL_CACHE_ROOT),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 8))

        ctk.CTkButton(
            folders,
            text="Cache Personalidades",
            height=36,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self.app._open_folder(ENTITY_CACHE_ROOT),
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=(0, 8))

        ctk.CTkButton(
            folders,
            text="Pasta de Saída",
            height=36,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self.app._open_folder(SPORTS_OUTPUT_ROOT),
        ).grid(row=1, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            folders,
            text="Google Flow",
            height=36,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self.app._open_url("https://labs.google/fx/tools/flow"),
        ).grid(row=1, column=1, sticky="ew", padx=(6, 0))

        # Salvar
        ctk.CTkButton(
            card,
            text="Salvar",
            height=40,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._save,
        ).grid(row=12, column=0, sticky="ew", padx=18, pady=(4, 16))

    def _save(self) -> None:
        key = self.key_entry.get().strip()
        if key:
            save_gemini_api_key(key)
        yt_key = self.yt_key_entry.get().strip()
        if yt_key:
            save_youtube_api_key(yt_key)
        self.app.global_cfg["provedor_ia"] = "gemini"
        self.app.global_cfg["gemini_modelo"] = self.model_var.get().strip() or GEMINI_MODELS[0]
        self.app.global_cfg["tts_velocidade"] = self.speed_var.get().strip() or "+10%"
        self.app.sports_voice_choice = self.voice_var.get().strip() or "Puck (Dinâmico)"
        self.app.global_cfg["sports_voice_choice"] = self.app.sports_voice_choice
        self.app.global_cfg["qa_auto_review_enabled"] = bool(self.qa_auto_var.get())
        self.app.global_cfg["qa_auditor_mode"] = "pro" if "Pro" in self.qa_mode_var.get() else "flash"
        try:
            save_config(self.app.global_cfg)
        except Exception:
            pass
        self.app._log_sports("Configurações salvas.")
        self.app._log_doc("Configurações salvas.")
        self.destroy()


class ChannelConfigModal(ctk.CTkToplevel):
    """Modal compacto para cadastrar canal por @handle/ID ou editar RPM (USD) e cotação BRL."""

    def __init__(self, master: TcgStudioApp, edit_channel: dict[str, Any] | None = None) -> None:
        super().__init__(master)
        self.app = master
        self.edit_channel = edit_channel
        self.title("Editar RPM / Cotação" if edit_channel else "Adicionar Canal YouTube")
        self.geometry("480x385")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(master)
        self.grab_set()

        card = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card, text="@handle ou Channel ID (UC...)", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 4))

        self.handle_entry = ctk.CTkEntry(
            card,
            placeholder_text="@lanoriaencorto",
            placeholder_text_color=TEXT_DIM,
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_MAIN,
            border_width=1,
            height=38,
            font=ctk.CTkFont(size=14),
        )
        if edit_channel:
            self.handle_entry.insert(0, str(edit_channel.get("handle") or edit_channel.get("channel_id") or ""))
            self.handle_entry.configure(state="disabled")
        self.handle_entry.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))

        ctk.CTkLabel(
            card, text="Idioma / Mercado do Canal", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=2, column=0, sticky="w", padx=18, pady=(0, 4))

        init_lang = "EN (US · $0.18)" if str((edit_channel or {}).get("niche_lang") or "ES").upper() == "EN" else "ES (LATAM · $0.05)"
        self.lang_var = ctk.StringVar(value=init_lang)
        ctk.CTkSegmentedButton(
            card,
            values=["ES (LATAM · $0.05)", "EN (US · $0.18)"],
            variable=self.lang_var,
            command=self._on_lang_changed,
            height=36,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 12))

        fin = ctk.CTkFrame(card, fg_color="transparent")
        fin.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 12))
        fin.grid_columnconfigure(0, weight=1)
        fin.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(fin, text="RPM Estimado (USD)", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED).grid(
            row=0, column=0, sticky="w", pady=(0, 4)
        )
        ctk.CTkLabel(fin, text="Cotação Dólar (R$)", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED).grid(
            row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 4)
        )

        self.rpm_entry = ctk.CTkEntry(
            fin, fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_MAIN, border_width=1, height=38, font=ctk.CTkFont(size=14)
        )
        init_rpm = float((edit_channel or {}).get("rpm_usd_estimado") or DEFAULT_RPM_BY_LANG["ES"])
        self.rpm_entry.insert(0, f"{init_rpm:.2f}")
        self.rpm_entry.grid(row=1, column=0, sticky="ew")

        self.brl_entry = ctk.CTkEntry(
            fin, fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_MAIN, border_width=1, height=38, font=ctk.CTkFont(size=14)
        )
        init_brl = float((edit_channel or {}).get("cotacao_brl") or DEFAULT_BRL_RATE)
        self.brl_entry.insert(0, f"{init_brl:.2f}")
        self.brl_entry.grid(row=1, column=1, sticky="ew", padx=(10, 0))

        self.err_lbl = ctk.CTkLabel(card, text="", font=ctk.CTkFont(size=12), text_color="#F87171", anchor="w")
        self.err_lbl.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 4))

        self.btn_ok = ctk.CTkButton(
            card,
            text="Salvar" if edit_channel else "Cadastrar e Sincronizar",
            height=40,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._submit,
        )
        self.btn_ok.grid(row=6, column=0, sticky="ew", padx=18, pady=(4, 16))

    def _on_lang_changed(self, val: str) -> None:
        if self.edit_channel is None:
            rpm = DEFAULT_RPM_BY_LANG["EN"] if val.startswith("EN") else DEFAULT_RPM_BY_LANG["ES"]
            self.rpm_entry.delete(0, "end")
            self.rpm_entry.insert(0, f"{rpm:.2f}")

    def _submit(self) -> None:
        try:
            rpm = float(self.rpm_entry.get().strip().replace(",", "."))
            brl = float(self.brl_entry.get().strip().replace(",", "."))
        except Exception:
            self.err_lbl.configure(text="Informe valores numéricos válidos para RPM e Cotação.")
            return
        niche_lang = "EN" if self.lang_var.get().startswith("EN") else "ES"

        if self.edit_channel is not None:
            cid = str(self.edit_channel["channel_id"])
            self.app.analytics_store.update_channel_financials(cid, rpm_usd_estimado=rpm, cotacao_brl=brl)
            self.app._render_metrics_dashboard()
            self.destroy()
            return

        raw_handle = self.handle_entry.get().strip()
        if not raw_handle:
            self.err_lbl.configure(text="Digite um @handle (ex.: @lanoriaencorto) ou Channel ID.")
            return
        api_key = load_youtube_api_key()
        if not api_key:
            self.err_lbl.configure(text="Configure a YouTube Data API Key em Configurações primeiro.")
            return

        self.btn_ok.configure(state="disabled", text="Buscando canal...")
        self.err_lbl.configure(text="")

        def _worker() -> None:
            try:
                info = fetch_youtube_channel_by_handle_or_id(raw_handle, api_key=api_key)
                self.app.analytics_store.upsert_channel(
                    channel_id=info["channel_id"],
                    handle=info["handle"] or raw_handle,
                    title=info["title"],
                    uploads_playlist_id=info["uploads_playlist_id"],
                    niche_lang=niche_lang,
                    rpm_usd_estimado=rpm,
                    cotacao_brl=brl,
                )
                refresh_channel_metrics(
                    self.app.analytics_store,
                    info["channel_id"],
                    api_key=api_key,
                    log_cb=lambda m: self.app.after(0, lambda msg=m: self.app._log_metrics(msg)),
                )
                self.app.after(0, lambda cid=info["channel_id"]: self._done_ok(cid))
            except Exception as exc:
                self.app.after(0, lambda e=str(exc): self._done_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-AddChannel").start()

    def _done_ok(self, channel_id: str) -> None:
        self.app._reload_metrics_channel_dropdown(select_channel_id=channel_id)
        self.destroy()

    def _done_err(self, err: str) -> None:
        self.btn_ok.configure(state="normal", text="Cadastrar e Sincronizar")
        self.err_lbl.configure(text=err[:90])


class QAAuditModal(ctk.CTkToplevel):
    """Janela Dark Slate do Auditor 'Olho Clínico': veredito, pontos fortes, problemas com timestamp, critérios e Reauditar."""

    CHECK_LABELS: dict[str, str] = {
        "factual_fidelity": "Fidelidade Factual",
        "language_and_pronunciation": "Espanhol & Pronúncia",
        "pro_club_tone": "Tom Pró-Clube",
        "hashtags_relevance": "Hashtags",
        "audio_sync_subtitles": "Sincronia Áudio/Legenda",
        "visual_faces_and_crops": "Rostos & Cortes",
        "versus_accuracy": "Versus Card",
        "title_punch_and_variety": "Título & Gancho",
        "editorial_coherence": "Coerência Editorial",
    }

    def __init__(
        self,
        master: TcgStudioApp,
        job_dir: Path | None,
        qa_report: dict[str, Any] | None,
        youtube_title: str = "",
    ) -> None:
        super().__init__(master)
        self.app = master
        self.job_dir = Path(job_dir) if job_dir else None
        self.qa_report: dict[str, Any] = dict(qa_report or {})
        self.youtube_title = youtube_title or ""
        self._auditing = False

        self.title("Auditoria de Vídeo — Olho Clínico")
        self.geometry("820x660")
        self.minsize(700, 520)
        self.configure(fg_color=BG_APP)
        self.transient(master)
        self.grab_set()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Header do relatório
        self.hdr_card = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        self.hdr_card.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 10))
        self.hdr_card.grid_columnconfigure(0, weight=1)

        top_line = ctk.CTkFrame(self.hdr_card, fg_color="transparent")
        top_line.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        top_line.grid_columnconfigure(1, weight=1)

        self.action_pill = ctk.CTkFrame(top_line, fg_color=BG_INPUT, corner_radius=7, border_width=1, border_color=BORDER_INPUT)
        self.action_pill.grid(row=0, column=0, sticky="w")
        self.action_lbl = ctk.CTkLabel(
            self.action_pill, text="SEM AUDITORIA", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED
        )
        self.action_lbl.pack(padx=12, pady=4)

        self.score_lbl = ctk.CTkLabel(
            top_line, text="—", font=ctk.CTkFont(size=17, weight="bold"), text_color=TEXT_MAIN, anchor="w"
        )
        self.score_lbl.grid(row=0, column=1, sticky="w", padx=(14, 8))

        self.model_lbl = ctk.CTkLabel(
            top_line, text="", font=ctk.CTkFont(size=12), text_color=TEXT_SUB, anchor="e"
        )
        self.model_lbl.grid(row=0, column=2, sticky="e")

        self.title_lbl = ctk.CTkLabel(
            self.hdr_card,
            text=self.youtube_title or "(Vídeo sem título carregado)",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_MUTED,
            anchor="w",
            justify="left",
            wraplength=750,
        )
        self.title_lbl.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))

        # Corpo rolável com Pontos Fortes, Problemas com Timestamp e Notas por Critério
        self.body_scroll = ctk.CTkScrollableFrame(
            self, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER
        )
        self.body_scroll.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 10))
        self.body_scroll.grid_columnconfigure(0, weight=1)

        # Rodapé fixo do modal
        foot = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER, height=62)
        foot.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 14))
        foot.grid_propagate(False)
        foot.grid_columnconfigure(0, weight=1)

        self.foot_status = ctk.CTkLabel(
            foot, text="", font=ctk.CTkFont(size=13), text_color=TEXT_MUTED, anchor="w"
        )
        self.foot_status.grid(row=0, column=0, sticky="w", padx=16, pady=16)

        btns = ctk.CTkFrame(foot, fg_color="transparent")
        btns.grid(row=0, column=1, sticky="e", padx=14, pady=12)

        self.btn_reaudit = ctk.CTkButton(
            btns,
            text="Reauditar Vídeo",
            width=162,
            height=38,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._start_reaudit,
        )
        if not (self.job_dir and self.job_dir.exists()):
            self.btn_reaudit.configure(state="disabled", fg_color=BTN_DISABLED_BG, text_color=BTN_DISABLED_TEXT)
        self.btn_reaudit.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            btns,
            text="Fechar",
            width=96,
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self.destroy,
        ).pack(side="left")

        self._render_report()

    def _render_report(self) -> None:
        for ch in self.body_scroll.winfo_children():
            ch.destroy()

        rep = self.qa_report or {}
        disp = resolve_qa_badge_display(rep)
        verdict = disp["verdict"]
        score = disp["score"]
        action = disp["action"]
        bg_p, col_p = disp["bg_color"], disp["text_color"]

        self.action_pill.configure(fg_color=bg_p, border_color=col_p if action else BORDER_INPUT)
        self.action_lbl.configure(text=action or "AGUARDANDO AUDITORIA", text_color=col_p)
        self.score_lbl.configure(
            text=disp["score_text"] if (disp["is_error"] or (verdict and verdict != "PULADO")) else "Ainda não auditado",
            text_color=col_p if (disp["is_error"] or (verdict and verdict != "PULADO")) else TEXT_MUTED,
        )
        mode_tag = "Pro" if "pro" in str(self.app.global_cfg.get("qa_auditor_mode") or "flash").lower() else "Flash"
        model_used = str(rep.get("model") or "")
        rev_at = str(rep.get("reviewed_at") or "")[:16].replace("T", " ")
        self.model_lbl.configure(
            text=f"{model_used} · {rev_at}" if model_used else f"Modo configurado: {mode_tag}"
        )

        if disp["is_error"]:
            err_card = ctk.CTkFrame(self.body_scroll, fg_color="#2F191C", corner_radius=8, border_width=1, border_color=STATUS_ERR)
            err_card.grid(row=0, column=0, sticky="ew", padx=6, pady=14)
            err_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                err_card, text="Erro na Auditoria QA", font=ctk.CTkFont(size=14, weight="bold"), text_color=STATUS_ERR, anchor="w"
            ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 4))
            ctk.CTkLabel(
                err_card,
                text=f"{disp['error_message']}\n\nClique em 'Reauditar Vídeo' para tentar novamente.",
                font=ctk.CTkFont(size=13),
                text_color="#FECACA",
                anchor="w",
                justify="left",
                wraplength=680,
            ).grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))
            return

        if not verdict or verdict == "PULADO":
            ctk.CTkLabel(
                self.body_scroll,
                text="Este vídeo ainda não possui auditoria detalhada.\nClique em 'Reauditar Vídeo' para rodar o auditor Olho Clínico agora.",
                font=ctk.CTkFont(size=13),
                text_color=TEXT_MUTED,
                justify="center",
            ).grid(row=0, column=0, padx=20, pady=48)
            return

        row_idx = 0

        # 1) Pontos Fortes
        highlights = [str(h).strip() for h in (rep.get("highlights") or []) if str(h).strip()]
        hl_card = ctk.CTkFrame(self.body_scroll, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
        hl_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(6, 8))
        hl_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            hl_card, text="Pontos Fortes", font=ctk.CTkFont(size=14, weight="bold"), text_color=STATUS_OK, anchor="w"
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 5))
        if highlights:
            for hi, htxt in enumerate(highlights, 1):
                ctk.CTkLabel(
                    hl_card,
                    text=f"•  {htxt}",
                    font=ctk.CTkFont(size=13),
                    text_color=TEXT_BODY,
                    anchor="w",
                    justify="left",
                    wraplength=710,
                ).grid(row=hi, column=0, sticky="w", padx=14, pady=(0, 6 if hi < len(highlights) else 10))
        else:
            ctk.CTkLabel(
                hl_card,
                text="•  Clique em 'Reauditar Vídeo' para gerar pontos fortes detalhados com o novo Olho Clínico.",
                font=ctk.CTkFont(size=13),
                text_color=TEXT_DIM,
                anchor="w",
            ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))
        row_idx += 1

        # 2) Problemas com Timestamp
        ts_issues = [str(x).strip() for x in (rep.get("timestamped_issues") or rep.get("issues") or []) if str(x).strip()]
        iss_card = ctk.CTkFrame(self.body_scroll, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
        iss_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(0, 8))
        iss_card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            iss_card,
            text=f"Problemas Apontados ({len(ts_issues)})",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=STATUS_WARN if ts_issues else STATUS_OK,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(10, 5))
        if ts_issues:
            for ii, itxt in enumerate(ts_issues, 1):
                ctk.CTkLabel(
                    iss_card,
                    text=f"▸  {itxt}",
                    font=ctk.CTkFont(size=13),
                    text_color="#FDE68A" if verdict != "REPROVADO" else "#FCA5A5",
                    anchor="w",
                    justify="left",
                    wraplength=710,
                ).grid(row=ii, column=0, sticky="w", padx=14, pady=(0, 6 if ii < len(ts_issues) else 10))
        else:
            ctk.CTkLabel(
                iss_card,
                text="✔  Nenhum problema relevante detectado no vídeo, áudio ou metadados.",
                font=ctk.CTkFont(size=13),
                text_color=STATUS_OK,
                anchor="w",
            ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))
        row_idx += 1

        # 2.5) Sugestão de Título Corrigido (quando houver `improved_title` diferente do atual OU título atual truncado)
        imp_title = str(rep.get("improved_title") or "").strip()
        if (
            (not imp_title or imp_title.lower() == (self.youtube_title or "").strip().lower())
            and self.youtube_title
            and detect_title_truncation_defect(self.youtube_title)
        ):
            imp_title = _repair_youtube_title_safely(self.youtube_title, current_title=self.youtube_title, max_total_len=85)
        if imp_title and imp_title.lower() != (self.youtube_title or "").strip().lower() and self.job_dir and self.job_dir.exists():
            imp_card = ctk.CTkFrame(
                self.body_scroll, fg_color="#252014", corner_radius=8, border_width=1, border_color=STATUS_WARN
            )
            imp_card.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(0, 8))
            imp_card.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                imp_card,
                text="Título Corrigido Sugerido",
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=STATUS_WARN,
                anchor="w",
            ).grid(row=0, column=0, sticky="w", padx=14, pady=(9, 3))
            ctk.CTkLabel(
                imp_card,
                text=imp_title,
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=TEXT_MAIN,
                anchor="w",
                justify="left",
                wraplength=520,
            ).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))
            ctk.CTkButton(
                imp_card,
                text="Aplicar Título Corrigido",
                width=192,
                height=36,
                corner_radius=8,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                text_color="#FFFFFF",
                font=ctk.CTkFont(size=13, weight="bold"),
                command=lambda t=imp_title: self._apply_suggested_title(t),
            ).grid(row=0, column=1, rowspan=2, sticky="e", padx=14, pady=10)
            row_idx += 1

        # 3) Notas por Critério (grade 2 colunas limpa: verde >=80, âmbar 70-79, vermelho <70 ou ok=False)
        checks = rep.get("checks") if isinstance(rep.get("checks"), dict) else {}
        if checks:
            ctk.CTkLabel(
                self.body_scroll,
                text="Notas por Critério",
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=TEXT_MUTED,
                anchor="w",
            ).grid(row=row_idx, column=0, sticky="w", padx=8, pady=(4, 6))
            row_idx += 1

            grid_f = ctk.CTkFrame(self.body_scroll, fg_color="transparent")
            grid_f.grid(row=row_idx, column=0, sticky="ew", padx=6, pady=(0, 8))
            grid_f.grid_columnconfigure(0, weight=1, uniform="qa_chk")
            grid_f.grid_columnconfigure(1, weight=1, uniform="qa_chk")

            ordered_keys = [k for k in self.CHECK_LABELS if k in checks] + [k for k in checks if k not in self.CHECK_LABELS]
            for idx_c, ck in enumerate(ordered_keys):
                cv = checks.get(ck) if isinstance(checks.get(ck), dict) else {}
                c_ok = bool(cv.get("ok", True))
                c_sc = int(cv.get("score") or 0)
                c_note = str(cv.get("note") or "").strip()
                c_col = STATUS_OK if (c_ok and c_sc >= 80) else (STATUS_WARN if (c_ok and c_sc >= 70) else STATUS_ERR)

                cc = ctk.CTkFrame(grid_f, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
                cc.grid(row=idx_c // 2, column=idx_c % 2, sticky="nsew", padx=4, pady=4)
                cc.grid_columnconfigure(0, weight=1)

                chdr = ctk.CTkFrame(cc, fg_color="transparent")
                chdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 3))
                chdr.grid_columnconfigure(0, weight=1)
                ctk.CTkLabel(
                    chdr,
                    text=self.CHECK_LABELS.get(ck, ck),
                    font=ctk.CTkFont(size=13, weight="bold"),
                    text_color=TEXT_MAIN,
                    anchor="w",
                ).grid(row=0, column=0, sticky="w")
                ctk.CTkLabel(
                    chdr,
                    text=f"{'✔' if c_ok else '✖'} {c_sc}",
                    font=ctk.CTkFont(size=13, weight="bold"),
                    text_color=c_col,
                    anchor="e",
                ).grid(row=0, column=1, sticky="e")

                if c_note:
                    ctk.CTkLabel(
                        cc,
                        text=c_note,
                        font=ctk.CTkFont(size=12),
                        text_color=TEXT_SUB,
                        anchor="w",
                        justify="left",
                        wraplength=330,
                    ).grid(row=1, column=0, sticky="w", padx=12, pady=(0, 8))

    def _apply_suggested_title(self, new_title: str) -> None:
        if not (self.job_dir and self.job_dir.exists()):
            return
        try:
            updated_jd = apply_improved_title_to_job_folder(
                self.job_dir,
                new_title,
                log_cb=lambda m: self.app._log_sports(m),
            )
            self.youtube_title = str(updated_jd.get("youtube_title") or new_title)
            self.title_lbl.configure(text=self.youtube_title)
            self.qa_report = dict(updated_jd.get("qa_report") or self.qa_report)
            self.foot_status.configure(text="✔ Título corrigido aplicado ao vídeo e aos metadados.", text_color=STATUS_OK)
            self._render_report()
            self.app._on_external_qa_updated(self.job_dir, self.qa_report)
        except Exception as exc:
            self.foot_status.configure(text=f"Erro ao aplicar título: {str(exc)[:90]}", text_color=STATUS_ERR)

    def _start_reaudit(self) -> None:
        if self._auditing or not (self.job_dir and self.job_dir.exists()):
            return
        self._auditing = True
        self.btn_reaudit.configure(state="disabled", text="Auditando...")
        mode_lbl = "Pro" if "pro" in str(self.app.global_cfg.get("qa_auditor_mode") or "flash").lower() else "Flash"
        self.foot_status.configure(text=f"Executando Olho Clínico ({mode_lbl})... aguarde ~20–35s.", text_color=ACCENT_SOFT)
        jdir = self.job_dir

        def _worker() -> None:
            try:
                new_rep, new_jd = reaudit_saved_job_folder(
                    jdir,
                    config=self.app.global_cfg,
                    log_cb=lambda m: self.app.after(0, lambda msg=m: self.app._log_sports(msg)),
                )
                self.after(0, lambda r=new_rep, jd=new_jd: self._finish_reaudit_ok(r, jd))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_reaudit_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-ReauditQA").start()

    def _finish_reaudit_ok(self, new_rep: dict[str, Any], new_jd: dict[str, Any]) -> None:
        self._auditing = False
        self.qa_report = new_rep
        if new_jd.get("youtube_title"):
            self.youtube_title = str(new_jd["youtube_title"])
            self.title_lbl.configure(text=self.youtube_title)
        self.btn_reaudit.configure(state="normal", text="Reauditar Vídeo")
        extra_fix = " · Título corrigido automaticamente!" if new_rep.get("applied_improved_title") else ""
        self.foot_status.configure(
            text=f"✔ Reauditoria concluída ({new_rep.get('model', '')}): {new_rep.get('verdict_action', '')} · {new_rep.get('score', 0)}/100{extra_fix}",
            text_color=STATUS_OK,
        )
        self._render_report()
        # Atualiza a UI principal (card QA, lote, metadados e dropdown Recentes)
        if self.job_dir:
            self.app._on_external_qa_updated(self.job_dir, new_rep)

    def _finish_reaudit_err(self, err: str) -> None:
        self._auditing = False
        self.btn_reaudit.configure(state="normal", text="Reauditar Vídeo")
        self.foot_status.configure(text=f"Erro na auditoria: {err[:100]}", text_color=STATUS_ERR)


class TcgStudioApp(ctk.CTk):
    """Interface Desktop Sóbria: Curtos (9:16) + YouTube (16:9)."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Fábrica TK")
        self.minsize(1040, 640)
        self.configure(fg_color=BG_APP)

        self.global_cfg: dict[str, Any] = load_config()
        saved_geom = str(self.global_cfg.get("window_geometry") or "").strip()
        if saved_geom and "x" in saved_geom:
            try:
                self.geometry(saved_geom)
            except Exception:
                self.geometry("1340x760")
        else:
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            w_init = min(1400, max(1240, sw - 80))
            h_init = min(840, max(700, sh - 90))
            self.geometry(f"{w_init}x{h_init}")
        if bool(self.global_cfg.get("window_maximized", False)):
            try:
                self.after(60, lambda: self.state("zoomed"))
            except Exception:
                pass

        self.is_busy = False
        self._sports_cancel_token: CancellationToken | None = None
        self._doc_cancel_token: CancellationToken | None = None
        self._shorts_layout_after_id: str | None = None
        self._doc_layout_after_id: str | None = None
        self._metrics_table_after_id: str | None = None
        self._shorts_left_width: int = 448
        self._doc_left_width: int = 490

        self._shorts_step: int = 1
        self._doc_step: int = 1
        self._inline_reauditing: bool = False
        self.shorts_step_buttons: dict[int, ctk.CTkButton] = {}
        self.shorts_step_frames: dict[int, ctk.CTkFrame] = {}
        self.prod_stage_cards: list[tuple[ctk.CTkFrame, ctk.CTkLabel, ctk.CTkLabel]] = []
        self.doc_step_buttons: dict[int, ctk.CTkButton] = {}
        self.doc_step_frames: dict[int, ctk.CTkFrame] = {}

        # Estado Aba 1 — Curtos (9:16)
        self.sports_voice_choice: str = str(self.global_cfg.get("sports_voice_choice") or "Puck (Dinâmico)")
        self.sports_news_items: list[dict[str, Any]] = []
        self.news_check_vars: list[ctk.BooleanVar] = []
        self.news_row_cards: list[ctk.CTkFrame] = []
        self.news_title_labels: list[ctk.CTkLabel] = []
        self.last_sports_mp4: Path | None = None
        self.last_sports_meta: Path | None = None
        self.last_sports_dir: Path | None = None
        self.last_preview_grid: Path | None = None
        self.last_youtube_title: str = ""
        self.last_youtube_description: str = ""
        self.last_pinned_comment: str = ""
        self.last_qa_report: dict[str, Any] = {}
        self.batch_results: list[dict[str, Any]] = []
        self.active_batch_idx: int = -1
        self._recent_jobs_map: dict[str, Path] = {}
        self._copy_feedback_after_ids: dict[int, str] = {}
        self._preview_pil_rgb: Image.Image | None = None
        self._preview_resize_after_id: str | None = None
        self._preview_ctk_img: ctk.CTkImage | None = None
        self._sports_log_visible = False

        # Estado Aba 2 — Agenda & Fila Persistente SQLite
        self.scheduler_store = ScheduleQueueStore()
        self.scheduler_service = AgendaSchedulerService(
            store=self.scheduler_store,
            get_config_fn=lambda: self.global_cfg,
            get_voice_fn=lambda: "sports_puck" if "Puck" in self.sports_voice_choice else "sports_charon",
            log_cb=lambda m: self.after(0, lambda msg=m: self._log_agenda(msg)),
            on_change_cb=lambda: self.after(0, self._refresh_agenda_queue),
            poll_interval_sec=30,
        )

        # Estado Aba 3 — Métricas & Monetização (YouTube Data API v3)
        self.analytics_store = AnalyticsMonitorStore()
        self.analytics_bg_service = AnalyticsBackgroundService(
            store=self.analytics_store,
            log_cb=lambda m: self.after(0, lambda msg=m: self._log_metrics(msg)),
            on_change_cb=lambda: self.after(0, self._render_metrics_dashboard),
            interval_sec=7200,
        )
        self._metrics_channel_map: dict[str, str] = {}
        self._metrics_last_summary: dict[str, Any] = {}
        self.phone_mirror = PhoneMirrorManager()
        self._phone_busy = False

        # Estado Aba 4 — YouTube (16:9) (Vault Ledger intocado)
        self.current_project_dir: Path | None = None
        self.current_script: dict[str, Any] | None = None
        self.last_doc_mp4: Path | None = None
        self.last_short_mp4: Path | None = None

        self._build_ui()
        self._refresh_recent_sports_dropdown(auto_load_first=True)
        self._load_existing_projects()
        self._load_agenda_club_controls()
        self._reload_metrics_channel_dropdown()
        self.scheduler_service.start()
        self.analytics_bg_service.start()
        self.protocol("WM_DELETE_WINDOW", self._on_app_close)
        self.after(140, self._render_preview_image_to_fit)
        self._log_sports("Pronto.")
        self._log_doc("Vault Ledger 16:9 pronto.")

    # ==================== HEADER COMPACTO (1 LINHA) + CONTAINER ====================
    def _build_ui(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=0, height=60, border_width=0)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(0, weight=1)
        header.grid_columnconfigure(1, weight=0)
        header.grid_columnconfigure(2, weight=1)

        ctk.CTkLabel(
            header,
            text="Fábrica TK",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color=TEXT_MAIN,
        ).grid(row=0, column=0, sticky="w", padx=20, pady=14)

        self.mode_var = ctk.StringVar(value="Curtos (9:16)")
        self.mode_switcher = ctk.CTkSegmentedButton(
            header,
            values=["Curtos (9:16)", "Agenda", "Métricas", "YouTube (16:9)"],
            variable=self.mode_var,
            command=self._on_mode_switch,
            height=36,
            width=504,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            unselected_hover_color=BTN_NEUTRAL,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.mode_switcher.grid(row=0, column=1, pady=12)

        ctk.CTkButton(
            header,
            text="Configurações",
            width=142,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: SettingsModal(self),
        ).grid(row=0, column=2, sticky="e", padx=20, pady=12)

        # Linha divisória 1px sob o header
        sep = ctk.CTkFrame(self, fg_color=BORDER, height=1, corner_radius=0)
        sep.grid(row=0, column=0, sticky="sew")

        # Área principal de conteúdo
        self.content_area = ctk.CTkFrame(self, fg_color=BG_APP, corner_radius=0)
        self.content_area.grid(row=1, column=0, sticky="nsew")
        self.content_area.grid_rowconfigure(0, weight=1)
        self.content_area.grid_columnconfigure(0, weight=1)

        self.view_shorts = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.view_agenda = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.view_metrics = ctk.CTkFrame(self.content_area, fg_color="transparent")
        self.view_youtube = ctk.CTkFrame(self.content_area, fg_color="transparent")

        self._build_shorts_view(self.view_shorts)
        self._build_agenda_view(self.view_agenda)
        self._build_metrics_view(self.view_metrics)
        self._build_doc_view(self.view_youtube)

        self.view_shorts.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)

    def _on_mode_switch(self, mode: str) -> None:
        self.view_shorts.grid_forget()
        self.view_agenda.grid_forget()
        self.view_metrics.grid_forget()
        self.view_youtube.grid_forget()
        if mode == "Curtos (9:16)":
            self.view_shorts.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
        elif mode == "Agenda":
            self.view_agenda.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
            self._refresh_agenda_queue()
        elif mode == "Métricas":
            self.view_metrics.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)
            self._render_metrics_dashboard()
        else:
            self.view_youtube.grid(row=0, column=0, sticky="nsew", padx=16, pady=14)

    # ==================== ABA 1: CURTOS (9:16) — STEPPER 3 PASSOS (100% LARGURA) ====================
    def _build_shorts_view(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=1)

        # Barra Stepper clicável no topo (permite navegar livremente entre os 3 passos)
        stepper_bar = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER, height=54)
        stepper_bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        stepper_bar.grid_propagate(False)
        for ci in range(3):
            stepper_bar.grid_columnconfigure(ci, weight=1, uniform="shorts_step")
        stepper_bar.grid_rowconfigure(0, weight=1)

        step_defs = [
            (1, "1. Escolher Pauta"),
            (2, "2. Produção"),
            (3, "3. Revisar & Publicar"),
        ]
        self.shorts_step_buttons = {}
        for idx_col, (s_num, s_lbl) in enumerate(step_defs):
            padx = (10, 5) if idx_col == 0 else ((5, 10) if idx_col == 2 else (5, 5))
            btn = ctk.CTkButton(
                stepper_bar,
                text=s_lbl,
                height=38,
                corner_radius=8,
                border_width=1,
                font=ctk.CTkFont(size=14, weight="bold"),
                command=lambda n=s_num: self._set_shorts_step(n),
            )
            btn.grid(row=0, column=idx_col, sticky="ew", padx=padx, pady=8)
            self.shorts_step_buttons[s_num] = btn

        # Container dos 3 passos (ocupa 100% do restante da aba)
        self.shorts_steps_host = ctk.CTkFrame(parent, fg_color="transparent")
        self.shorts_steps_host.grid(row=1, column=0, sticky="nsew")
        self.shorts_steps_host.grid_columnconfigure(0, weight=1)
        self.shorts_steps_host.grid_rowconfigure(0, weight=1)
        self.shorts_steps_host.bind("<Configure>", self._on_shorts_layout_resize)

        step1 = ctk.CTkFrame(self.shorts_steps_host, fg_color="transparent")
        step2 = ctk.CTkFrame(self.shorts_steps_host, fg_color="transparent")
        step3 = ctk.CTkFrame(self.shorts_steps_host, fg_color="transparent")
        self.shorts_step_frames = {1: step1, 2: step2, 3: step3}

        self._build_shorts_step1(step1)
        self._build_shorts_step2(step2)
        self._build_shorts_step3(step3)
        self._set_shorts_step(1)

    def _build_shorts_step1(self, step1: ctk.CTkFrame) -> None:
        """Passo 1 — Escolher Pauta (100% da largura, grade 2 colunas de cards espaçosos + rodapé)."""
        step1.grid_columnconfigure(0, weight=1)
        step1.grid_rowconfigure(0, weight=0)
        step1.grid_rowconfigure(1, weight=1)
        step1.grid_rowconfigure(2, weight=0)

        # Barra superior: Clube + Atualizar + Status rápido | Pautas / Texto Manual
        top_card = ctk.CTkFrame(step1, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        top_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top_card.grid_columnconfigure(0, weight=1)

        bar = ctk.CTkFrame(top_card, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=16, pady=10)
        bar.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(
            bar, text="Canal / Clube", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))

        saved_preset = str(self.global_cfg.get("sports_last_preset") or "").strip()
        init_preset = saved_preset if saved_preset in PRESET_NAMES else PRESET_NAMES[0]
        self.sports_preset_var = ctk.StringVar(value=init_preset)
        self.sports_preset_menu = ctk.CTkOptionMenu(
            bar,
            values=PRESET_NAMES,
            variable=self.sports_preset_var,
            command=self._on_sports_preset_changed,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=240,
            height=38,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.sports_preset_menu.grid(row=0, column=1, sticky="w", padx=(0, 10))

        self.btn_fetch_rss = ctk.CTkButton(
            bar,
            text="Atualizar",
            width=116,
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._run_fetch_rss,
        )
        self.btn_fetch_rss.grid(row=0, column=2, sticky="w", padx=(0, 14))

        self.step1_status_label = ctk.CTkLabel(
            bar,
            text="Clique em Atualizar para buscar pautas confiáveis.",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_SUB,
            anchor="w",
        )
        self.step1_status_label.grid(row=0, column=3, sticky="ew", padx=(0, 12))

        self.input_mode_var = ctk.StringVar(value="Pautas")
        ctk.CTkSegmentedButton(
            bar,
            values=["Pautas", "Texto Manual"],
            variable=self.input_mode_var,
            command=self._on_input_mode_changed,
            height=38,
            fg_color=BG_INPUT,
            selected_color=BTN_NEUTRAL_HOVER,
            selected_hover_color=BTN_NEUTRAL_HOVER,
            unselected_color=BG_INPUT,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=4, sticky="e")

        # Linha Custom (visível apenas quando Custom estiver selecionado)
        self.custom_row = ctk.CTkFrame(top_card, fg_color="transparent")
        self.custom_row.grid_columnconfigure(0, weight=1)
        self.custom_topic_entry = ctk.CTkEntry(
            self.custom_row,
            placeholder_text="Clube ou tema (ex: Real Madrid, Warriors...)",
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_MAIN,
            border_width=1,
            height=36,
            font=ctk.CTkFont(size=14),
        )
        self.custom_topic_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.custom_lang_var = ctk.StringVar(value="ES-MX")
        ctk.CTkSegmentedButton(
            self.custom_row,
            values=["ES-MX", "EN-US"],
            variable=self.custom_lang_var,
            height=36,
            width=136,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=1)
        if init_preset == "Custom":
            self.custom_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))

        # Área central 100% largura: Grade 2 colunas de pautas OU Texto Manual
        self.input_stack = ctk.CTkFrame(step1, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        self.input_stack.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        self.input_stack.grid_rowconfigure(0, weight=1)
        self.input_stack.grid_columnconfigure(0, weight=1)

        self.news_list_frame = ctk.CTkScrollableFrame(
            self.input_stack,
            fg_color=BG_PREVIEW,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_INPUT,
        )
        self.news_list_frame.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        self.news_list_frame.grid_columnconfigure(0, weight=1, uniform="news_col2")
        self.news_list_frame.grid_columnconfigure(1, weight=1, uniform="news_col2")

        self.news_placeholder = ctk.CTkLabel(
            self.news_list_frame,
            text="Clique em Atualizar para carregar até 8 pautas confiáveis do dia em grade espaçosa.",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_DIM,
            wraplength=560,
            justify="center",
        )
        self.news_placeholder.grid(row=0, column=0, columnspan=2, padx=24, pady=56)

        self.manual_news_box = ctk.CTkTextbox(
            self.input_stack,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_INPUT,
            corner_radius=8,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=14),
            wrap="word",
        )

        # Rodapé fixo do Passo 1: contador de selecionadas + Gerar Vídeo
        foot1 = ctk.CTkFrame(step1, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER, height=64)
        foot1.grid(row=2, column=0, sticky="ew")
        foot1.grid_propagate(False)
        foot1.grid_columnconfigure(0, weight=1)
        foot1.grid_rowconfigure(0, weight=1)

        self.step1_selection_label = ctk.CTkLabel(
            foot1,
            text="Nenhuma pauta selecionada · clique em Atualizar ou use Texto Manual",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.step1_selection_label.grid(row=0, column=0, sticky="w", padx=18, pady=12)

        self.btn_sports_go = ctk.CTkButton(
            foot1,
            text="Gerar Vídeo",
            width=230,
            height=42,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_sports_generate,
        )
        self.btn_sports_go.grid(row=0, column=1, sticky="e", padx=16, pady=10)

    def _build_shorts_step2(self, step2: ctk.CTkFrame) -> None:
        """Passo 2 — Produção focada e centralizada com checklist visual, Ver Log colapsável e Parar."""
        step2.grid_columnconfigure(0, weight=1)
        step2.grid_rowconfigure(0, weight=1)

        center_host = ctk.CTkFrame(step2, fg_color="transparent")
        center_host.grid(row=0, column=0, sticky="nsew")
        center_host.grid_columnconfigure(0, weight=1)
        center_host.grid_columnconfigure(1, weight=6)
        center_host.grid_columnconfigure(2, weight=1)
        center_host.grid_rowconfigure(0, weight=1)

        card = ctk.CTkFrame(center_host, fg_color=BG_CARD, corner_radius=12, border_width=1, border_color=BORDER)
        card.grid(row=0, column=1, sticky="nsew", pady=10)
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(5, weight=1)

        # Cabeçalho do lote + %
        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 6))
        hdr.grid_columnconfigure(0, weight=1)

        self.prod_batch_label = ctk.CTkLabel(
            hdr,
            text="Produção · Aguardando início",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=TEXT_MAIN,
            anchor="w",
        )
        self.prod_batch_label.grid(row=0, column=0, sticky="w")

        self.prod_pct_label = ctk.CTkLabel(
            hdr,
            text="0%",
            font=ctk.CTkFont(family="Consolas", size=17, weight="bold"),
            text_color=ACCENT_SOFT,
            anchor="e",
        )
        self.prod_pct_label.grid(row=0, column=1, sticky="e")

        self.sports_status_label = ctk.CTkLabel(
            card,
            text="Selecione uma ou mais pautas no Passo 1 e clique em Gerar Vídeo.",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.sports_status_label.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 14))

        self.sports_progress_bar = ctk.CTkProgressBar(
            card, height=10, fg_color=BG_INPUT, progress_color=ACCENT, corner_radius=5
        )
        self.sports_progress_bar.set(0.0)
        self.sports_progress_bar.grid(row=2, column=0, sticky="ew", padx=24, pady=(0, 20))

        # Checklist visual das 5 etapas: Roteiro -> B-Roll -> Voz -> Remotion -> Auditoria
        stages_frame = ctk.CTkFrame(card, fg_color="transparent")
        stages_frame.grid(row=3, column=0, sticky="ew", padx=24, pady=(0, 20))
        stage_names = ["Roteiro", "B-Roll", "Voz", "Remotion", "Auditoria"]
        self.prod_stage_cards = []
        for idx_s, st_name in enumerate(stage_names):
            stages_frame.grid_columnconfigure(idx_s, weight=1, uniform="prod_stage")
            scard = ctk.CTkFrame(
                stages_frame, fg_color=BG_INPUT, corner_radius=10, border_width=1, border_color=BORDER_INPUT
            )
            scard.grid(row=0, column=idx_s, sticky="ew", padx=(0 if idx_s == 0 else 6, 0 if idx_s == 4 else 6))
            scard.grid_columnconfigure(0, weight=1)
            lbl_name = ctk.CTkLabel(
                scard,
                text=f"{idx_s + 1}. {st_name}",
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=TEXT_MUTED,
                anchor="center",
            )
            lbl_name.grid(row=0, column=0, padx=8, pady=(12, 3))
            lbl_state = ctk.CTkLabel(
                scard,
                text="Aguardando",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_DIM,
                anchor="center",
            )
            lbl_state.grid(row=1, column=0, padx=8, pady=(0, 12))
            self.prod_stage_cards.append((scard, lbl_name, lbl_state))

        # Linha de ações: Ver Log (colapsável) | Voltar às Pautas | Parar
        act_row = ctk.CTkFrame(card, fg_color="transparent")
        act_row.grid(row=4, column=0, sticky="ew", padx=24, pady=(0, 14))
        act_row.grid_columnconfigure(1, weight=1)

        self.btn_toggle_log = ctk.CTkButton(
            act_row,
            text="Ver Log",
            width=116,
            height=40,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._toggle_sports_log,
        )
        self.btn_toggle_log.grid(row=0, column=0, sticky="w")

        self.btn_sports_stop = ctk.CTkButton(
            act_row,
            text="Parar",
            width=142,
            height=40,
            corner_radius=8,
            border_width=1,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_sports_stop,
        )
        _apply_stop_btn_state(self.btn_sports_stop, False)
        self.btn_sports_stop.grid(row=0, column=2, sticky="e")

        # Console técnico recolhido por padrão (row=5 quando visível)
        self.sports_log_box = ctk.CTkTextbox(
            card,
            fg_color=BG_PREVIEW,
            border_width=1,
            border_color=BORDER_INPUT,
            corner_radius=8,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Consolas", size=12),
            wrap="word",
        )
        self.sports_log_box.configure(state="disabled")

    def _build_shorts_step3(self, step3: ctk.CTkFrame) -> None:
        """Passo 3 — Revisar & Publicar (tela cheia 50/50: preview à esquerda, QA + metadados à direita)."""
        step3.grid_columnconfigure(0, weight=1)
        step3.grid_rowconfigure(0, weight=0)
        step3.grid_rowconfigure(1, weight=1)

        # Topo: pílulas do lote + dropdown Recentes + botão Nova Pauta
        top3 = ctk.CTkFrame(step3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER, height=54)
        top3.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top3.grid_propagate(False)
        top3.grid_columnconfigure(0, weight=1)
        top3.grid_rowconfigure(0, weight=1)

        self.batch_pills_frame = ctk.CTkFrame(top3, fg_color="transparent")
        self.batch_pills_frame.grid(row=0, column=0, sticky="w", padx=(14, 8), pady=8)
        ctk.CTkLabel(
            self.batch_pills_frame,
            text="Último vídeo carregado",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_SUB,
        ).pack(side="left")

        right_top3 = ctk.CTkFrame(top3, fg_color="transparent")
        right_top3.grid(row=0, column=1, sticky="e", padx=(8, 14), pady=8)

        ctk.CTkLabel(
            right_top3, text="Recentes", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED
        ).pack(side="left", padx=(0, 8))

        self.recent_sports_var = ctk.StringVar(value="(Nenhum recente)")
        self.recent_sports_menu = ctk.CTkOptionMenu(
            right_top3,
            values=["(Nenhum recente)"],
            variable=self.recent_sports_var,
            command=self._on_recent_sports_selected,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=430,
            height=36,
            font=ctk.CTkFont(size=13),
        )
        self.recent_sports_menu.pack(side="left", padx=(0, 10))

        self.btn_nova_pauta = ctk.CTkButton(
            right_top3,
            text="Nova Pauta",
            width=126,
            height=36,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._set_shorts_step(1),
        )
        self.btn_nova_pauta.pack(side="left")

        # Corpo 50/50 equilibrado
        body3 = ctk.CTkFrame(step3, fg_color="transparent")
        body3.grid(row=1, column=0, sticky="nsew")
        body3.grid_columnconfigure(0, weight=1, uniform="s3_col")
        body3.grid_columnconfigure(1, weight=1, uniform="s3_col")
        body3.grid_rowconfigure(0, weight=1)

        # Coluna esquerda (~50%): preview_grid.jpg generoso + Ações locais + Atalhos YouTube/TikTok + Marcação TikTok
        left3 = ctk.CTkFrame(body3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        left3.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left3.grid_columnconfigure(0, weight=1)
        left3.grid_rowconfigure(0, weight=1)
        left3.grid_rowconfigure(1, weight=0)
        left3.grid_rowconfigure(2, weight=0)
        left3.grid_rowconfigure(3, weight=0)
        left3.grid_rowconfigure(4, weight=0)

        self.preview_card = ctk.CTkFrame(
            left3, fg_color=BG_PREVIEW, corner_radius=8, border_width=1, border_color=BORDER_PREVIEW
        )
        self.preview_card.grid(row=0, column=0, sticky="nsew", padx=12, pady=(12, 8))
        self.preview_card.grid_propagate(False)
        self.preview_card.grid_rowconfigure(0, weight=1)
        self.preview_card.grid_columnconfigure(0, weight=1)
        self.preview_card.bind("<Configure>", self._on_preview_card_resize)

        self.preview_label = ctk.CTkLabel(
            self.preview_card,
            text="A grade visual dos beats (preview_grid.jpg) aparecerá aqui.",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_DIM,
            cursor="hand2",
        )
        self.preview_label.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.preview_label.bind("<Button-1>", lambda _e: self._open_file(self.last_preview_grid))

        # Linha 1 de botões: Ações locais + controle discreto do celular (scrcpy / adb)
        left_btns = ctk.CTkFrame(left3, fg_color="transparent")
        left_btns.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        for lb_i in range(4):
            left_btns.grid_columnconfigure(lb_i, weight=1, uniform="s3_local_btn")

        self.btn_play_sports = ctk.CTkButton(
            left_btns,
            text="Assistir",
            height=40,
            corner_radius=8,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_sports_mp4),
        )
        self.btn_play_sports.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_open_sports_dir = ctk.CTkButton(
            left_btns,
            text="Abrir Pasta",
            height=40,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_folder(self.last_sports_dir or SPORTS_OUTPUT_ROOT),
        )
        self.btn_open_sports_dir.grid(row=0, column=1, sticky="ew", padx=4)

        self.btn_phone_mirror = ctk.CTkButton(
            left_btns,
            text="Celular",
            height=40,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_toggle_phone_mirror,
        )
        self.btn_phone_mirror.grid(row=0, column=2, sticky="ew", padx=4)

        self.btn_push_phone = ctk.CTkButton(
            left_btns,
            text="Enviar p/ Celular",
            height=40,
            corner_radius=8,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._on_push_video_to_phone,
        )
        self.btn_push_phone.grid(row=0, column=3, sticky="ew", padx=(4, 0))

        # Linha 2 de botões: Canais do clube ativo em janela isolada (YouTube Studio / Panorama / TikTok)
        channel_btns = ctk.CTkFrame(left3, fg_color="transparent")
        channel_btns.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))
        for c_idx in range(4):
            channel_btns.grid_columnconfigure(c_idx, weight=1, uniform="s3_chan_btn")

        self.btn_open_studio = ctk.CTkButton(
            channel_btns,
            text="YouTube Studio",
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_club_studio("studio"),
        )
        self.btn_open_studio.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_open_panorama = ctk.CTkButton(
            channel_btns,
            text="Panorama",
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_club_studio("analytics"),
        )
        self.btn_open_panorama.grid(row=0, column=1, sticky="ew", padx=4)

        self.btn_open_tiktok_upload = ctk.CTkButton(
            channel_btns,
            text="TikTok Studio",
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_club_studio("tiktok_upload"),
        )
        self.btn_open_tiktok_upload.grid(row=0, column=2, sticky="ew", padx=4)

        self.btn_open_tiktok_profile = ctk.CTkButton(
            channel_btns,
            text="Perfil TikTok",
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._open_club_studio("tiktok_profile"),
        )
        self.btn_open_tiktok_profile.grid(row=0, column=3, sticky="ew", padx=(4, 0))

        # Linha 3: Marcação em 1 clique do status TikTok (Pendente / Agendado / Publicado) + horário/URL opcionais
        tt_track_row = ctk.CTkFrame(
            left3, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT
        )
        tt_track_row.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 6))
        tt_track_row.grid_columnconfigure(3, weight=1)

        ctk.CTkLabel(
            tt_track_row,
            text="TikTok:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_MUTED,
        ).grid(row=0, column=0, padx=(10, 6), pady=6, sticky="w")

        self.step3_tiktok_status_var = ctk.StringVar(value="Pendente")
        self.step3_tiktok_status_seg = ctk.CTkSegmentedButton(
            tt_track_row,
            values=["Pendente", "Agendado", "Publicado"],
            variable=self.step3_tiktok_status_var,
            command=lambda _v: self._on_save_step3_tiktok_tracking(from_quick_click=True),
            height=30,
            fg_color=BG_CARD,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_CARD,
            unselected_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.step3_tiktok_status_seg.grid(row=0, column=1, padx=(0, 6), pady=5, sticky="w")

        self.step3_tiktok_sched_entry = ctk.CTkEntry(
            tt_track_row,
            width=102,
            height=30,
            fg_color=BG_CARD,
            border_color=BORDER,
            text_color=TEXT_MAIN,
            placeholder_text="25/12 19:00",
            placeholder_text_color=TEXT_DIM,
            font=ctk.CTkFont(size=12),
        )
        self.step3_tiktok_sched_entry.grid(row=0, column=2, padx=(0, 6), pady=5, sticky="w")
        self.step3_tiktok_sched_entry.bind("<Return>", lambda _e: self._on_save_step3_tiktok_tracking())

        self.step3_tiktok_url_entry = ctk.CTkEntry(
            tt_track_row,
            height=30,
            fg_color=BG_CARD,
            border_color=BORDER,
            text_color=TEXT_MAIN,
            placeholder_text="URL TikTok (opcional)",
            placeholder_text_color=TEXT_DIM,
            font=ctk.CTkFont(size=12),
        )
        self.step3_tiktok_url_entry.grid(row=0, column=3, padx=(0, 6), pady=5, sticky="ew")
        self.step3_tiktok_url_entry.bind("<Return>", lambda _e: self._on_save_step3_tiktok_tracking())

        self.btn_save_tiktok_track = ctk.CTkButton(
            tt_track_row,
            text="Salvar",
            width=64,
            height=30,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._on_save_step3_tiktok_tracking,
        )
        self.btn_save_tiktok_track.grid(row=0, column=4, padx=(0, 8), pady=5, sticky="e")

        self.step3_studio_status_label = ctk.CTkLabel(
            left3,
            text="",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SUB,
            anchor="w",
            justify="left",
            wraplength=540,
        )
        self.step3_studio_status_label.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 8))

        # Coluna direita (~50%): Card Resumo Auditor Olho Clínico + 3 Blocos de Metadados
        right3 = ctk.CTkFrame(body3, fg_color="transparent")
        right3.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right3.grid_columnconfigure(0, weight=1)
        right3.grid_rowconfigure(0, weight=0)
        right3.grid_rowconfigure(1, weight=1)

        # Card 1: Resumo inline do Auditor Olho Clínico
        self.qa_summary_card = ctk.CTkFrame(
            right3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER
        )
        self.qa_summary_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.qa_summary_card.grid_columnconfigure(0, weight=1)

        qa_top = ctk.CTkFrame(self.qa_summary_card, fg_color="transparent")
        qa_top.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 6))
        qa_top.grid_columnconfigure(1, weight=1)

        self.sports_qa_pill = ctk.CTkFrame(
            qa_top, fg_color=BG_INPUT, corner_radius=7, border_width=1, border_color=BORDER_INPUT, cursor="hand2"
        )
        self.sports_qa_pill.grid(row=0, column=0, sticky="w")
        self.sports_qa_badge = ctk.CTkLabel(
            self.sports_qa_pill,
            text="SEM AUDITORIA",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_MUTED,
            cursor="hand2",
        )
        self.sports_qa_badge.pack(padx=10, pady=3)
        self.sports_qa_pill.bind("<Button-1>", lambda _e: self._open_qa_audit_modal())
        self.sports_qa_badge.bind("<Button-1>", lambda _e: self._open_qa_audit_modal())

        self.inline_qa_score_lbl = ctk.CTkLabel(
            qa_top,
            text="Auditor Olho Clínico",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MAIN,
            anchor="w",
        )
        self.inline_qa_score_lbl.grid(row=0, column=1, sticky="w", padx=(10, 8))

        self.btn_inline_reaudit = ctk.CTkButton(
            qa_top,
            text="Reauditar",
            width=102,
            height=34,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._run_inline_reaudit,
        )
        self.btn_inline_reaudit.grid(row=0, column=2, sticky="e", padx=(0, 8))

        self.btn_open_qa_audit = ctk.CTkButton(
            qa_top,
            text="Detalhes",
            width=96,
            height=34,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._open_qa_audit_modal,
        )
        self.btn_open_qa_audit.grid(row=0, column=3, sticky="e")

        self.inline_qa_notes_lbl = ctk.CTkLabel(
            self.qa_summary_card,
            text="Selecione um vídeo recente ou gere um novo Short para ver o diagnóstico do Auditor.",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_SUB,
            anchor="w",
            justify="left",
            wraplength=540,
        )
        self.inline_qa_notes_lbl.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        # Card 2: 3 Blocos de Metadados bem espaçados (Título YT | Descrição + Hashtags | Comentário Fixado)
        meta_card = ctk.CTkFrame(
            right3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER
        )
        meta_card.grid(row=1, column=0, sticky="nsew")
        meta_card.grid_columnconfigure(0, weight=1)
        meta_card.grid_rowconfigure(2, weight=1)

        # Bloco 1: Título YT
        b1 = ctk.CTkFrame(meta_card, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
        b1.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        b1.grid_columnconfigure(0, weight=1)

        b1_hdr = ctk.CTkFrame(b1, fg_color="transparent")
        b1_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        b1_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            b1_hdr, text="Título YT", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED, anchor="w"
        ).grid(row=0, column=0, sticky="w")
        self.btn_copy_sports_title = ctk.CTkButton(
            b1_hdr,
            text="Copiar Título",
            width=150,
            height=32,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._copy_sports_title,
        )
        self.btn_copy_sports_title.grid(row=0, column=1, sticky="e")

        self.sports_title_label = ctk.CTkLabel(
            b1,
            text="O título otimizado (≤85 caracteres) aparecerá aqui.",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_DIM,
            anchor="w",
            justify="left",
            wraplength=520,
        )
        self.sports_title_label.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))

        # Bloco 2: Descrição + Hashtags (expande com espaço vertical disponível)
        b2 = ctk.CTkFrame(meta_card, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
        b2.grid(row=2, column=0, sticky="nsew", padx=12, pady=(0, 8))
        b2.grid_columnconfigure(0, weight=1)
        b2.grid_rowconfigure(1, weight=1)

        b2_hdr = ctk.CTkFrame(b2, fg_color="transparent")
        b2_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        b2_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            b2_hdr, text="Descrição + Hashtags", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED, anchor="w"
        ).grid(row=0, column=0, sticky="w")
        self.btn_copy_sports_meta = ctk.CTkButton(
            b2_hdr,
            text="Copiar Descrição",
            width=150,
            height=32,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._copy_sports_metadata,
        )
        self.btn_copy_sports_meta.grid(row=0, column=1, sticky="e")

        self.sports_caption_box = ctk.CTkTextbox(
            b2,
            height=72,
            fg_color="transparent",
            border_width=0,
            corner_radius=0,
            text_color=TEXT_DIM,
            font=ctk.CTkFont(size=14),
            wrap="word",
        )
        self.sports_caption_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 8))
        self.sports_caption_box.insert("1.0", "Descrição e hashtags prontas para publicação aparecerão aqui.")
        self.sports_caption_box.configure(state="disabled")

        # Bloco 3: Comentário Fixado
        b3 = ctk.CTkFrame(meta_card, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT)
        b3.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 12))
        b3.grid_columnconfigure(0, weight=1)

        b3_hdr = ctk.CTkFrame(b3, fg_color="transparent")
        b3_hdr.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        b3_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            b3_hdr, text="Comentário Fixado", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED, anchor="w"
        ).grid(row=0, column=0, sticky="w")
        self.btn_copy_sports_comment = ctk.CTkButton(
            b3_hdr,
            text="Copiar Comentário",
            width=150,
            height=32,
            corner_radius=7,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._copy_sports_comment,
        )
        self.btn_copy_sports_comment.grid(row=0, column=1, sticky="e")

        self.sports_comment_label = ctk.CTkLabel(
            b3,
            text="Pergunta pronta para fixar nos comentários aparecerá aqui.",
            font=ctk.CTkFont(size=14),
            text_color=TEXT_DIM,
            anchor="w",
            justify="left",
            wraplength=520,
        )
        self.sports_comment_label.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        self._refresh_step3_studio_context()

    def _load_step3_tiktok_tracking(self, job_dir: Path | None) -> None:
        if not hasattr(self, "step3_tiktok_status_var"):
            return
        has_job = bool(job_dir and (Path(job_dir) / "sports_job_data.json").exists())
        _apply_secondary_btn_state(self.btn_save_tiktok_track, has_job)
        data = load_job_tiktok_tracking(job_dir) if has_job else {"tiktok_status": "pendente", "tiktok_url": "", "tiktok_scheduled_at": ""}
        st_lbl_map = {"pendente": "Pendente", "agendado": "Agendado", "publicado": "Publicado"}
        self.step3_tiktok_status_var.set(st_lbl_map.get(data["tiktok_status"], "Pendente"))
        self.step3_tiktok_sched_entry.delete(0, "end")
        if data["tiktok_scheduled_at"]:
            self.step3_tiktok_sched_entry.insert(0, data["tiktok_scheduled_at"])
        self.step3_tiktok_url_entry.delete(0, "end")
        if data["tiktok_url"]:
            self.step3_tiktok_url_entry.insert(0, data["tiktok_url"])

    def _on_save_step3_tiktok_tracking(self, from_quick_click: bool = False) -> None:
        if not (self.last_sports_dir and (self.last_sports_dir / "sports_job_data.json").exists()):
            return
        st_raw = self.step3_tiktok_status_var.get().strip().lower()
        sched_raw = self.step3_tiktok_sched_entry.get().strip()
        url_raw = self.step3_tiktok_url_entry.get().strip()
        try:
            saved = save_job_tiktok_tracking(
                self.last_sports_dir,
                tiktok_status=st_raw,
                tiktok_url=url_raw,
                tiktok_scheduled_at=sched_raw,
                queue_store=self.scheduler_store,
            )
            if not from_quick_click:
                self._flash_copy_feedback(self.btn_save_tiktok_track, "Salvar", feedback_text="Salvo ✓")
            sched_txt = f" ({saved['tiktok_scheduled_at']})" if saved["tiktok_scheduled_at"] else ""
            msg = f"✔ TikTok marcado como '{saved['tiktok_status'].capitalize()}'{sched_txt}."
            self._log_sports(f"[TikTok] {msg}")
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg, text_color=STATUS_OK)
            self._render_metrics_dashboard()
        except Exception as exc:
            msg = f"Erro ao salvar status TikTok: {exc}"
            self._log_sports(msg)
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg[:130], text_color=STATUS_ERR)

    def _get_active_studio_config(self) -> dict[str, Any]:
        preset = self.sports_preset_var.get() if hasattr(self, "sports_preset_var") else ""
        custom_topic = self.custom_topic_entry.get().strip() if hasattr(self, "custom_topic_entry") else ""
        return resolve_club_studio_config(preset, config=self.global_cfg, custom_topic=custom_topic)

    def _refresh_step3_studio_context(self) -> None:
        if not hasattr(self, "step3_studio_status_label"):
            return
        cfg = self._get_active_studio_config()
        brand = str(cfg.get("channel_brand") or cfg.get("club_name") or "Canal")
        pdir = cfg.get("browser_profile_dir")
        chrome_prof = str(cfg.get("chrome_profile_name") or "").strip()
        if isinstance(pdir, Path):
            prof_tag = f"perfil {pdir.name}"
        elif chrome_prof:
            prof_tag = f"perfil {chrome_prof}"
        else:
            prof_tag = "navegador padrão"
        tt_handle = str(cfg.get("tiktok_handle") or "").strip()
        tt_tag = f" · TikTok @{tt_handle}" if tt_handle else ""
        self.step3_studio_status_label.configure(
            text=f"Canal ativo: {brand} · {prof_tag}{tt_tag}",
            text_color=TEXT_SUB,
        )

    def _open_club_studio(self, target: str = "studio") -> None:
        cfg = self._get_active_studio_config()
        brand = str(cfg.get("channel_brand") or cfg.get("club_name") or "Canal")
        labels_map = {
            "studio": "YouTube Studio",
            "analytics": "Panorama",
            "tiktok_profile": "Perfil TikTok",
            "tiktok_upload": "TikTok Studio",
        }
        label = labels_map.get(target, "YouTube Studio")
        try:
            res = open_club_youtube_studio(cfg, target=target)
        except Exception as exc:
            msg = f"Falha ao abrir {label}: {exc}"
            self._log_sports(msg)
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg[:130], text_color=STATUS_ERR)
            return

        if res.get("first_login"):
            folder_name = Path(str(res.get("profile_dir") or "")).name or cfg.get("club_id", "clube")
            msg = f"Perfil criado ({folder_name}) — faça login uma única vez na conta {brand} nessa janela."
            self._log_sports(f"[Canal] {msg} ({res.get('url')})")
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg, text_color=STATUS_WARN)
        elif res.get("used_fallback"):
            msg = f"{label} aberto no navegador padrão ({brand})."
            self._log_sports(f"[Canal] {msg} ({res.get('url')})")
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg, text_color=TEXT_SUB)
        else:
            browser_name = Path(str(res.get("browser") or "Chrome")).stem.capitalize()
            msg = f"✔ {label} aberto em janela isolada ({brand} · {browser_name})."
            self._log_sports(f"[Canal] {msg} -> {res.get('url')}")
            if hasattr(self, "step3_studio_status_label"):
                self.step3_studio_status_label.configure(text=msg, text_color=STATUS_OK)

    def _set_shorts_step(self, step_num: int) -> None:
        self._shorts_step = max(1, min(3, int(step_num)))
        for n, fr in self.shorts_step_frames.items():
            if n == self._shorts_step:
                fr.grid(row=0, column=0, sticky="nsew")
            else:
                fr.grid_forget()
        for n, btn in self.shorts_step_buttons.items():
            is_act = n == self._shorts_step
            btn.configure(
                fg_color=BG_ROW_SELECTED if is_act else BG_INPUT,
                hover_color=BTN_NEUTRAL_HOVER,
                border_width=2 if is_act else 1,
                border_color=ACCENT if is_act else BORDER_INPUT,
                text_color=TEXT_MAIN if is_act else TEXT_MUTED,
            )
        if self._shorts_step == 3:
            self._refresh_step3_studio_context()
            self.after(40, self._render_preview_image_to_fit)
        self.after(40, self._apply_shorts_responsive_widths)

    def _update_production_checklist(self, ratio: float, label: str = "", active_idx_override: int | None = None) -> None:
        """Atualiza visualmente o checklist de etapas no Passo 2 (`Roteiro -> B-Roll -> Voz -> Remotion -> Auditoria`)."""
        if not self.prod_stage_cards:
            return
        active_idx = active_idx_override if active_idx_override is not None else resolve_production_stage_state(ratio, label)[0]

        for idx_s, (scard, lbl_name, lbl_state) in enumerate(self.prod_stage_cards):
            if active_idx == -1:
                scard.configure(fg_color=BG_INPUT, border_color=BORDER_INPUT, border_width=1)
                lbl_name.configure(text_color=TEXT_MUTED)
                lbl_state.configure(text="Aguardando", text_color=TEXT_DIM)
            elif idx_s < active_idx:
                scard.configure(fg_color="#122B24", border_color=STATUS_OK, border_width=1)
                lbl_name.configure(text_color=TEXT_MAIN)
                lbl_state.configure(text="✔ Concluído", text_color=STATUS_OK)
            elif idx_s == active_idx:
                scard.configure(fg_color=BG_ROW_SELECTED, border_color=ACCENT, border_width=2)
                lbl_name.configure(text_color=TEXT_MAIN)
                lbl_state.configure(text="● Em andamento", text_color=ACCENT_SOFT)
            else:
                scard.configure(fg_color=BG_INPUT, border_color=BORDER_INPUT, border_width=1)
                lbl_name.configure(text_color=TEXT_MUTED)
                lbl_state.configure(text="Aguardando", text_color=TEXT_DIM)

    def _on_shorts_layout_resize(self, _event: Any = None) -> None:
        if self._shorts_layout_after_id:
            try:
                self.after_cancel(self._shorts_layout_after_id)
            except Exception:
                pass
        self._shorts_layout_after_id = self.after(70, self._apply_shorts_responsive_widths)

    def _apply_shorts_responsive_widths(self) -> None:
        self._shorts_layout_after_id = None
        if not hasattr(self, "shorts_steps_host"):
            return
        try:
            dpi_scale = max(1.0, float(self._get_window_scaling()))
            avail_w = int(self.shorts_steps_host.winfo_width() / dpi_scale)
            if avail_w < 700:
                return
            # Passo 1: 2 colunas confortáveis
            card_wrap = max(320, int((avail_w - 110) / 2) - 86)
            for lbl in list(self.news_title_labels):
                try:
                    lbl.configure(wraplength=card_wrap)
                except Exception:
                    pass
            # Passo 3: wrap dos metadados, notas QA e barra de status do Studio na coluna esquerda/direita (50%)
            half_w = max(380, int((avail_w - 24) / 2) - 62)
            for lbl in (
                self.inline_qa_notes_lbl,
                self.sports_title_label,
                self.sports_comment_label,
                getattr(self, "step3_studio_status_label", None),
            ):
                if lbl is None:
                    continue
                try:
                    lbl.configure(wraplength=half_w)
                except Exception:
                    pass
            # Largura confortável do dropdown Recentes no topo do Passo 3
            rec_w = max(340, min(500, avail_w - 520))
            if hasattr(self, "recent_sports_menu"):
                self.recent_sports_menu.configure(width=rec_w)
        except Exception:
            pass

    # ==================== EVENTOS E LÓGICA — CURTOS (9:16) ====================
    def _toggle_sports_log(self) -> None:
        if self._sports_log_visible:
            self.sports_log_box.grid_forget()
            self.btn_toggle_log.configure(text="Ver Log")
            self._sports_log_visible = False
        else:
            self.sports_log_box.grid(row=5, column=0, sticky="nsew", padx=24, pady=(0, 18))
            self.btn_toggle_log.configure(text="Ocultar Log")
            self._sports_log_visible = True

    def _on_sports_preset_changed(self, value: str) -> None:
        if value == "Custom":
            self.custom_row.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
        else:
            self.custom_row.grid_forget()
        self.global_cfg["sports_last_preset"] = value
        try:
            save_config(self.global_cfg)
        except Exception:
            pass
        self.sports_news_items = []
        self._render_news_checkboxes([])
        self._update_generate_button_label()
        self._refresh_step3_studio_context()

    def _on_input_mode_changed(self, mode: str) -> None:
        if mode == "Pautas":
            self.manual_news_box.grid_forget()
            self.news_list_frame.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
            _apply_secondary_btn_state(self.btn_fetch_rss, not self.is_busy)
        else:
            self.news_list_frame.grid_forget()
            self.manual_news_box.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
            _apply_secondary_btn_state(self.btn_fetch_rss, False)
        self._update_generate_button_label()

    def _render_news_checkboxes(self, items: list[dict[str, Any]]) -> None:
        for child in self.news_list_frame.winfo_children():
            child.destroy()
        self.news_check_vars = []
        self.news_row_cards = []
        self.news_title_labels = []
        try:
            dpi_scale = max(1.0, float(self._get_window_scaling()))
            avail_w = int(self.shorts_steps_host.winfo_width() / dpi_scale)
            wrap_w = max(320, int((avail_w - 110) / 2) - 86) if avail_w >= 700 else 440
        except Exception:
            wrap_w = 440

        if not items:
            lbl = ctk.CTkLabel(
                self.news_list_frame,
                text="Clique em Atualizar para carregar até 8 pautas confiáveis.",
                font=ctk.CTkFont(size=14),
                text_color=TEXT_DIM,
                wraplength=560,
                justify="center",
            )
            lbl.grid(row=0, column=0, columnspan=2, padx=24, pady=56)
            return

        # Pré-seleciona APENAS a primeira pauta fresca (nunca pré-marca pauta já coberta nos últimos 5 dias!)
        first_fresh_idx = next(
            (i for i, it in enumerate(items[:8]) if not it.get("already_covered_recent")),
            -1,
        )

        for idx, it in enumerate(items[:8]):
            is_covered = bool(it.get("already_covered_recent"))
            is_sel = idx == first_fresh_idx and not is_covered
            var = ctk.BooleanVar(value=is_sel)
            self.news_check_vars.append(var)

            row = ctk.CTkFrame(
                self.news_list_frame,
                fg_color=BG_ROW_SELECTED if is_sel else BG_ROW,
                corner_radius=9,
                border_width=2 if is_sel else 1,
                border_color=ACCENT if is_sel else BORDER_INPUT,
                cursor="hand2",
            )
            row.grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=7, pady=7)
            row.grid_columnconfigure(1, weight=1)
            self.news_row_cards.append(row)

            cb = ctk.CTkCheckBox(
                row,
                text="",
                variable=var,
                width=24,
                checkbox_width=20,
                checkbox_height=20,
                corner_radius=4,
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                border_color=BTN_BORDER,
                command=lambda i=idx: self._on_news_checkbox_toggled(i),
            )
            cb.grid(row=0, column=0, rowspan=2, padx=(10, 8), pady=12, sticky="n")

            raw_title = str(it.get("title") or "").strip()
            short_title = (raw_title[:136] + "…") if len(raw_title) > 138 else raw_title
            lbl_title = ctk.CTkLabel(
                row,
                text=short_title,
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=TEXT_MUTED if is_covered else TEXT_MAIN,
                anchor="w",
                justify="left",
                wraplength=wrap_w,
                cursor="hand2",
            )
            lbl_title.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(9, 4))
            self.news_title_labels.append(lbl_title)

            src = str(it.get("source") or "Fonte").strip()
            age_h = it.get("age_hours")
            is_fresh_24h = isinstance(age_h, (int, float)) and float(age_h) < 24.0
            age_str = f"{int(round(float(age_h)))}h" if isinstance(age_h, (int, float)) and age_h < 168 else "recente"
            corr_n = int(it.get("corroborating_count") or len(it.get("corroborating_sources") or []))
            corr_str = f" · {corr_n} fontes" if corr_n > 1 else ""
            if is_covered:
                d_ago = int(it.get("covered_days_ago") or 0)
                cov_txt = "⚠ Já coberto hoje" if d_ago <= 0 else f"⚠ Já coberto há {d_ago}d"
                meta_txt = f"{src}{corr_str} · {age_str}  ·  {cov_txt}"
                meta_col = STATUS_WARN
            elif corr_n > 1 or is_fresh_24h:
                meta_txt = f"{src}{corr_str} · {age_str}"
                meta_col = ACCENT_SOFT
            else:
                meta_txt = f"{src}{corr_str} · {age_str}"
                meta_col = TEXT_SUB

            lbl_meta = ctk.CTkLabel(
                row,
                text=meta_txt,
                font=ctk.CTkFont(size=12),
                text_color=meta_col,
                anchor="w",
                cursor="hand2",
            )
            lbl_meta.grid(row=1, column=1, sticky="w", padx=(0, 12), pady=(0, 9))

            # Clicar no card inteiro também alterna a seleção suavemente
            def _click_card(_e: Any, i: int = idx) -> None:
                if i < len(self.news_check_vars):
                    self.news_check_vars[i].set(not self.news_check_vars[i].get())
                    self._on_news_checkbox_toggled(i)

            row.bind("<Button-1>", _click_card)
            lbl_title.bind("<Button-1>", _click_card)
            lbl_meta.bind("<Button-1>", _click_card)

        self._update_generate_button_label()

    def _refresh_news_card_highlights(self) -> None:
        for idx, card in enumerate(self.news_row_cards):
            if idx >= len(self.news_check_vars):
                continue
            sel = bool(self.news_check_vars[idx].get())
            card.configure(
                fg_color=BG_ROW_SELECTED if sel else BG_ROW,
                border_width=2 if sel else 1,
                border_color=ACCENT if sel else BORDER_INPUT,
            )

    def _on_news_checkbox_toggled(self, changed_idx: int) -> None:
        # Limite suave de até 3 pautas simultâneas na fila
        checked = [i for i, v in enumerate(self.news_check_vars) if v.get()]
        if len(checked) > 3:
            self.news_check_vars[changed_idx].set(False)
            self._set_sports_progress(self.sports_progress_bar.get(), "Máximo de 3 pautas por fila.")
        self._refresh_news_card_highlights()
        self._update_generate_button_label()

    def _selected_news_articles(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx, var in enumerate(self.news_check_vars):
            if var.get() and idx < len(self.sports_news_items):
                out.append(self.sports_news_items[idx])
        return out[:3]

    def _update_generate_button_label(self) -> None:
        if self.input_mode_var.get() == "Texto Manual":
            self.btn_sports_go.configure(text="Gerar Vídeo")
            if hasattr(self, "step1_selection_label"):
                self.step1_selection_label.configure(
                    text="Modo Texto Manual · cole a pauta acima e clique em Gerar Vídeo",
                    text_color=TEXT_MUTED,
                )
            return
        n_sel = len(self._selected_news_articles())
        if n_sel > 1:
            self.btn_sports_go.configure(text=f"Gerar Fila ({n_sel})")
            if hasattr(self, "step1_selection_label"):
                self.step1_selection_label.configure(
                    text=f"{n_sel} pautas selecionadas na fila (máx. 3)",
                    text_color=ACCENT_SOFT,
                )
        elif n_sel == 1:
            self.btn_sports_go.configure(text="Gerar Vídeo")
            if hasattr(self, "step1_selection_label"):
                self.step1_selection_label.configure(
                    text="1 pauta selecionada · pronta para produção",
                    text_color=STATUS_OK,
                )
        else:
            self.btn_sports_go.configure(text="Gerar Vídeo")
            if hasattr(self, "step1_selection_label"):
                self.step1_selection_label.configure(
                    text="Nenhuma pauta marcada (usará pauta #1 automática) · máx. 3 por fila",
                    text_color=TEXT_MUTED,
                )

    def _set_sports_progress(
        self,
        ratio: float,
        label: str,
        *,
        job_ratio: float | None = None,
    ) -> None:
        stage_ratio_in = job_ratio if job_ratio is not None else ratio
        active_idx, synced_stage_ratio = resolve_production_stage_state(stage_ratio_in, label)
        if job_ratio is None:
            bar_ratio = synced_stage_ratio
        else:
            bar_ratio = max(0.0, min(1.0, float(ratio)))
        self.sports_progress_bar.set(bar_ratio)
        pct = int(round(bar_ratio * 100))
        if hasattr(self, "prod_pct_label"):
            self.prod_pct_label.configure(text=f"{pct}%")
        self.sports_status_label.configure(text=label)
        self._update_production_checklist(synced_stage_ratio, label, active_idx_override=active_idx)

    def _set_sports_caption_text(self, text: str) -> None:
        self.sports_caption_box.configure(state="normal")
        self.sports_caption_box.delete("1.0", "end")
        self.sports_caption_box.insert("1.0", text)
        self.sports_caption_box.configure(state="disabled")

    def _on_preview_card_resize(self, _event: Any = None) -> None:
        if self._preview_pil_rgb is None:
            return
        if self._preview_resize_after_id:
            try:
                self.after_cancel(self._preview_resize_after_id)
            except Exception:
                pass
        self._preview_resize_after_id = self.after(70, self._render_preview_image_to_fit)

    def _render_preview_image_to_fit(self) -> None:
        self._preview_resize_after_id = None
        rgb = self._preview_pil_rgb
        if rgb is None:
            return
        try:
            dpi_scale = max(1.0, float(self._get_window_scaling()))
            avail_w = int(self.preview_card.winfo_width() / dpi_scale) - 18
            avail_h = int(self.preview_card.winfo_height() / dpi_scale) - 18
            if avail_w < 120 or avail_h < 100:
                return
            w, h = rgb.size
            scale = min(avail_w / float(max(1, w)), avail_h / float(max(1, h)))
            dw = max(80, int(round(w * scale)))
            dh = max(60, int(round(h * scale)))
            self._preview_ctk_img = ctk.CTkImage(light_image=rgb, dark_image=rgb, size=(dw, dh))
            self.preview_label.configure(image=self._preview_ctk_img, text="")
        except Exception as exc:
            self._log_sports(f"Aviso ao redimensionar preview_grid.jpg: {exc}")

    def _display_preview_grid(self, img_path: Path | None) -> None:
        if not img_path or not img_path.exists():
            return
        try:
            with Image.open(img_path) as im:
                self._preview_pil_rgb = im.convert("RGB").copy()
            self.update_idletasks()
            self._render_preview_image_to_fit()
        except Exception as exc:
            self._log_sports(f"Aviso ao exibir preview_grid.jpg: {exc}")

    def _run_fetch_rss(self) -> None:
        if self.is_busy:
            return
        preset = self.sports_preset_var.get()
        custom_topic = self.custom_topic_entry.get().strip()
        custom_lang = "en-US" if self.custom_lang_var.get() == "EN-US" else "es-MX"

        self._set_all_busy(True)
        if hasattr(self, "step1_status_label"):
            self.step1_status_label.configure(text=f"Buscando pautas confiáveis ({preset})...", text_color=ACCENT_SOFT)
        self._set_sports_progress(0.15, f"Buscando pautas confiáveis ({preset})...")

        def _worker() -> None:
            try:
                items = fetch_hot_sports_news(
                    preset_name=preset,
                    custom_topic=custom_topic,
                    custom_lang=custom_lang,
                    limit=8,
                    config=self.global_cfg,
                    log_cb=lambda m: self.after(0, lambda msg=m: self._log_sports(msg)),
                )
                self.after(0, lambda res=items: self._finish_fetch_rss_ok(res))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_sports_err(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_fetch_rss_ok(self, items: list[dict[str, Any]]) -> None:
        self._set_all_busy(False)
        self.sports_news_items = items[:8]
        self._render_news_checkboxes(self.sports_news_items)
        if not self.sports_news_items:
            if hasattr(self, "step1_status_label"):
                self.step1_status_label.configure(text="Nenhuma pauta confiável encontrada no momento.", text_color=STATUS_WARN)
            self._set_sports_progress(0.0, "Nenhuma pauta confiável encontrada no momento.")
        else:
            if hasattr(self, "step1_status_label"):
                self.step1_status_label.configure(text=f"{len(self.sports_news_items)} pautas confiáveis carregadas", text_color=STATUS_OK)
            self._set_sports_progress(0.0, f"{len(self.sports_news_items)} pautas prontas")

    def _run_sports_generate(self) -> None:
        if self.is_busy:
            return
        preset = self.sports_preset_var.get()
        custom_topic = self.custom_topic_entry.get().strip()
        custom_lang = "en-US" if self.custom_lang_var.get() == "EN-US" else "es-MX"
        voice = "sports_puck" if "Puck" in self.sports_voice_choice else "sports_charon"

        is_manual = self.input_mode_var.get() == "Texto Manual"
        manual_txt = self.manual_news_box.get("1.0", "end").strip() if is_manual else ""

        queue_jobs: list[dict[str, Any] | None] = []
        if is_manual:
            if not manual_txt:
                if hasattr(self, "step1_status_label"):
                    self.step1_status_label.configure(text="Cole um texto no campo Texto Manual antes de gerar.", text_color=STATUS_WARN)
                self._set_sports_progress(0.0, "Cole um texto no campo Texto Manual antes de gerar.")
                return
            queue_jobs = [None]
        else:
            selected = self._selected_news_articles()
            queue_jobs = selected if selected else [None]

        total_jobs = len(queue_jobs)
        self.batch_results = []
        self.active_batch_idx = -1
        self._render_batch_pills()
        cancel_token = CancellationToken()
        self._sports_cancel_token = cancel_token
        self._set_all_busy(True)
        _apply_stop_btn_state(self.btn_sports_stop, True)
        if hasattr(self, "prod_batch_label"):
            self.prod_batch_label.configure(
                text=f"Produzindo · {preset} ({'lote 1/' + str(total_jobs) if total_jobs > 1 else '1 vídeo'})"
            )
        self._set_sports_progress(0.03, f"Iniciando geração ({total_jobs} item{'s' if total_jobs > 1 else ''})...")
        # Muda automaticamente para o Passo 2 (Produção)
        self._set_shorts_step(2)

        def _worker() -> None:
            last_res: dict[str, Any] | None = None
            try:
                for ji, art in enumerate(queue_jobs, 1):
                    cancel_token.check()
                    prefix = f"[{ji}/{total_jobs}] " if total_jobs > 1 else ""
                    if total_jobs > 1:
                        self.after(
                            0,
                            lambda idx=ji, tot=total_jobs, pr=preset: self.prod_batch_label.configure(
                                text=f"Produzindo · {pr} · Lote [{idx}/{tot}]"
                            ),
                        )

                    def _prog(r: float, lbl: str, pfx: str = prefix, idx: int = ji) -> None:
                        if cancel_token.is_cancelled:
                            return
                        _, synced_job_r = resolve_production_stage_state(r, lbl)
                        overall = ((idx - 1) + synced_job_r) / float(total_jobs)
                        self.after(
                            0,
                            lambda pr=overall, jr=synced_job_r, tx=f"{pfx}{lbl}": self._set_sports_progress(
                                pr, tx, job_ratio=jr if total_jobs > 1 else None
                            ),
                        )

                    res = generate_sports_viral_65s(
                        preset_name=preset,
                        selected_article=art,
                        manual_news_text=manual_txt if is_manual else "",
                        custom_topic=custom_topic,
                        custom_lang=custom_lang,
                        voice_choice=voice,
                        config=self.global_cfg,
                        log_cb=lambda m: self.after(0, lambda msg=m: self._log_sports(msg)),
                        progress_cb=_prog,
                        cancel_token=cancel_token,
                    )
                    cancel_token.check()
                    last_res = res
                    self.after(0, lambda r=res, idx=ji, tot=total_jobs: self._apply_sports_result(r, idx, tot))

                if last_res is not None:
                    self.after(0, lambda r=last_res, tot=total_jobs: self._finish_sports_ok(r, tot))
            except JobCancelledError:
                self.after(0, self._finish_sports_cancelled)
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_sports_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-SportsGen").start()

    def _on_sports_stop(self) -> None:
        tok = self._sports_cancel_token
        if tok is None or tok.is_cancelled:
            return
        _apply_stop_btn_state(self.btn_sports_stop, False, stopping=True)
        self._set_sports_progress(self.sports_progress_bar.get(), "Interrompendo geração...")
        self._log_sports("Cancelamento solicitado pelo usuário — encerrando processos ativos...")
        threading.Thread(target=tok.cancel, daemon=True, name="FabricaTK-CancelSports").start()

    def _finish_sports_cancelled(self) -> None:
        self._sports_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_sports_stop, False)
        if hasattr(self, "prod_batch_label"):
            self.prod_batch_label.configure(text="Produção interrompida")
        self._set_sports_progress(0.0, "Geração interrompida pelo usuário")
        self._log_sports("Geração interrompida pelo usuário.")
        self._refresh_recent_sports_dropdown(select_work_dir=self.last_sports_dir)

    def _apply_sports_result(self, res: dict[str, Any], idx: int, total: int) -> None:
        item_entry = dict(res)
        item_entry["_batch_idx"] = idx
        item_entry["_batch_total"] = total
        # Evita duplicar se já existe o mesmo `work_dir` no lote atual
        wdir_s = str(res.get("work_dir") or "")
        existing_pos = next((i for i, b in enumerate(self.batch_results) if str(b.get("work_dir") or "") == wdir_s), -1)
        if existing_pos >= 0:
            self.batch_results[existing_pos] = item_entry
            self.active_batch_idx = existing_pos
        else:
            self.batch_results.append(item_entry)
            self.active_batch_idx = len(self.batch_results) - 1

        self._display_sports_result_payload(item_entry)
        self._render_batch_pills()
        self._refresh_recent_sports_dropdown(select_work_dir=Path(wdir_s) if wdir_s else None)

    def _display_sports_result_payload(self, res: dict[str, Any]) -> None:
        mp4_p = res.get("mp4_path")
        meta_p = res.get("metadata_path")
        wdir_p = res.get("work_dir")
        pgrid = res.get("preview_grid_path")

        self.last_sports_mp4 = Path(mp4_p) if mp4_p else None
        self.last_sports_meta = Path(meta_p) if meta_p else None
        self.last_sports_dir = Path(wdir_p) if wdir_p else None
        self.last_preview_grid = Path(pgrid) if pgrid else None

        yt_title = str(res.get("youtube_title") or res.get("headline_banner") or "").strip()
        cap = str(res.get("tiktok_caption") or "").strip()
        tags = " ".join(res.get("hashtags") or [])
        yt_desc = str(res.get("youtube_description") or "").strip()
        if not yt_desc:
            yt_desc = f"{cap}\n\n{tags}".strip() if cap else str(res.get("metadata_text") or "")[:400]
        pinned_cmt = str(res.get("pinned_comment") or "").strip()

        self.last_youtube_title = yt_title
        self.last_youtube_description = yt_desc
        self.last_pinned_comment = pinned_cmt

        has_mp4 = bool(self.last_sports_mp4 and self.last_sports_mp4.exists())
        has_dir = bool(self.last_sports_dir and self.last_sports_dir.exists())
        _apply_secondary_btn_state(self.btn_play_sports, has_mp4)
        if hasattr(self, "btn_push_phone"):
            _apply_secondary_btn_state(self.btn_push_phone, has_mp4 and not self._phone_busy)
        _apply_secondary_btn_state(self.btn_copy_sports_title, bool(yt_title))
        _apply_secondary_btn_state(self.btn_copy_sports_meta, bool(yt_desc))
        _apply_secondary_btn_state(self.btn_copy_sports_comment, bool(pinned_cmt))
        self._display_preview_grid(self.last_preview_grid)
        self._load_step3_tiktok_tracking(self.last_sports_dir)

        if yt_title:
            self.sports_title_label.configure(text=yt_title, text_color=TEXT_MAIN)
        else:
            self.sports_title_label.configure(text="O título otimizado (≤85 caracteres) aparecerá aqui.", text_color=TEXT_DIM)
        self.sports_caption_box.configure(text_color=TEXT_BODY if yt_desc else TEXT_DIM)
        self._set_sports_caption_text(yt_desc or "Descrição e hashtags prontas para publicação aparecerão aqui.")
        if pinned_cmt:
            self.sports_comment_label.configure(text=pinned_cmt, text_color=TEXT_BODY)
        else:
            self.sports_comment_label.configure(text="Pergunta pronta para fixar nos comentários aparecerá aqui.", text_color=TEXT_DIM)

        qa_rep = res.get("qa_report") if isinstance(res.get("qa_report"), dict) else {}
        self.last_qa_report = dict(qa_rep)
        disp = resolve_qa_badge_display(qa_rep)
        v_up = disp["verdict"]
        sc = disp["score"]
        act_up = disp["action"]
        bg_pill, col_pill = disp["bg_color"], disp["text_color"]

        self.sports_qa_pill.configure(fg_color=bg_pill, border_width=1, border_color=col_pill if act_up else BORDER_INPUT)
        self.sports_qa_badge.configure(text=act_up or "SEM AUDITORIA", text_color=col_pill)
        if disp["is_error"]:
            self.inline_qa_score_lbl.configure(text="Erro na API QA", text_color=STATUS_ERR)
            self.btn_open_qa_audit.configure(text="Detalhes")
            self.btn_inline_reaudit.configure(text="Reauditar")
            self.inline_qa_notes_lbl.configure(
                text=f"✖  {disp['error_message']}",
                text_color="#FECACA",
            )
        elif v_up and v_up != "PULADO":
            self.inline_qa_score_lbl.configure(text=f"{sc}/100 · {v_up}", text_color=col_pill)
            self.btn_open_qa_audit.configure(text="Detalhes")
            self.btn_inline_reaudit.configure(text="Reauditar")
            # Monta resumo conciso de pontos fortes + alertas já visível no Passo 3
            hl_list = [str(x).strip() for x in (qa_rep.get("highlights") or []) if str(x).strip()][:2]
            iss_list = [str(x).strip() for x in (qa_rep.get("timestamped_issues") or qa_rep.get("issues") or []) if str(x).strip()][:2]
            summary_lines: list[str] = []
            for h in hl_list:
                summary_lines.append(f"✔  {h}")
            for iss in iss_list:
                summary_lines.append(f"▸  {iss}")
            if not summary_lines:
                summary_lines.append("Vídeo auditado sem apontamentos críticos. Clique em Detalhes para ver todas as notas.")
            self.inline_qa_notes_lbl.configure(
                text="\n".join(summary_lines),
                text_color=TEXT_BODY if not iss_list else "#FDE68A",
            )
        else:
            self.inline_qa_score_lbl.configure(text="Auditor Olho Clínico", text_color=TEXT_MAIN)
            self.btn_open_qa_audit.configure(text="Detalhes")
            self.btn_inline_reaudit.configure(text="Auditar")
            self.inline_qa_notes_lbl.configure(
                text="Este vídeo ainda não foi auditado. Clique em Auditar para rodar o Olho Clínico.",
                text_color=TEXT_SUB,
            )
        can_audit = has_dir and has_mp4
        _apply_secondary_btn_state(self.btn_open_qa_audit, can_audit)
        _apply_secondary_btn_state(self.btn_inline_reaudit, can_audit and not self._inline_reauditing)

    def _run_inline_reaudit(self) -> None:
        """Executa o Auditor Olho Clínico diretamente a partir do card resumo no Passo 3."""
        if self._inline_reauditing or not (self.last_sports_dir and self.last_sports_dir.exists()):
            return
        self._inline_reauditing = True
        jdir = self.last_sports_dir
        self.btn_inline_reaudit.configure(state="disabled", text="Auditando...")
        self.inline_qa_notes_lbl.configure(
            text="Executando Auditor Olho Clínico (áudio, legendas, cortes, fatos e título)... aguarde ~20–35s.",
            text_color=ACCENT_SOFT,
        )

        def _worker() -> None:
            try:
                new_rep, _new_jd = reaudit_saved_job_folder(
                    jdir,
                    config=self.global_cfg,
                    log_cb=lambda m: self.after(0, lambda msg=m: self._log_sports(msg)),
                )
                self.after(0, lambda d=jdir, r=new_rep: self._finish_inline_reaudit_ok(d, r))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_inline_reaudit_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-InlineReaudit").start()

    def _finish_inline_reaudit_ok(self, job_dir: Path, new_rep: dict[str, Any]) -> None:
        self._inline_reauditing = False
        self._on_external_qa_updated(job_dir, new_rep)

    def _finish_inline_reaudit_err(self, err: str) -> None:
        self._inline_reauditing = False
        _apply_secondary_btn_state(self.btn_inline_reaudit, bool(self.last_sports_dir and self.last_sports_mp4))
        self.btn_inline_reaudit.configure(text="Reauditar")
        self.inline_qa_notes_lbl.configure(text=f"Erro na auditoria: {err[:110]}", text_color=STATUS_ERR)

    @staticmethod
    def _short_batch_label(title: str, qa_rep: dict[str, Any] | None, idx: int, total: int) -> str:
        clean = str(title or "").split("#")[0].strip(" ¿?¡!—–-:")
        words = [w for w in clean.split() if len(w) >= 3][:2]
        snippet = " ".join(words)[:16] if words else f"Vídeo {idx}"
        sc = int((qa_rep or {}).get("score") or 0)
        qa_s = f" · QA {sc}" if sc > 0 else ""
        return f"[{idx}/{total}] {snippet}{qa_s}"

    def _render_batch_pills(self) -> None:
        if not hasattr(self, "batch_pills_frame"):
            return
        for ch in self.batch_pills_frame.winfo_children():
            ch.destroy()
        if not self.batch_results:
            ctk.CTkLabel(
                self.batch_pills_frame,
                text="Histórico recente carregado" if self.last_sports_mp4 else "Selecione em Recentes ou gere um vídeo",
                font=ctk.CTkFont(size=12),
                text_color=TEXT_SUB,
            ).pack(side="left")
            return
        tot = max(len(self.batch_results), max(int(b.get("_batch_total") or 1) for b in self.batch_results))
        for i, item in enumerate(self.batch_results):
            is_act = i == self.active_batch_idx
            lbl = self._short_batch_label(
                str(item.get("youtube_title") or item.get("article_title") or ""),
                item.get("qa_report") if isinstance(item.get("qa_report"), dict) else None,
                i + 1,
                tot,
            )
            btn = ctk.CTkButton(
                self.batch_pills_frame,
                text=lbl,
                height=32,
                width=20,
                corner_radius=7,
                fg_color=BG_ROW_SELECTED if is_act else BG_ROW,
                hover_color=BTN_NEUTRAL_HOVER,
                border_width=2 if is_act else 1,
                border_color=ACCENT if is_act else BORDER_INPUT,
                text_color=TEXT_MAIN if is_act else TEXT_MUTED,
                font=ctk.CTkFont(size=12, weight="bold" if is_act else "normal"),
                command=lambda idx_sel=i: self._select_batch_item(idx_sel),
            )
            btn.pack(side="left", padx=(0, 6))

    def _select_batch_item(self, idx_sel: int) -> None:
        if 0 <= idx_sel < len(self.batch_results):
            self.active_batch_idx = idx_sel
            item = self.batch_results[idx_sel]
            self._display_sports_result_payload(item)
            self._render_batch_pills()
            dur = float(item.get("duration_sec") or 0.0)
            wc = int(item.get("word_count") or 0)
            src = str(item.get("article_source") or "")
            self.sports_status_label.configure(
                text=f"Lote [{idx_sel + 1}/{len(self.batch_results)}] · {dur:.1f}s · {wc} palavras" + (f" · {src}" if src else "")
            )

    def _load_job_folder_payload(self, job_dir: Path) -> dict[str, Any] | None:
        jdir = Path(job_dir)
        if not jdir.exists():
            return None
        jd_path = jdir / "sports_job_data.json"
        jd: dict[str, Any] = {}
        if jd_path.exists():
            try:
                jd = json.loads(jd_path.read_text(encoding="utf-8"))
            except Exception:
                jd = {}
        mp4s = sorted(jdir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        pgrid = jdir / "preview_grid.jpg"
        meta_p = jdir / "tiktok_metadata.txt"
        script_d = jd.get("script") if isinstance(jd.get("script"), dict) else {}
        art_d = jd.get("article") if isinstance(jd.get("article"), dict) else {}
        return {
            "work_dir": jdir,
            "mp4_path": mp4s[0] if mp4s else None,
            "metadata_path": meta_p if meta_p.exists() else None,
            "preview_grid_path": pgrid if pgrid.exists() else None,
            "youtube_title": str(jd.get("youtube_title") or script_d.get("youtube_title") or ""),
            "youtube_description": str(jd.get("youtube_description") or script_d.get("youtube_description") or ""),
            "pinned_comment": str(jd.get("pinned_comment") or script_d.get("pinned_comment") or ""),
            "tiktok_caption": str(script_d.get("tiktok_caption") or ""),
            "hashtags": list(jd.get("hashtags") or script_d.get("hashtags") or []),
            "qa_report": jd.get("qa_report") if isinstance(jd.get("qa_report"), dict) else {},
            "duration_sec": float(jd.get("durationSec") or 0.0),
            "word_count": int((jd.get("audit") or {}).get("wordCount") or script_d.get("word_count") or 0),
            "article_title": str(art_d.get("title") or jdir.name),
            "article_source": str(art_d.get("source") or ""),
            "metadata_text": meta_p.read_text(encoding="utf-8") if meta_p.exists() else "",
        }

    def _refresh_recent_sports_dropdown(
        self,
        select_work_dir: Path | None = None,
        auto_load_first: bool = False,
    ) -> None:
        if not hasattr(self, "recent_sports_menu"):
            return
        self._recent_jobs_map = {}
        labels: list[str] = []
        selected_lbl = ""
        if SPORTS_OUTPUT_ROOT.exists():
            all_dirs = sorted(
                [d for d in SPORTS_OUTPUT_ROOT.iterdir() if d.is_dir() and (d / "sports_job_data.json").exists()],
                key=lambda d: d.stat().st_mtime,
                reverse=True,
            )
            for d in all_dirs:
                if len(labels) >= 15:
                    break
                # Ignora pastas abortadas ou incompletas sem `.mp4` final concluído
                if (d / "_ABORTED").exists():
                    continue
                has_mp4 = any(p.is_file() and p.stat().st_size > 50_000 for p in d.glob("*.mp4"))
                if not has_mp4:
                    continue
                try:
                    jd = json.loads((d / "sports_job_data.json").read_text(encoding="utf-8"))
                except Exception:
                    continue
                script_d = jd.get("script") if isinstance(jd.get("script"), dict) else {}
                art_d = jd.get("article") if isinstance(jd.get("article"), dict) else {}
                raw_yt = str(
                    jd.get("youtube_title")
                    or script_d.get("youtube_title")
                    or art_d.get("title")
                    or jd.get("preset")
                    or "Vídeo"
                ).split("#")[0].strip(" -–—|:")
                # Fallback limpo caso seja pasta antiga sem título gravado
                if not raw_yt or raw_yt == d.name:
                    club_lbl = str(jd.get("clubProfile") or jd.get("preset") or "Short").replace("_", " ").title()
                    raw_yt = f"{club_lbl} · Short"
                short_yt = (raw_yt[:46] + "…") if len(raw_yt) > 48 else raw_yt
                dt_s = datetime.fromtimestamp(d.stat().st_mtime).strftime("%d/%m %H:%M")
                qa_sc = int((jd.get("qa_report") or {}).get("score") or 0)
                qa_tag = f" · QA {qa_sc}" if qa_sc > 0 else ""
                lbl = f"{dt_s} · {short_yt}{qa_tag}"
                # Evita colisão de chave exata
                base_lbl = lbl
                n_dup = 2
                while lbl in self._recent_jobs_map:
                    lbl = f"{base_lbl} ({n_dup})"
                    n_dup += 1
                self._recent_jobs_map[lbl] = d
                labels.append(lbl)
                if select_work_dir and d.resolve() == Path(select_work_dir).resolve():
                    selected_lbl = lbl

        if not labels:
            self.recent_sports_menu.configure(values=["(Nenhum recente)"])
            self.recent_sports_var.set("(Nenhum recente)")
            return
        self.recent_sports_menu.configure(values=labels)
        if selected_lbl:
            self.recent_sports_var.set(selected_lbl)
        elif self.recent_sports_var.get() not in self._recent_jobs_map:
            self.recent_sports_var.set(labels[0])
        if auto_load_first and labels:
            self.recent_sports_var.set(labels[0])
            self._on_recent_sports_selected(labels[0])

    def _on_recent_sports_selected(self, label: str) -> None:
        jdir = self._recent_jobs_map.get(label)
        if not jdir:
            return
        payload = self._load_job_folder_payload(jdir)
        if not payload:
            return
        # Se esse vídeo faz parte do lote atual, destaca a pílula correspondente; senão limpa o destaque de lote
        match_i = next((i for i, b in enumerate(self.batch_results) if Path(str(b.get("work_dir") or "")).resolve() == jdir.resolve()), -1)
        self.active_batch_idx = match_i
        self._render_batch_pills()
        self._display_sports_result_payload(payload)
        self.sports_status_label.configure(
            text=f"Histórico · {payload['duration_sec']:.1f}s · {payload['word_count']} palavras"
            + (f" · {payload['article_source']}" if payload.get("article_source") else "")
        )

    def _open_qa_audit_modal(self) -> None:
        if not (self.last_sports_dir and self.last_sports_dir.exists()):
            return
        QAAuditModal(
            self,
            job_dir=self.last_sports_dir,
            qa_report=self.last_qa_report,
            youtube_title=self.last_youtube_title,
        )

    def _on_external_qa_updated(self, job_dir: Path, new_rep: dict[str, Any]) -> None:
        # Atualiza pílula se o vídeo reauditado for o atualmente aberto
        jres = Path(job_dir).resolve()
        for b in self.batch_results:
            if b.get("work_dir") and Path(str(b["work_dir"])).resolve() == jres:
                b["qa_report"] = dict(new_rep)
        if self.last_sports_dir and self.last_sports_dir.resolve() == jres:
            self.last_qa_report = dict(new_rep)
            payload = self._load_job_folder_payload(job_dir)
            if payload:
                self._display_sports_result_payload(payload)
        self._render_batch_pills()
        self._refresh_recent_sports_dropdown(select_work_dir=job_dir)

    @staticmethod
    def _format_qa_badge(verdict: str, score: int) -> tuple[str, str]:
        v = str(verdict or "").strip().upper()
        if v == "APROVADO":
            return f"QA: Aprovado · {score}", "#34D399"
        if v == "REVISAR":
            return f"QA: Revisar · {score}", "#FBBF24"
        if v == "REPROVADO":
            return f"QA: Reprovado · {score}", "#F87171"
        return "", TEXT_MUTED

    def _finish_sports_ok(self, res: dict[str, Any], total: int) -> None:
        self._sports_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_sports_stop, False)
        suffix = f" (fila {total}/{total})" if total > 1 else ""
        if hasattr(self, "prod_batch_label"):
            self.prod_batch_label.configure(text=f"Produção concluída{suffix}!")
        self._set_sports_progress(
            1.0,
            f"Concluído{suffix} · {res['duration_sec']:.1f}s · {res['word_count']} palavras · {res.get('article_source', '')}",
        )
        # Ao concluir com sucesso, avança automaticamente para o Passo 3 (Revisar & Publicar)
        self._set_shorts_step(3)

    def _finish_sports_err(self, err: str) -> None:
        self._sports_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_sports_stop, False)
        if hasattr(self, "prod_batch_label"):
            self.prod_batch_label.configure(text="Erro na produção")
        if hasattr(self, "step1_status_label"):
            self.step1_status_label.configure(text="Erro ao buscar/gerar — veja o log no Passo 2", text_color=STATUS_ERR)
        self._set_sports_progress(0.0, "Erro na geração — clique em Ver Log")
        self._log_sports(f"ERRO: {err}")

    def _flash_copy_feedback(self, btn: ctk.CTkButton, original_text: str, feedback_text: str = "Copiado ✓") -> None:
        key = id(btn)
        prev_id = self._copy_feedback_after_ids.pop(key, None)
        if prev_id:
            try:
                self.after_cancel(prev_id)
            except Exception:
                pass
        btn.configure(text=feedback_text, text_color=STATUS_OK)

        def _restore() -> None:
            self._copy_feedback_after_ids.pop(key, None)
            try:
                btn.configure(text=original_text, text_color=BTN_TEXT)
            except Exception:
                pass

        self._copy_feedback_after_ids[key] = self.after(1500, _restore)

    def _copy_sports_title(self) -> None:
        txt = self.last_youtube_title.strip()
        if txt:
            self.clipboard_clear()
            self.clipboard_append(txt)
            self._flash_copy_feedback(self.btn_copy_sports_title, "Copiar Título")
            self._log_sports("Título YT copiado.")

    def _copy_sports_metadata(self) -> None:
        txt = (self.last_youtube_description or self.sports_caption_box.get("1.0", "end")).strip()
        if txt:
            self.clipboard_clear()
            self.clipboard_append(txt)
            self._flash_copy_feedback(self.btn_copy_sports_meta, "Copiar Descrição")
            self._log_sports("Descrição/legenda copiada.")

    def _copy_sports_comment(self) -> None:
        txt = self.last_pinned_comment.strip()
        if txt:
            self.clipboard_clear()
            self.clipboard_append(txt)
            self._flash_copy_feedback(self.btn_copy_sports_comment, "Copiar Comentário")
            self._log_sports("Comentário fixado copiado.")

    # ==================== ABA AGENDA — FILA PERSISTENTE + AUTO-UPLOAD ====================
    def _build_agenda_view(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=1)

        # Barra superior compacta (2 linhas limpas: Clube + Slots BRT/CDMX | Auto-Gerar + Modo Upload + Ações)
        top_card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        top_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top_card.grid_columnconfigure(0, weight=1)

        # Linha 1: Clube + Slots editáveis (BRT / CDMX -3h)
        row1 = ctk.CTkFrame(top_card, fg_color="transparent")
        row1.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))

        ctk.CTkLabel(
            row1, text="Clube", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left", padx=(0, 8))

        default_club = "Cruz Azul" if "Cruz Azul" in PRESET_NAMES else PRESET_NAMES[0]
        self.agenda_club_var = ctk.StringVar(value=default_club)
        self.agenda_club_menu = ctk.CTkOptionMenu(
            row1,
            values=[p for p in PRESET_NAMES if p != "Custom"],
            variable=self.agenda_club_var,
            command=lambda _v: self._load_agenda_club_controls(),
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=184,
            height=36,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.agenda_club_menu.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(
            row1, text="Slots BRT:", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED
        ).pack(side="left", padx=(0, 8))

        self.agenda_slot1_entry = ctk.CTkEntry(
            row1, width=68, height=36, fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_MAIN, border_width=1, justify="center", font=ctk.CTkFont(size=14)
        )
        self.agenda_slot1_entry.pack(side="left", padx=(0, 5))
        self.agenda_slot1_cdmx = ctk.CTkLabel(
            row1, text="(09h CDMX)", font=ctk.CTkFont(size=12), text_color=TEXT_SUB
        )
        self.agenda_slot1_cdmx.pack(side="left", padx=(0, 12))

        self.agenda_slot2_entry = ctk.CTkEntry(
            row1, width=68, height=36, fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_MAIN, border_width=1, justify="center", font=ctk.CTkFont(size=14)
        )
        self.agenda_slot2_entry.pack(side="left", padx=(0, 5))
        self.agenda_slot2_cdmx = ctk.CTkLabel(
            row1, text="(16h CDMX)", font=ctk.CTkFont(size=12), text_color=TEXT_SUB
        )
        self.agenda_slot2_cdmx.pack(side="left", padx=(0, 14))

        self.agenda_slot3_var = ctk.BooleanVar(value=False)
        self.agenda_slot3_chk = ctk.CTkCheckBox(
            row1,
            text="3º",
            variable=self.agenda_slot3_var,
            width=48,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=4,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            border_color=BTN_BORDER,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_agenda_settings,
        )
        self.agenda_slot3_chk.pack(side="left", padx=(0, 5))

        self.agenda_slot3_entry = ctk.CTkEntry(
            row1, width=68, height=36, fg_color=BG_INPUT, border_color=BORDER_INPUT, text_color=TEXT_MAIN, border_width=1, justify="center", font=ctk.CTkFont(size=14)
        )
        self.agenda_slot3_entry.pack(side="left", padx=(0, 5))
        self.agenda_slot3_cdmx = ctk.CTkLabel(
            row1, text="(18h30 CDMX)", font=ctk.CTkFont(size=12), text_color=TEXT_SUB
        )
        self.agenda_slot3_cdmx.pack(side="left", padx=(0, 10))

        self.btn_save_slots = ctk.CTkButton(
            row1,
            text="Salvar Slots",
            width=112,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_agenda_settings,
        )
        self.btn_save_slots.pack(side="right")

        ctk.CTkFrame(top_card, height=1, fg_color=BORDER).grid(row=1, column=0, sticky="ew", padx=16)

        # Linha 2: Toggle Auto-Gerar + Modo de Upload + Conectar YT + Parar + Gerar Próximo Slot
        row2 = ctk.CTkFrame(top_card, fg_color="transparent")
        row2.grid(row=2, column=0, sticky="ew", padx=16, pady=(10, 12))

        self.agenda_autogen_var = ctk.BooleanVar(value=False)
        self.agenda_autogen_switch = ctk.CTkSwitch(
            row2,
            text="Auto-Gerar (-45 min)",
            variable=self.agenda_autogen_var,
            progress_color=ACCENT,
            button_color=TEXT_MAIN,
            fg_color=BG_INPUT,
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MAIN,
            command=self._save_agenda_settings,
        )
        self.agenda_autogen_switch.pack(side="left", padx=(0, 18))

        ctk.CTkLabel(
            row2, text="Upload:", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED
        ).pack(side="left", padx=(0, 8))

        self.agenda_upload_mode_var = ctk.StringVar(value=UPLOAD_MODES[0])
        self.agenda_upload_mode_menu = ctk.CTkOptionMenu(
            row2,
            values=list(UPLOAD_MODES),
            variable=self.agenda_upload_mode_var,
            command=lambda _v: self._save_agenda_settings(),
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=206,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.agenda_upload_mode_menu.pack(side="left")

        self.btn_agenda_gen_next = ctk.CTkButton(
            row2,
            text="Gerar Próximo Slot",
            width=176,
            height=38,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._on_agenda_generate_next,
        )
        self.btn_agenda_gen_next.pack(side="right")

        self.btn_agenda_stop = ctk.CTkButton(
            row2,
            text="Parar",
            width=96,
            height=38,
            corner_radius=8,
            border_width=1,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_agenda_stop,
        )
        _apply_stop_btn_state(self.btn_agenda_stop, False)
        self.btn_agenda_stop.pack(side="right", padx=(0, 8))

        self.btn_agenda_connect_yt = ctk.CTkButton(
            row2,
            text="Conectar YT",
            width=124,
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_agenda_connect_yt,
        )
        self.btn_agenda_connect_yt.pack(side="right", padx=(0, 8))

        # Card principal da Fila Persistente SQLite
        list_card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        list_card.grid(row=1, column=0, sticky="nsew")
        list_card.grid_columnconfigure(0, weight=1)
        list_card.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(list_card, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        head.grid_columnconfigure(0, weight=1)

        self.agenda_status_label = ctk.CTkLabel(
            head,
            text="Fila da Agenda · Modo Manual",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_MAIN,
            anchor="w",
        )
        self.agenda_status_label.grid(row=0, column=0, sticky="w")

        head_btns = ctk.CTkFrame(head, fg_color="transparent")
        head_btns.grid(row=0, column=1, sticky="e")

        self.btn_agenda_clean_past = ctk.CTkButton(
            head_btns,
            text="Limpar Passados",
            width=136,
            height=34,
            corner_radius=7,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_agenda_clean_past,
        )
        self.btn_agenda_clean_past.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            head_btns,
            text="Atualizar Fila",
            width=122,
            height=34,
            corner_radius=7,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._refresh_agenda_queue,
        ).pack(side="left")

        self.agenda_queue_scroll = ctk.CTkScrollableFrame(
            list_card,
            fg_color=BG_PREVIEW,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_PREVIEW,
        )
        self.agenda_queue_scroll.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.agenda_queue_scroll.grid_columnconfigure(0, weight=1)

    def _log_agenda(self, msg: str) -> None:
        self._log_sports(msg)
        if hasattr(self, "agenda_status_label"):
            short = msg if len(msg) <= 95 else (msg[:94] + "…")
            self.agenda_status_label.configure(text=short, text_color=TEXT_MUTED)

    def _update_cdmx_slot_labels(self) -> None:
        s1 = normalize_hhmm(self.agenda_slot1_entry.get(), "12:00")
        s2 = normalize_hhmm(self.agenda_slot2_entry.get(), "19:00")
        s3 = normalize_hhmm(self.agenda_slot3_entry.get(), "21:30")
        self.agenda_slot1_cdmx.configure(text=f"({hhmm_brt_to_cdmx(s1)} CDMX)")
        self.agenda_slot2_cdmx.configure(text=f"({hhmm_brt_to_cdmx(s2)} CDMX)")
        self.agenda_slot3_cdmx.configure(text=f"({hhmm_brt_to_cdmx(s3)} CDMX)")

    def _load_agenda_club_controls(self) -> None:
        club = self.agenda_club_var.get()
        st = self.scheduler_store.get_club_settings(club)
        self.agenda_slot1_entry.delete(0, "end")
        self.agenda_slot1_entry.insert(0, st["slot1_brt"])
        self.agenda_slot2_entry.delete(0, "end")
        self.agenda_slot2_entry.insert(0, st["slot2_brt"])
        self.agenda_slot3_entry.delete(0, "end")
        self.agenda_slot3_entry.insert(0, st["slot3_brt"])
        self.agenda_slot3_var.set(bool(st["slot3_enabled"]))
        self.agenda_autogen_var.set(bool(st["auto_generate"]))
        self.agenda_upload_mode_var.set(str(st["upload_mode"]))
        self._update_cdmx_slot_labels()
        self.scheduler_store.ensure_upcoming_slots(club, days_ahead=2)
        self._refresh_agenda_queue()

    def _save_agenda_settings(self) -> None:
        club = self.agenda_club_var.get()
        st = self.scheduler_store.save_club_settings(
            club,
            slot1_brt=self.agenda_slot1_entry.get(),
            slot2_brt=self.agenda_slot2_entry.get(),
            slot3_brt=self.agenda_slot3_entry.get(),
            slot3_enabled=self.agenda_slot3_var.get(),
            auto_generate=self.agenda_autogen_var.get(),
            upload_mode=self.agenda_upload_mode_var.get(),
        )
        self.agenda_slot1_entry.delete(0, "end")
        self.agenda_slot1_entry.insert(0, st["slot1_brt"])
        self.agenda_slot2_entry.delete(0, "end")
        self.agenda_slot2_entry.insert(0, st["slot2_brt"])
        self.agenda_slot3_entry.delete(0, "end")
        self.agenda_slot3_entry.insert(0, st["slot3_brt"])
        self._update_cdmx_slot_labels()
        self.scheduler_store.ensure_upcoming_slots(club, days_ahead=2)
        self._refresh_agenda_queue()
        self._log_agenda(f"Agenda salva ({club}: {', '.join(self.scheduler_store.get_active_slots_hhmm(club))} BRT · {st['upload_mode']}).")

    def _on_agenda_connect_yt(self) -> None:
        club = self.agenda_club_var.get()
        club_slug = club_preset_to_slug(club)
        ok, detail = check_playwright_ready()
        if not ok:
            self._log_agenda(detail)
            return
        self._log_agenda(f"Abrindo Chrome dedicado (yt_{club_slug}) em studio.youtube.com para login único...")

        def _worker() -> None:
            res = connect_youtube_account(
                club_slug=club_slug,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_agenda(msg)),
            )
            if res.get("ok"):
                self.after(0, lambda: self._log_agenda(f"Sessão YouTube Studio salva para {club} (yt_{club_slug})."))
            else:
                err = str(res.get("error") or "Erro ao conectar conta YT.")
                self.after(0, lambda e=err: self._log_agenda(f"Erro Conectar YT: {e}"))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-ConnectYT").start()

    def _on_agenda_generate_next(self) -> None:
        club = self.agenda_club_var.get()
        self._save_agenda_settings()
        item = self.scheduler_service.trigger_generate_next_slot_async(club)
        _apply_stop_btn_state(self.btn_agenda_stop, True)
        self._log_agenda(f"Geração sob demanda iniciada: {club} · slot {item.get('scheduled_for_brt', '')} BRT.")

    def _on_agenda_stop(self) -> None:
        if not self.scheduler_service.is_generating():
            _apply_stop_btn_state(self.btn_agenda_stop, False)
            return
        _apply_stop_btn_state(self.btn_agenda_stop, False, stopping=True)
        self._log_agenda("Interrompendo geração da Agenda...")
        threading.Thread(
            target=self.scheduler_service.cancel_active_generation,
            daemon=True,
            name="FabricaTK-CancelAgenda",
        ).start()

    def _on_agenda_upload_now(self, item_id: int) -> None:
        mode = self.agenda_upload_mode_var.get()
        if mode == "Manual":
            mode = "Playwright Programar"
        self._log_agenda(f"Iniciando upload Playwright ({mode}) do item #{item_id}...")
        self.scheduler_service.trigger_upload_item_async(item_id, mode_override=mode)

    def _copy_agenda_item_metadata(self, item: dict[str, Any], btn: ctk.CTkButton) -> None:
        parts = []
        if item.get("youtube_title"):
            parts.append(f"TÍTULO:\n{item['youtube_title']}")
        if item.get("youtube_description"):
            parts.append(f"DESCRIÇÃO:\n{item['youtube_description']}")
        if item.get("pinned_comment"):
            parts.append(f"COMENTÁRIO FIXADO:\n{item['pinned_comment']}")
        txt = "\n\n".join(parts).strip()
        if txt:
            self.clipboard_clear()
            self.clipboard_append(txt)
            self._flash_copy_feedback(btn, "Copiar Metadados")
            self._log_agenda(f"Metadados do item #{item['id']} copiados.")

    def _on_agenda_clean_past(self) -> None:
        club = self.agenda_club_var.get()
        res = self.scheduler_store.sync_and_clean_past_slots(club, tolerance_minutes=0)
        self.scheduler_store.ensure_upcoming_slots(club, days_ahead=2)
        self._refresh_agenda_queue(skip_sync=True)
        n_exp = int(res.get("expired") or 0)
        n_lnk = int(res.get("linked") or 0)
        self._log_agenda(
            f"✔ Limpeza concluída ({club}): {n_exp} slot(s) passado(s) arquivado(s) · {n_lnk} vinculado(s) a vídeos manuais."
        )

    def _refresh_agenda_queue(self, skip_sync: bool = False) -> None:
        if not hasattr(self, "agenda_queue_scroll"):
            return
        for child in self.agenda_queue_scroll.winfo_children():
            child.destroy()

        club = self.agenda_club_var.get()
        if not skip_sync:
            try:
                self.scheduler_store.sync_and_clean_past_slots(club, tolerance_minutes=30)
                self.scheduler_store.ensure_upcoming_slots(club, days_ahead=2)
            except Exception:
                pass
        items = self.scheduler_store.list_items(club_profile=club, limit=30)

        status_styles: dict[str, tuple[str, str]] = {
            "agendado_geracao": ("Agendado", "#9CA3AF"),
            "gerando": ("Gerando...", "#60A5FA"),
            "pronto": ("Pronto", "#34D399"),
            "gerado_manual": ("Gerado Manual", "#34D399"),
            "enviando": ("Enviando...", "#FBBF24"),
            "programado_yt": ("Programado YT", "#10B981"),
            "publicado": ("Publicado", "#2DD4BF"),
            "erro_manual": ("Erro Manual", "#F87171"),
        }

        if not items:
            if hasattr(self, "btn_agenda_stop"):
                _apply_stop_btn_state(self.btn_agenda_stop, self.scheduler_service.is_generating())
            ctk.CTkLabel(
                self.agenda_queue_scroll,
                text="Nenhum slot na fila. Clique em Salvar Slots ou Gerar Próximo Slot.",
                font=ctk.CTkFont(size=14),
                text_color=TEXT_DIM,
            ).grid(row=0, column=0, padx=16, pady=36)
            return

        any_generating = self.scheduler_service.is_generating() or any(
            str(it.get("status") or "") == "gerando" for it in items
        )
        if hasattr(self, "btn_agenda_stop"):
            _apply_stop_btn_state(self.btn_agenda_stop, any_generating)

        is_auto_gen = bool(self.agenda_autogen_var.get())

        for idx, it in enumerate(items):
            row = ctk.CTkFrame(
                self.agenda_queue_scroll,
                fg_color=BG_ROW,
                corner_radius=8,
                border_width=1,
                border_color=BORDER_INPUT,
                height=56,
            )
            row.grid(row=idx, column=0, sticky="ew", padx=6, pady=5)
            row.grid_propagate(False)
            row.grid_columnconfigure(2, weight=1)
            row.grid_rowconfigure(0, weight=1)

            st_key = str(it.get("status") or "agendado_geracao")
            st_label, st_color = status_styles.get(st_key, (st_key, TEXT_MUTED))

            # Col 0: Status discreto colorido
            ctk.CTkLabel(
                row,
                text=f"● {st_label}",
                width=126,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=st_color,
                anchor="w",
            ).grid(row=0, column=0, padx=(14, 10), pady=10, sticky="w")

            # Col 1: Horário BRT / CDMX
            brt_s = str(it.get("scheduled_for_brt") or "")
            cdmx_s = str(it.get("scheduled_for_cdmx") or "")
            date_part = f"{brt_s[8:10]}/{brt_s[5:7]}" if len(brt_s) >= 10 else ""
            brt_hm = brt_s[11:16] if len(brt_s) >= 16 else brt_s
            cdmx_hm = cdmx_s[11:16] if len(cdmx_s) >= 16 else cdmx_s
            ctk.CTkLabel(
                row,
                text=f"{date_part}  {brt_hm} BRT / {cdmx_hm} CDMX",
                width=226,
                font=ctk.CTkFont(size=13),
                text_color=TEXT_MUTED,
                anchor="w",
            ).grid(row=0, column=1, padx=(0, 12), pady=10, sticky="w")

            # Col 2: Título do vídeo (ou erro / aguardando)
            yt_t = str(it.get("youtube_title") or "").strip()
            err_t = str(it.get("error_msg") or "").strip()
            if yt_t:
                title_disp = (yt_t[:72] + "…") if len(yt_t) > 74 else yt_t
                t_color = TEXT_MAIN
            elif err_t:
                title_disp = (f"Erro: {err_t[:64]}…") if len(err_t) > 64 else f"Erro: {err_t}"
                t_color = "#F87171"
            elif is_auto_gen:
                title_disp = "Aguardando geração automática (~45 min antes)"
                t_color = TEXT_SUB
            else:
                title_disp = "Slot manual · pronto para gerar"
                t_color = TEXT_SUB

            ctk.CTkLabel(
                row,
                text=title_disp,
                font=ctk.CTkFont(size=14, weight="bold" if yt_t else "normal"),
                text_color=t_color,
                anchor="w",
            ).grid(row=0, column=2, padx=(0, 10), pady=10, sticky="ew")

            # Col 3: Selo QA discreto em pílula de alto contraste (quando houver revisão QA)
            qa_txt, qa_col = self._format_qa_badge(str(it.get("qa_status") or ""), int(it.get("qa_score") or 0))
            if qa_txt:
                v_up = str(it.get("qa_status") or "").upper()
                bg_pill = "#122B24" if v_up == "APROVADO" else ("#2E2514" if v_up == "REVISAR" else "#2F191C")
                pill = ctk.CTkFrame(row, fg_color=bg_pill, corner_radius=6, border_width=1, border_color=qa_col)
                pill.grid(row=0, column=3, padx=(0, 10), pady=10, sticky="e")
                ctk.CTkLabel(
                    pill,
                    text=qa_txt,
                    font=ctk.CTkFont(size=12, weight="bold"),
                    text_color=qa_col,
                    anchor="center",
                ).pack(padx=8, pady=2)

            # Col 4: Ações rápidas (Assistir, Subir Agora, Copiar Metadados, Abrir Pasta)
            acts = ctk.CTkFrame(row, fg_color="transparent")
            acts.grid(row=0, column=4, padx=(0, 12), pady=10, sticky="e")

            vp_str = str(it.get("video_path") or "").strip()
            has_video = bool(vp_str and Path(vp_str).exists())
            has_meta = bool(yt_t or it.get("youtube_description"))
            can_upload = has_video and st_key in ("pronto", "erro_manual", "programado_yt")

            btn_watch = ctk.CTkButton(
                acts,
                text="Assistir",
                width=78,
                height=34,
                corner_radius=7,
                border_width=1,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda p=vp_str: self._open_file(Path(p)),
            )
            _apply_secondary_btn_state(btn_watch, has_video)
            btn_watch.grid(row=0, column=0, padx=(0, 6))

            btn_up = ctk.CTkButton(
                acts,
                text="Subir Agora",
                width=98,
                height=34,
                corner_radius=7,
                border_width=1,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda iid=int(it["id"]): self._on_agenda_upload_now(iid),
            )
            _apply_secondary_btn_state(btn_up, can_upload)
            btn_up.grid(row=0, column=1, padx=(0, 6))

            btn_cp = ctk.CTkButton(
                acts,
                text="Copiar Metadados",
                width=136,
                height=34,
                corner_radius=7,
                border_width=1,
                font=ctk.CTkFont(size=12, weight="bold"),
            )
            btn_cp.configure(command=lambda item_d=dict(it), b=btn_cp: self._copy_agenda_item_metadata(item_d, b))
            _apply_secondary_btn_state(btn_cp, has_meta)
            btn_cp.grid(row=0, column=2, padx=(0, 6))

            folder_target = Path(vp_str).parent if has_video else SPORTS_OUTPUT_ROOT
            ctk.CTkButton(
                acts,
                text="Abrir Pasta",
                width=96,
                height=34,
                corner_radius=7,
                fg_color=BTN_NEUTRAL,
                hover_color=BTN_NEUTRAL_HOVER,
                border_width=1,
                border_color=BTN_BORDER,
                text_color=BTN_TEXT,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda f=folder_target: self._open_folder(f),
            ).grid(row=0, column=3)

    # ==================== ABA MÉTRICAS — PERFORMANCE, ESTUDO EDITORIAL & MONETIZAÇÃO ====================
    def _build_metrics_view(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=0)
        parent.grid_rowconfigure(2, weight=0)
        parent.grid_rowconfigure(3, weight=1)

        # 1. Topo em 2 faixas limpas: (1) Canal + ações principais; (2) Seletor YouTube/TikTok/Consolidado + Importar CSV TikTok
        top = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        top.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(10, 6))

        ctk.CTkLabel(bar, text="Canal", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN).pack(
            side="left", padx=(0, 8)
        )
        self.metrics_channel_var = ctk.StringVar(value="(Nenhum canal)")
        self.metrics_channel_menu = ctk.CTkOptionMenu(
            bar,
            values=["(Nenhum canal)"],
            variable=self.metrics_channel_var,
            command=lambda _v: self._render_metrics_dashboard(),
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=330,
            height=36,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.metrics_channel_menu.pack(side="left", padx=(0, 8))

        self.btn_metrics_add_ch = ctk.CTkButton(
            bar,
            text="+ Canal",
            width=84,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: ChannelConfigModal(self, edit_channel=None),
        )
        self.btn_metrics_add_ch.pack(side="left", padx=(0, 8))

        self.btn_metrics_rpm = ctk.CTkButton(
            bar,
            text="RPM / BRL",
            width=96,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_metrics_edit_rpm,
        )
        self.btn_metrics_rpm.pack(side="left", padx=(0, 8))

        self.btn_metrics_refresh = ctk.CTkButton(
            bar,
            text="Atualizar Métricas",
            width=156,
            height=36,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_metrics_refresh,
        )
        self.btn_metrics_refresh.pack(side="right")

        self.btn_metrics_ai = ctk.CTkButton(
            bar,
            text="Analisar (IA)",
            width=120,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_metrics_analyze_ai,
        )
        self.btn_metrics_ai.pack(side="right", padx=(0, 8))

        # Faixa 2: Seletor discreto de fonte (YouTube | TikTok | Consolidado) + Importar CSV TikTok
        bar2 = ctk.CTkFrame(top, fg_color="transparent")
        bar2.pack(fill="x", padx=16, pady=(0, 10))

        ctk.CTkLabel(bar2, text="Fonte", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED).pack(
            side="left", padx=(0, 8)
        )
        self.metrics_source_var = ctk.StringVar(value="YouTube")
        self.metrics_source_seg = ctk.CTkSegmentedButton(
            bar2,
            values=list(METRICS_SOURCES),
            variable=self.metrics_source_var,
            command=lambda _v: self._render_metrics_dashboard(),
            height=34,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            unselected_color=BG_INPUT,
            unselected_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.metrics_source_seg.pack(side="left", padx=(0, 12))

        self.btn_metrics_import_tt = ctk.CTkButton(
            bar2,
            text="Importar CSV TikTok",
            width=164,
            height=34,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_metrics_import_tiktok_csv,
        )
        self.btn_metrics_import_tt.pack(side="left", padx=(0, 8))

        if has_yt_analytics_oauth_secret():
            self.btn_metrics_oauth = ctk.CTkButton(
                bar2,
                text="Conectar Analytics",
                width=148,
                height=34,
                corner_radius=8,
                fg_color=BTN_NEUTRAL,
                hover_color=BTN_NEUTRAL_HOVER,
                border_width=1,
                border_color=BTN_BORDER,
                text_color=STATUS_OK,
                font=ctk.CTkFont(size=13, weight="bold"),
                command=self._on_metrics_connect_oauth,
            )
            self.btn_metrics_oauth.pack(side="left", padx=(0, 8))

        # 2. 4 Cards KPI de alto impacto (28-30px bold) em 1 linha equilibrada
        kpi_row = ctk.CTkFrame(parent, fg_color="transparent")
        kpi_row.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        for col in range(4):
            kpi_row.grid_columnconfigure(col, weight=1, uniform="metrics_kpi")

        def _make_kpi_card(col: int, title: str, has_bar: bool = False) -> dict[str, Any]:
            pad = (0, 10) if col < 3 else (0, 0)
            c = ctk.CTkFrame(kpi_row, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
            c.grid(row=0, column=col, sticky="nsew", padx=pad)
            c.grid_columnconfigure(0, weight=1)
            lbl_t = ctk.CTkLabel(c, text=title, font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MUTED, anchor="w")
            lbl_t.grid(row=0, column=0, sticky="w", padx=14, pady=(12, 4))
            lbl_v = ctk.CTkLabel(c, text="—", font=ctk.CTkFont(size=29, weight="bold"), text_color=TEXT_MAIN, anchor="w")
            lbl_v.grid(row=1, column=0, sticky="w", padx=14, pady=(0, 6))
            bar_w = None
            if has_bar:
                bar_w = ctk.CTkProgressBar(c, height=6, fg_color=BG_INPUT, progress_color=ACCENT, corner_radius=3)
                bar_w.set(0.0)
                bar_w.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 7))
            lbl_s = ctk.CTkLabel(c, text="", font=ctk.CTkFont(size=12), text_color=TEXT_SUB, anchor="w")
            lbl_s.grid(row=3 if has_bar else 2, column=0, sticky="w", padx=14, pady=(0, 12))
            return {"title": lbl_t, "value": lbl_v, "bar": bar_w, "sub": lbl_s}

        self.kpi_subs = _make_kpi_card(0, "Inscritos · Meta 1.000", has_bar=True)
        self.kpi_views90 = _make_kpi_card(1, "Views Shorts (90d) · Meta 10M", has_bar=True)
        self.kpi_eng = _make_kpi_card(2, "Engajamento Médio", has_bar=False)
        self.kpi_money = _make_kpi_card(3, "Projeção se Monetizado (90d)", has_bar=False)

        # 3. Painel discreto de diagnóstico IA (oculto até o usuário clicar em Analisar (IA))
        self.metrics_ai_card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        self.metrics_ai_card.grid_columnconfigure(0, weight=1)
        ai_head = ctk.CTkFrame(self.metrics_ai_card, fg_color="transparent")
        ai_head.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        ai_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            ai_head, text="Diagnóstico Editorial (IA)", font=ctk.CTkFont(size=14, weight="bold"), text_color=STATUS_OK, anchor="w"
        ).grid(row=0, column=0, sticky="w")
        ctk.CTkButton(
            ai_head,
            text="Fechar",
            width=74,
            height=28,
            corner_radius=6,
            fg_color="transparent",
            hover_color=BTN_NEUTRAL,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self.metrics_ai_card.grid_forget(),
        ).grid(row=0, column=1, sticky="e")

        self.metrics_ai_box = ctk.CTkTextbox(
            self.metrics_ai_card,
            height=196,
            fg_color="transparent",
            border_width=0,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=14),
            wrap="word",
        )
        self.metrics_ai_box.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        self.metrics_ai_box.configure(state="disabled")

        # 4. Tabela ordenável de vídeos (coluna Vídeo ocupa toda a largura real disponível)
        table_card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        table_card.grid(row=3, column=0, sticky="nsew")
        table_card.grid_columnconfigure(0, weight=1)
        table_card.grid_rowconfigure(2, weight=1)

        t_head = ctk.CTkFrame(table_card, fg_color="transparent")
        t_head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        t_head.grid_columnconfigure(0, weight=1)

        self.metrics_status_label = ctk.CTkLabel(
            t_head,
            text="Adicione um canal (ex.: @lanoriaencorto) e clique em Atualizar Métricas.",
            font=ctk.CTkFont(size=13),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.metrics_status_label.grid(row=0, column=0, sticky="w")

        self.metrics_sort_var = ctk.StringVar(value="Data")
        ctk.CTkSegmentedButton(
            t_head,
            values=["Data", "Views", "Comentários", "Engajamento %"],
            variable=self.metrics_sort_var,
            command=lambda _v: self._render_metrics_table(),
            height=34,
            fg_color=BG_INPUT,
            selected_color=BTN_NEUTRAL_HOVER,
            selected_hover_color=BTN_NEUTRAL_HOVER,
            unselected_color=BG_INPUT,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=1, sticky="e")

        # Cabeçalho fixo das colunas
        col_hdr = ctk.CTkFrame(table_card, fg_color=BG_INPUT, corner_radius=7, height=38)
        col_hdr.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 6))
        col_hdr.grid_propagate(False)
        col_hdr.grid_columnconfigure(0, weight=1)
        col_hdr.grid_rowconfigure(0, weight=1)
        hdr_specs = [
            (0, "Vídeo", 0, "w"),
            (1, "Espelho", 74, "center"),
            (2, "Views", 76, "e"),
            (3, "24h", 64, "e"),
            (4, "Curt.", 62, "e"),
            (5, "Coment.", 72, "e"),
            (6, "Eng.%", 64, "e"),
            (7, "C/1k", 58, "e"),
            (8, "QA", 44, "e"),
            (9, "Idade", 54, "e"),
        ]
        self.metrics_col7_hdr = None
        for c_idx, c_lbl, c_w, anc in hdr_specs:
            lbl_kw: dict[str, Any] = {
                "text": c_lbl,
                "font": ctk.CTkFont(size=13, weight="bold"),
                "text_color": TEXT_MUTED,
                "anchor": anc,
            }
            if c_w:
                lbl_kw["width"] = c_w
            h_lbl = ctk.CTkLabel(col_hdr, **lbl_kw)
            h_lbl.grid(
                row=0,
                column=c_idx,
                sticky="ew" if c_idx == 0 else ("n" if anc == "center" else "e"),
                padx=(14, 8) if c_idx == 0 else (0, 8),
                pady=6,
            )
            if c_idx == 7:
                self.metrics_col7_hdr = h_lbl

        self.metrics_table_scroll = ctk.CTkScrollableFrame(
            table_card, fg_color=BG_PREVIEW, corner_radius=8, border_width=1, border_color=BORDER_PREVIEW
        )
        self.metrics_table_scroll.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.metrics_table_scroll.grid_columnconfigure(0, weight=1)
        self.metrics_table_scroll.bind("<Configure>", self._on_metrics_table_resize)

    def _on_metrics_table_resize(self, _event: Any = None) -> None:
        if not (self._metrics_last_summary or {}).get("videos"):
            return
        if self._metrics_table_after_id:
            try:
                self.after_cancel(self._metrics_table_after_id)
            except Exception:
                pass
        self._metrics_table_after_id = self.after(140, self._render_metrics_table)

    def _log_metrics(self, msg: str) -> None:
        self._log_sports(msg)
        if hasattr(self, "metrics_status_label"):
            short = msg if len(msg) <= 95 else (msg[:94] + "…")
            self.metrics_status_label.configure(text=short, text_color=TEXT_MUTED)

    def _selected_metrics_channel_id(self) -> str:
        return self._metrics_channel_map.get(self.metrics_channel_var.get(), "")

    def _reload_metrics_channel_dropdown(self, select_channel_id: str | None = None) -> None:
        channels = self.analytics_store.list_channels()
        self._metrics_channel_map = {}
        labels: list[str] = []
        selected_label = "(Nenhum canal)"
        for ch in channels:
            h = str(ch.get("handle") or "").strip()
            t = str(ch.get("title") or ch["channel_id"]).strip()
            lbl = f"{h} · {t}" if (h and h.lower() != t.lower()) else (h or t)
            lbl = lbl[:48]
            self._metrics_channel_map[lbl] = str(ch["channel_id"])
            labels.append(lbl)
            if select_channel_id and ch["channel_id"] == select_channel_id:
                selected_label = lbl
        if not labels:
            labels = ["(Nenhum canal)"]
        else:
            if selected_label == "(Nenhum canal)":
                cur = self.metrics_channel_var.get()
                selected_label = cur if cur in self._metrics_channel_map else labels[0]
        self.metrics_channel_menu.configure(values=labels)
        self.metrics_channel_var.set(selected_label)
        self._render_metrics_dashboard()

    def _on_metrics_edit_rpm(self) -> None:
        cid = self._selected_metrics_channel_id()
        ch = self.analytics_store.get_channel(cid) if cid else None
        if not ch:
            ChannelConfigModal(self, edit_channel=None)
        else:
            ChannelConfigModal(self, edit_channel=ch)

    def _on_metrics_connect_oauth(self) -> None:
        cid = self._selected_metrics_channel_id()
        if not cid:
            self._log_metrics("Cadastre um canal primeiro antes de conectar o YouTube Analytics OAuth.")
            return
        self._log_metrics("Abrindo navegador para autorização OAuth somente-leitura do YouTube Analytics...")

        def _worker() -> None:
            res = connect_yt_analytics_oauth(cid, log_cb=lambda m: self.after(0, lambda msg=m: self._log_metrics(msg)))
            if res.get("ok"):
                self.after(0, self._on_metrics_refresh)
            else:
                self.after(0, lambda e=str(res.get("error") or ""): self._log_metrics(f"Analytics OAuth: {e}"))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-YTAnalyticsOAuth").start()

    def _on_metrics_refresh(self) -> None:
        cid = self._selected_metrics_channel_id()
        if not cid:
            ChannelConfigModal(self, edit_channel=None)
            return
        api_key = load_youtube_api_key()
        if not api_key:
            self._log_metrics("Configure a YouTube Data API Key em Configurações para atualizar métricas.")
            return
        self.btn_metrics_refresh.configure(state="disabled", text="Atualizando...")

        def _worker() -> None:
            try:
                refresh_channel_metrics(
                    self.analytics_store,
                    cid,
                    api_key=api_key,
                    log_cb=lambda m: self.after(0, lambda msg=m: self._log_metrics(msg)),
                )
                self.after(0, self._finish_metrics_refresh_ok)
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_metrics_refresh_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-RefreshMetrics").start()

    def _finish_metrics_refresh_ok(self) -> None:
        self.btn_metrics_refresh.configure(state="normal", text="Atualizar Métricas")
        self._render_metrics_dashboard()

    def _finish_metrics_refresh_err(self, err: str) -> None:
        self.btn_metrics_refresh.configure(state="normal", text="Atualizar Métricas")
        self._log_metrics(f"Erro ao atualizar métricas: {err}")

    def _on_metrics_import_tiktok_csv(self) -> None:
        cid = self._selected_metrics_channel_id()
        if not cid:
            self._log_metrics("Cadastre/selecione um canal antes de importar o CSV do TikTok Studio.")
            ChannelConfigModal(self, edit_channel=None)
            return
        csv_file = filedialog.askopenfilename(
            title="Selecionar CSV exportado do TikTok Studio",
            filetypes=[("Arquivos CSV", "*.csv"), ("Todos os arquivos", "*.*")],
        )
        if not csv_file:
            return
        self.btn_metrics_import_tt.configure(state="disabled", text="Importando...")
        self._log_metrics(f"Importando CSV do TikTok Studio ({Path(csv_file).name})...")

        def _worker() -> None:
            try:
                res = import_tiktok_studio_csv(
                    self.analytics_store,
                    cid,
                    csv_file,
                    log_cb=lambda m: self.after(0, lambda msg=m: self._log_metrics(msg)),
                    queue_store=self.scheduler_store,
                )
                self.after(0, lambda r=res: self._finish_tiktok_csv_ok(r))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_tiktok_csv_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-ImportTikTokCSV").start()

    def _finish_tiktok_csv_ok(self, res: dict[str, Any]) -> None:
        self.btn_metrics_import_tt.configure(state="normal", text="Importar CSV TikTok")
        n_imp = int(res.get("imported_count") or 0)
        n_mat = int(res.get("matched_jobs_count") or 0)
        if self.metrics_source_var.get() == "YouTube":
            self.metrics_source_var.set("Consolidado")
        self._render_metrics_dashboard()
        self.metrics_status_label.configure(
            text=f"✔ CSV TikTok importado: {n_imp} vídeo(s) ({n_mat} vinculados a jobs) · Visão {self.metrics_source_var.get()}",
            text_color=STATUS_OK,
        )

    def _finish_tiktok_csv_err(self, err: str) -> None:
        self.btn_metrics_import_tt.configure(state="normal", text="Importar CSV TikTok")
        self._log_metrics(f"Erro no CSV TikTok: {err}")
        self.metrics_status_label.configure(text=f"Erro no CSV TikTok: {err[:100]}", text_color=STATUS_ERR)

    def _on_metrics_analyze_ai(self) -> None:
        summary = self._metrics_last_summary
        if not summary or not summary.get("videos"):
            self._log_metrics("Sincronize um canal com vídeos antes de rodar a análise por IA.")
            return
        self.btn_metrics_ai.configure(state="disabled", text="Analisando...")
        self._log_metrics("Analisando desempenho editorial com Gemini Flash...")

        def _worker() -> None:
            try:
                diag = analyze_channel_performance_ai(summary, config=self.global_cfg)
                self.after(0, lambda d=diag: self._show_metrics_ai_result(d))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._show_metrics_ai_result(f"• Erro na análise IA: {e}"))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-MetricsAI").start()

    def _scroll_metrics_ai_to_top(self) -> None:
        try:
            self.metrics_ai_box.see("1.0")
            inner_tb = getattr(self.metrics_ai_box, "_textbox", None)
            if inner_tb is not None:
                inner_tb.yview_moveto(0.0)
        except Exception:
            pass

    def _show_metrics_ai_result(self, text: str) -> None:
        self.btn_metrics_ai.configure(state="normal", text="Analisar (IA)")
        clean_txt = str(text or "").strip()

        # Calcula altura confortável conforme linhas reais + resolução da janela (sem esmagar a tabela abaixo)
        try:
            dpi_scale = max(1.0, float(self._get_window_scaling()))
            win_w = max(900, int(self.winfo_width() / dpi_scale))
            win_h = max(560, int(self.winfo_height() / dpi_scale))
        except Exception:
            win_w, win_h = 1400, 820
        chars_per_line = max(72, int((win_w - 110) / 7.8))
        est_lines = 0
        for para in clean_txt.splitlines():
            p_len = len(para.strip())
            est_lines += max(1, (p_len + chars_per_line - 1) // chars_per_line) if p_len else 1
        max_h = 175 if win_h >= 720 else 140
        min_h = 150 if win_h >= 720 else 128
        target_h = max(min_h, min(max_h, est_lines * 24 + 26))

        self.metrics_ai_box.configure(state="normal", height=target_h)
        self.metrics_ai_box.delete("1.0", "end")
        self.metrics_ai_box.insert("1.0", clean_txt)
        self._scroll_metrics_ai_to_top()
        self.metrics_ai_box.configure(state="disabled")
        self.metrics_ai_card.grid(row=2, column=0, sticky="ew", pady=(0, 10))
        self.after(30, self._scroll_metrics_ai_to_top)
        self._log_metrics("Diagnóstico editorial gerado com sucesso.")

    def _render_metrics_dashboard(self) -> None:
        if not hasattr(self, "kpi_subs"):
            return
        cid = self._selected_metrics_channel_id()
        if not cid:
            self._metrics_last_summary = {}
            self.kpi_subs["value"].configure(text="—")
            self.kpi_subs["bar"].set(0.0)
            self.kpi_subs["sub"].configure(text="Clique em + Canal para começar")
            self.kpi_views90["value"].configure(text="—")
            self.kpi_views90["bar"].set(0.0)
            self.kpi_views90["sub"].configure(text="Meta AdSense Shorts: 10M em 90d")
            self.kpi_eng["value"].configure(text="—")
            self.kpi_eng["sub"].configure(text="Curtidas + comentários / views")
            self.kpi_money["value"].configure(text="—")
            self.kpi_money["sub"].configure(text="RPM configurável por canal")
            self._render_metrics_table()
            return

        src_mode = self.metrics_source_var.get() if hasattr(self, "metrics_source_var") else "YouTube"
        s = build_channel_dashboard_summary(self.analytics_store, cid, source=src_mode)
        self._metrics_last_summary = s
        if not s:
            return

        if getattr(self, "metrics_col7_hdr", None) is not None:
            self.metrics_col7_hdr.configure(text="T.Méd" if src_mode == "TikTok" else "C/1k")

        if src_mode == "TikTok":
            tt_cnt = int(s.get("tiktok_videos_count") or 0)
            mir_cnt = int(s.get("mirrored_count") or 0)
            sch_cnt = int(s.get("scheduled_tt_count") or 0)
            yt_tot = max(1, int(s.get("shorts_90d_count") or len(s.get("videos") or []) or 1))
            self.kpi_subs["title"].configure(text="Vídeos TikTok · Espelhamento")
            self.kpi_subs["value"].configure(text=format_compact_int(tt_cnt))
            self.kpi_subs["bar"].set(min(1.0, mir_cnt / float(yt_tot)))
            self.kpi_subs["sub"].configure(text=f"{mir_cnt} espelhados (YT + TT) · {sch_cnt} agendados")

            tt_v90 = int(s.get("tiktok_views_90d") or 0)
            self.kpi_views90["title"].configure(text="Views TikTok (90d)")
            self.kpi_views90["value"].configure(text=format_compact_int(tt_v90))
            self.kpi_views90["bar"].set(min(1.0, tt_v90 / 100_000.0) if tt_v90 > 0 else 0.0)
            self.kpi_views90["sub"].configure(
                text=f"~{format_compact_int(s['daily_views_avg'])} views/dia · histórico por CSV"
            )

            self.kpi_eng["title"].configure(text="Engajamento Médio (TikTok)")
            self.kpi_eng["value"].configure(text=f"{s['avg_engagement_pct']:.2f}%".replace(".", ","))
            self.kpi_eng["sub"].configure(
                text=f"{s['avg_comments_per_1k']:.1f} coment./1k · {format_compact_int(s.get('tiktok_shares_total', 0))} shares"
            )

            avg_w = float(s.get("tiktok_avg_watch_sec") or 0.0)
            self.kpi_money["title"].configure(text="Tempo Médio de Exibição")
            self.kpi_money["value"].configure(
                text=f"{avg_w:.1f}s".replace(".", ",") if avg_w > 0 else "—",
                font=ctk.CTkFont(size=29, weight="bold"),
            )
            self.kpi_money["sub"].configure(text="Retenção média nos CSVs do TikTok Studio")
        elif src_mode == "Consolidado":
            subs = s["subscribers"]
            mir_cnt = int(s.get("mirrored_count") or 0)
            sch_cnt = int(s.get("scheduled_tt_count") or 0)
            tt_cnt = int(s.get("tiktok_videos_count") or 0)
            self.kpi_subs["title"].configure(text="Inscritos YT · Espelhamento")
            self.kpi_subs["value"].configure(text=format_compact_int(subs))
            self.kpi_subs["bar"].set(s["subs_pct"])
            self.kpi_subs["sub"].configure(text=f"{mir_cnt} YT+TT · {sch_cnt} TT agend. · {tt_cnt} no TikTok")

            tot_v90 = int(s.get("views_90d") or 0)
            yt_v90 = int(s.get("yt_views_90d") or 0)
            tt_v90 = int(s.get("tiktok_views_90d") or 0)
            self.kpi_views90["title"].configure(text="Views Totais (90d · YT + TT)")
            self.kpi_views90["value"].configure(text=format_compact_int(tot_v90))
            self.kpi_views90["bar"].set(min(1.0, tot_v90 / float(10_000_000)))
            self.kpi_views90["sub"].configure(
                text=f"YT: {format_compact_int(yt_v90)} · TikTok: {format_compact_int(tt_v90)}"
            )

            self.kpi_eng["title"].configure(text="Engajamento Consolidado")
            self.kpi_eng["value"].configure(text=f"{s['avg_engagement_pct']:.2f}%".replace(".", ","))
            self.kpi_eng["sub"].configure(
                text=f"{s['avg_comments_per_1k']:.1f} coment./1k · {format_compact_int(s.get('tiktok_shares_total', 0))} shares TT"
            )

            self.kpi_money["title"].configure(text="Projeção YT · Retenção TT")
            money_val = f"${s['usd_90d']:.2f} · R$ {s['brl_90d']:.2f}".replace(".", ",")
            self.kpi_money["value"].configure(
                text=money_val,
                font=ctk.CTkFont(size=24 if len(money_val) > 16 else 29, weight="bold"),
            )
            avg_w = float(s.get("tiktok_avg_watch_sec") or 0.0)
            w_txt = f" · T.Méd TT: {avg_w:.1f}s" if avg_w > 0 else ""
            self.kpi_money["sub"].configure(text=f"RPM ${s['rpm_usd']:.2f} (YT){w_txt}")
        else:
            # KPI 1: Inscritos (1.000 + marco 500 + espelhamento TikTok imediato quando houver!)
            subs = s["subscribers"]
            self.kpi_subs["title"].configure(text="Inscritos · Meta 1.000")
            self.kpi_subs["value"].configure(text=format_compact_int(subs))
            self.kpi_subs["bar"].set(s["subs_pct"])
            d_s = f"~{s['est_days_subs']}d" if s["est_days_subs"] is not None else "—"
            mir_c = int(s.get("mirrored_count") or 0)
            sch_c = int(s.get("scheduled_tt_count") or 0)
            if mir_c > 0 or sch_c > 0:
                tt_sum_s = f"{mir_c} YT+TT · {sch_c} TT agend."
            else:
                tt_sum_s = f"Marco 500: -{format_compact_int(s['subs_rem_mid'])}" if s["subs_rem_mid"] > 0 else "Marco 500 ✓"
            self.kpi_subs["sub"].configure(
                text=f"Faltam {format_compact_int(s['subs_rem_full'])} ({d_s}) · {tt_sum_s}"
            )

            # KPI 2: Views Shorts 90d (10M + marco 3M)
            v90 = s["views_90d"]
            self.kpi_views90["title"].configure(text="Views Shorts (90d) · Meta 10M")
            self.kpi_views90["value"].configure(text=format_compact_int(v90))
            self.kpi_views90["bar"].set(s["views_90d_pct"])
            d_v = f"~{s['est_days_views']}d" if s["est_days_views"] is not None else "—"
            mid_v = f"3M: -{format_compact_int(s['views_rem_mid'])}" if s["views_rem_mid"] > 0 else "Marco 3M ✓"
            self.kpi_views90["sub"].configure(
                text=f"Faltam {format_compact_int(s['views_rem_full'])} ({d_v}) · {mid_v}"
            )

            # KPI 3: Engajamento Médio
            self.kpi_eng["title"].configure(text="Engajamento Médio")
            self.kpi_eng["value"].configure(text=f"{s['avg_engagement_pct']:.2f}%".replace(".", ","))
            self.kpi_eng["sub"].configure(
                text=f"{s['avg_comments_per_1k']:.1f} coment./1k · {s['shorts_90d_count']} Shorts (90d)"
            )

            # KPI 4: Financeiro (Real via OAuth OU Projeção se Monetizado)
            self.kpi_money["title"].configure(
                text="Receita Real (90d)" if s["is_real_revenue"] else "Projeção se Monetizado (90d)"
            )
            money_val = f"${s['usd_90d']:.2f} · R$ {s['brl_90d']:.2f}".replace(".", ",")
            self.kpi_money["value"].configure(
                text=money_val,
                font=ctk.CTkFont(size=24 if len(money_val) > 16 else 29, weight="bold"),
            )
            self.kpi_money["sub"].configure(
                text=f"RPM ${s['rpm_usd']:.2f} · Média ${s['avg_usd_per_video']:.3f}/vídeo · USD R${s['brl_rate']:.2f}"
            )

        raw_ts = str(s.get("last_captured_at") or "").strip()
        brt_ts_label = "—"
        if raw_ts:
            try:
                dt_utc = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                if dt_utc.tzinfo is None:
                    dt_utc = dt_utc.replace(tzinfo=timezone.utc)
                dt_brt = dt_utc.astimezone(timezone(timedelta(hours=-3)))
                brt_ts_label = dt_brt.strftime("%d/%m %H:%M BRT")
            except Exception:
                brt_ts_label = raw_ts[:16].replace("T", " ") + " BRT"
        mir_n = int(s.get("mirrored_count") or 0)
        sch_n = int(s.get("scheduled_tt_count") or 0)
        mir_parts: list[str] = []
        if mir_n > 0:
            mir_parts.append(f"{mir_n} YT+TT")
        if sch_n > 0:
            mir_parts.append(f"{sch_n} TT agend.")
        mir_suffix = (" · " + " / ".join(mir_parts)) if mir_parts else ""
        self.metrics_status_label.configure(
            text=f"[{src_mode}] {len(s.get('videos') or [])} vídeo(s){mir_suffix} · {format_compact_int(s['daily_views_avg'])} views/dia · Atualizado: {brt_ts_label}",
            text_color=TEXT_MUTED,
        )
        self._render_metrics_table()

    def _render_metrics_table(self) -> None:
        self._metrics_table_after_id = None
        if not hasattr(self, "metrics_table_scroll"):
            return
        for child in self.metrics_table_scroll.winfo_children():
            child.destroy()

        src_mode = str((self._metrics_last_summary or {}).get("source") or "YouTube")
        videos = list((self._metrics_last_summary or {}).get("videos") or [])
        if not videos:
            empty_msg = (
                "Nenhum vídeo do TikTok importado ainda. Clique em 'Importar CSV TikTok' acima."
                if src_mode == "TikTok"
                else "Nenhum vídeo sincronizado ainda."
            )
            ctk.CTkLabel(
                self.metrics_table_scroll,
                text=empty_msg,
                font=ctk.CTkFont(size=14),
                text_color=TEXT_DIM,
            ).grid(row=0, column=0, padx=16, pady=36)
            return

        sort_by = self.metrics_sort_var.get()
        if sort_by == "Views":
            videos.sort(key=lambda x: int(x.get("views") or 0), reverse=True)
        elif sort_by == "Comentários":
            videos.sort(key=lambda x: int(x.get("comments") or 0), reverse=True)
        elif sort_by == "Engajamento %":
            videos.sort(key=lambda x: float(x.get("engagement_pct") or 0.0), reverse=True)
        else:
            videos.sort(key=lambda x: str(x.get("published_at") or ""), reverse=True)

        # Calcula a largura real disponível para a coluna `Vídeo` (zero corte precoce em 1080p!)
        try:
            dpi_scale = max(1.0, float(self._get_window_scaling()))
            scroll_w = int(self.metrics_table_scroll.winfo_width() / dpi_scale)
            if scroll_w < 300:
                scroll_w = max(1100, int(self.winfo_width() / dpi_scale) - 80)
        except Exception:
            scroll_w = 1180
        # Soma das 9 colunas fixas (Espelho + 8 numéricas) + paddings (~700px) + scrollbar (~26px)
        title_col_px = max(280, scroll_w - 730)
        max_title_chars = max(38, min(132, int(title_col_px / 8.0)))

        for idx, v in enumerate(videos[:50]):
            row = ctk.CTkFrame(
                self.metrics_table_scroll,
                fg_color=BG_ROW,
                corner_radius=8,
                border_width=1,
                border_color=BORDER_INPUT,
                height=48,
            )
            row.grid(row=idx, column=0, sticky="ew", padx=4, pady=4)
            row.grid_propagate(False)
            row.grid_columnconfigure(0, weight=1)
            row.grid_rowconfigure(0, weight=1)

            raw_t = str(v.get("title") or "").strip()
            short_t = (raw_t[: max_title_chars - 1] + "…") if len(raw_t) > max_title_chars else raw_t
            vid_id = str(v.get("video_id") or "")
            tt_url = str(v.get("tiktok_url") or "").strip()
            is_tt_only = str(v.get("mirror_status") or "") == "tt_only" or src_mode == "TikTok"
            open_target = tt_url if (is_tt_only and tt_url) else (f"https://www.youtube.com/watch?v={vid_id}" if (vid_id and not vid_id.startswith("tt_")) else tt_url)

            lbl_t = ctk.CTkLabel(
                row,
                text=short_t,
                font=ctk.CTkFont(size=14, weight="bold"),
                text_color=TEXT_MAIN,
                anchor="w",
                cursor="hand2" if open_target else "arrow",
            )
            lbl_t.grid(row=0, column=0, sticky="ew", padx=(14, 8), pady=8)
            if open_target:
                lbl_t.bind("<Button-1>", lambda _e, u=open_target: self._open_url(u))

            # Badge discreto de espelhamento (YT + TT / TT Agend. / Só TT / Só YT)
            m_badge = str(v.get("mirror_badge") or "Só YT")
            m_st = str(v.get("mirror_status") or "yt_only")
            if m_st == "mirrored":
                m_bg, m_fg = "#122B24", STATUS_OK
            elif m_st == "scheduled":
                m_bg, m_fg = "#2E2514", STATUS_WARN
            elif m_st == "tt_only":
                m_bg, m_fg = "#1A2B45", ACCENT_SOFT
            else:
                m_bg, m_fg = BG_INPUT, TEXT_DIM
            pill_m = ctk.CTkFrame(row, fg_color=m_bg, corner_radius=6, width=74, height=26)
            pill_m.grid(row=0, column=1, padx=(0, 8), pady=10)
            pill_m.grid_propagate(False)
            pill_m.grid_columnconfigure(0, weight=1)
            pill_m.grid_rowconfigure(0, weight=1)
            ctk.CTkLabel(
                pill_m,
                text=m_badge,
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=m_fg,
                anchor="center",
            ).grid(row=0, column=0)

            v24 = int(v.get("views_24h") or 0)
            v24_txt = f"+{format_compact_int(v24)}" if v24 > 0 else "—"
            qa_sc = int(v.get("local_qa_score") or 0)
            qa_txt = str(qa_sc) if qa_sc > 0 else "—"
            qa_col = STATUS_OK if qa_sc >= 85 else ("#FBBF24" if qa_sc >= 60 else TEXT_DIM)
            if src_mode == "TikTok":
                aw = float(v.get("avg_watch_time_sec") or 0.0)
                col7_txt = f"{aw:.1f}s" if aw > 0 else "—"
            else:
                col7_txt = f"{float(v.get('comments_per_1k') or 0.0):.1f}"

            cells = [
                (2, format_compact_int(v.get("views", 0)), 76, TEXT_MAIN, True),
                (3, v24_txt, 64, STATUS_OK if v24 > 0 else TEXT_DIM, False),
                (4, format_compact_int(v.get("likes", 0)), 62, TEXT_MUTED, False),
                (5, format_compact_int(v.get("comments", 0)), 72, TEXT_MUTED, False),
                (6, f"{float(v.get('engagement_pct') or 0.0):.1f}%", 64, TEXT_MAIN, False),
                (7, col7_txt, 58, TEXT_MUTED, False),
                (8, qa_txt, 44, qa_col, bool(qa_sc)),
                (9, str(v.get("age_label") or "-"), 54, TEXT_SUB, False),
            ]
            for c_idx, txt_v, c_w, col_v, bold_v in cells:
                ctk.CTkLabel(
                    row,
                    text=txt_v,
                    width=c_w,
                    font=ctk.CTkFont(size=14, weight="bold" if bold_v else "normal"),
                    text_color=col_v,
                    anchor="e",
                ).grid(row=0, column=c_idx, sticky="e", padx=(0, 8), pady=8)

    def _on_app_close(self) -> None:
        # Encerra imediatamente qualquer processo filho em andamento (node/ffmpeg/yt-dlp)
        try:
            if self._sports_cancel_token is not None:
                self._sports_cancel_token.cancel()
        except Exception:
            pass
        try:
            if self._doc_cancel_token is not None:
                self._doc_cancel_token.cancel()
        except Exception:
            pass
        # Persiste última geometria/estado maximizado para reabrir confortável
        try:
            st = self.state()
            self.global_cfg["window_maximized"] = st == "zoomed"
            if st != "zoomed":
                self.global_cfg["window_geometry"] = self.geometry()
            save_config(self.global_cfg)
        except Exception:
            pass
        try:
            self.scheduler_service.stop()
        except Exception:
            pass
        try:
            self.analytics_bg_service.stop()
        except Exception:
            pass
        try:
            self.phone_mirror.stop()
        except Exception:
            pass
        self.destroy()

    # ==================== CONTROLE DISCRETO DO CELULAR (SCRCPY / ADB) ====================
    def _set_step3_phone_feedback(self, message: str, ok: bool = True) -> None:
        if hasattr(self, "step3_studio_status_label"):
            self.step3_studio_status_label.configure(
                text=message,
                text_color=STATUS_OK if ok else STATUS_WARN,
            )
        self._log_sports(f"[Celular] {message}")

    def _poll_phone_mirror_state(self) -> None:
        if not hasattr(self, "btn_phone_mirror"):
            return
        if self.phone_mirror.is_running():
            self.btn_phone_mirror.configure(text="Fechar Celular")
            self.after(1500, self._poll_phone_mirror_state)
        else:
            self.btn_phone_mirror.configure(text="Celular")

    def _on_toggle_phone_mirror(self) -> None:
        if self._phone_busy:
            return
        self._phone_busy = True
        self.btn_phone_mirror.configure(state="disabled")

        def _worker() -> None:
            ok, msg, running = self.phone_mirror.toggle(
                window_title="Celular - Fabrica TK",
                max_size=1024,
            )
            self.after(0, lambda o=ok, m=msg, r=running: self._finish_toggle_phone_mirror(o, m, r))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-PhoneMirror").start()

    def _finish_toggle_phone_mirror(self, ok: bool, msg: str, running: bool) -> None:
        self._phone_busy = False
        _apply_secondary_btn_state(self.btn_phone_mirror, True)
        self.btn_phone_mirror.configure(text="Fechar Celular" if running else "Celular")
        self._set_step3_phone_feedback(msg, ok=ok)
        if running:
            self.after(1500, self._poll_phone_mirror_state)

    def _on_push_video_to_phone(self) -> None:
        if self._phone_busy:
            return
        mp4 = self.last_sports_mp4
        if not mp4 or not mp4.exists():
            self._set_step3_phone_feedback("Nenhum vídeo .mp4 selecionado no Passo 3.", ok=False)
            return
        self._phone_busy = True
        self.btn_push_phone.configure(state="disabled", text="Enviando...")
        self._set_step3_phone_feedback(f"Enviando {mp4.name} para /sdcard/Download/...", ok=True)

        def _worker() -> None:
            ok, msg = push_video_to_phone(mp4)
            self.after(0, lambda o=ok, m=msg: self._finish_push_video_to_phone(o, m))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-AdbPush").start()

    def _finish_push_video_to_phone(self, ok: bool, msg: str) -> None:
        self._phone_busy = False
        has_mp4 = bool(self.last_sports_mp4 and self.last_sports_mp4.exists())
        self.btn_push_phone.configure(text="Enviar p/ Celular")
        _apply_secondary_btn_state(self.btn_push_phone, has_mp4)
        self._set_step3_phone_feedback(msg, ok=ok)

    # ==================== ABA 4: YOUTUBE DOCUMENTARY 16:9 — STEPPER 4 PASSOS ====================
    def _build_doc_view(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=1)
        parent.grid_rowconfigure(2, weight=0)
        self.doc_step_badges: dict[int, tuple[ctk.CTkFrame, ctk.CTkLabel]] = {}
        self.doc_hint_labels: list[ctk.CTkLabel] = []
        self._doc_step_titles = {
            1: "1. Roteiro",
            2: "2. Cartas & Flow",
            3: "3. Narração",
            4: "4. Render & Publicar",
        }

        # Topo: Projeto Vault Ledger + Stepper clicável de 4 passos com indicador Pendente/Pronto
        top_card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        top_card.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        top_card.grid_columnconfigure(0, weight=1)

        proj_bar = ctk.CTkFrame(top_card, fg_color="transparent")
        proj_bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(10, 8))

        ctk.CTkLabel(
            proj_bar, text="Projeto Vault Ledger:", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).pack(side="left", padx=(0, 10))

        self.project_var = ctk.StringVar(value="(Novo Projeto)")
        self.project_menu = ctk.CTkOptionMenu(
            proj_bar,
            values=["(Novo Projeto)"],
            variable=self.project_var,
            command=self._on_project_selected,
            fg_color=BG_INPUT,
            button_color=BTN_NEUTRAL,
            button_hover_color=BTN_NEUTRAL_HOVER,
            text_color=TEXT_MAIN,
            width=400,
            height=36,
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.project_menu.pack(side="left")

        ctk.CTkButton(
            proj_bar,
            text="Pasta Projeto",
            width=138,
            height=36,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._open_project_folder,
        ).pack(side="right")

        ctk.CTkFrame(top_card, height=1, fg_color=BORDER).grid(row=1, column=0, sticky="ew", padx=16)

        stepper_row = ctk.CTkFrame(top_card, fg_color="transparent")
        stepper_row.grid(row=2, column=0, sticky="ew", padx=14, pady=9)
        for ci in range(4):
            stepper_row.grid_columnconfigure(ci, weight=1, uniform="doc_step")

        self.doc_step_buttons = {}
        for idx_c, s_num in enumerate((1, 2, 3, 4)):
            padx = (0, 5) if idx_c == 0 else ((5, 0) if idx_c == 3 else (5, 5))
            cell = ctk.CTkFrame(
                stepper_row, fg_color=BG_INPUT, corner_radius=8, border_width=1, border_color=BORDER_INPUT, cursor="hand2"
            )
            cell.grid(row=0, column=idx_c, sticky="ew", padx=padx)
            cell.grid_columnconfigure(0, weight=1)

            btn_s = ctk.CTkButton(
                cell,
                text=self._doc_step_titles[s_num],
                height=36,
                corner_radius=7,
                fg_color="transparent",
                hover_color=BTN_NEUTRAL_HOVER,
                text_color=TEXT_MAIN,
                font=ctk.CTkFont(size=13, weight="bold"),
                anchor="w",
                command=lambda n=s_num: self._set_doc_step(n),
            )
            btn_s.grid(row=0, column=0, sticky="ew", padx=(4, 4), pady=2)

            badge_pill = ctk.CTkFrame(
                cell, fg_color=BG_CARD, corner_radius=6, border_width=1, border_color=BORDER_INPUT, cursor="hand2"
            )
            badge_pill.grid(row=0, column=1, sticky="e", padx=(0, 8), pady=5)
            badge_lbl = ctk.CTkLabel(
                badge_pill,
                text="Pendente",
                font=ctk.CTkFont(size=12, weight="bold"),
                text_color=TEXT_SUB,
                cursor="hand2",
            )
            badge_lbl.pack(padx=8, pady=2)
            badge_pill.bind("<Button-1>", lambda _e, n=s_num: self._set_doc_step(n))
            badge_lbl.bind("<Button-1>", lambda _e, n=s_num: self._set_doc_step(n))

            self.doc_step_buttons[s_num] = cell  # type: ignore[assignment]
            self.doc_step_badges[s_num] = (badge_pill, badge_lbl)

        # Área principal dos 4 passos (100% largura)
        self.doc_steps_host = ctk.CTkFrame(parent, fg_color="transparent")
        self.doc_steps_host.grid(row=1, column=0, sticky="nsew", pady=(0, 10))
        self.doc_steps_host.grid_columnconfigure(0, weight=1)
        self.doc_steps_host.grid_rowconfigure(0, weight=1)

        d1 = ctk.CTkFrame(self.doc_steps_host, fg_color="transparent")
        d2 = ctk.CTkFrame(self.doc_steps_host, fg_color="transparent")
        d3 = ctk.CTkFrame(self.doc_steps_host, fg_color="transparent")
        d4 = ctk.CTkFrame(self.doc_steps_host, fg_color="transparent")
        self.doc_step_frames = {1: d1, 2: d2, 3: d3, 4: d4}

        # ----- PASSO 1: ROTEIRO (tema, nicho, formato, Gerar Roteiro + preview grande do roteiro) -----
        d1.grid_columnconfigure(0, weight=1)
        d1.grid_rowconfigure(0, weight=0)
        d1.grid_rowconfigure(1, weight=1)

        d1_ctrl = ctk.CTkFrame(d1, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d1_ctrl.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        d1_ctrl.grid_columnconfigure(0, weight=1)

        topic_row = ctk.CTkFrame(d1_ctrl, fg_color="transparent")
        topic_row.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        topic_row.grid_columnconfigure(0, weight=1)

        self.topic_entry = ctk.CTkEntry(
            topic_row,
            placeholder_text="Tema de economia, golpe ou raridade Pokémon/Magic...",
            placeholder_text_color=TEXT_DIM,
            fg_color=BG_INPUT,
            border_color=BORDER_INPUT,
            text_color=TEXT_MAIN,
            height=40,
            font=ctk.CTkFont(size=14),
        )
        self.topic_entry.insert(0, SUGGESTED_TOPICS[0])
        self.topic_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))

        ctk.CTkButton(
            topic_row,
            text="Aleatório",
            width=108,
            height=40,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._random_topic,
        ).grid(row=0, column=1)

        opt1 = ctk.CTkFrame(d1_ctrl, fg_color="transparent")
        opt1.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))
        opt1.grid_columnconfigure(2, weight=1)

        self.game_var = ctk.StringVar(value="Ambos")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Pokémon", "Magic", "Ambos"],
            variable=self.game_var,
            height=38,
            width=260,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))

        self.len_var = ctk.StringVar(value="Full 8–11m")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Piloto 60s", "Full 8–11m"],
            variable=self.len_var,
            height=38,
            width=240,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(0, 12))

        self.btn_step1 = ctk.CTkButton(
            opt1,
            text="Gerar Roteiro + 3 Prompts Veo 3",
            width=268,
            height=40,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_step1,
        )
        self.btn_step1.grid(row=0, column=3, sticky="e")

        d1_prev = ctk.CTkFrame(d1, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d1_prev.grid(row=1, column=0, sticky="nsew")
        d1_prev.grid_columnconfigure(0, weight=1)
        d1_prev.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            d1_prev,
            text="Prévia do Roteiro & Cenas (EN-US)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.script_box = ctk.CTkTextbox(
            d1_prev,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_INPUT,
            corner_radius=8,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=14),
            wrap="word",
        )
        self.script_box.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.script_box.insert("1.0", "Escolha um tema acima e clique em 'Gerar Roteiro + 3 Prompts Veo 3'.")
        self.script_box.configure(state="disabled")

        # ----- PASSO 2: CARTAS & FLOW (Baixar Cartas HD, flow_clips/, status hook_1..3 + 3 Prompts Veo 3 grandes) -----
        d2.grid_columnconfigure(0, weight=1)
        d2.grid_rowconfigure(0, weight=0)
        d2.grid_rowconfigure(1, weight=1)

        d2_ctrl = ctk.CTkFrame(d2, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d2_ctrl.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        d2_ctrl.grid_columnconfigure(0, weight=1)

        d2_row = ctk.CTkFrame(d2_ctrl, fg_color="transparent")
        d2_row.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        d2_row.grid_columnconfigure(3, weight=1)

        self.btn_step2 = ctk.CTkButton(
            d2_row,
            text="Baixar Cartas HD",
            width=184,
            height=38,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_step2,
        )
        self.btn_step2.grid(row=0, column=0, sticky="w", padx=(0, 10))

        ctk.CTkButton(
            d2_row,
            text="Abrir flow_clips/",
            width=152,
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._open_flow_folder,
        ).grid(row=0, column=1, sticky="w", padx=(0, 10))

        ctk.CTkButton(
            d2_row,
            text="Atualizar",
            width=108,
            height=38,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._refresh_flow_status,
        ).grid(row=0, column=2, sticky="w", padx=(0, 14))

        self.flow_status_label = ctk.CTkLabel(
            d2_row,
            text="Flow: hook_1: pendente · hook_2: pendente · hook_3: pendente",
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="e",
        )
        self.flow_status_label.grid(row=0, column=3, sticky="e")

        h2 = ctk.CTkLabel(
            d2_ctrl,
            text="Coloque os 3 clipes gerados no Google Flow em flow_clips/ como hook_1.mp4, hook_2.mp4 e hook_3.mp4 (fallback HD ativo caso falte algum).",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SUB,
            anchor="w",
        )
        h2.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 10))
        self.doc_hint_labels.append(h2)

        d2_veo = ctk.CTkFrame(d2, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d2_veo.grid(row=1, column=0, sticky="nsew")
        d2_veo.grid_columnconfigure(0, weight=1)

        self.veo_boxes: list[ctk.CTkTextbox] = []
        for i in range(3):
            d2_veo.grid_rowconfigure(i * 2 + 1, weight=1)
            hdr = ctk.CTkFrame(d2_veo, fg_color="transparent")
            hdr.grid(row=i * 2, column=0, sticky="ew", padx=16, pady=(12 if i == 0 else 8, 4))
            ctk.CTkLabel(
                hdr,
                text=f"CLIP {i+1} · hook_{i+1}.mp4 (Google Flow / Veo 3)",
                font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
                text_color=TEXT_MAIN,
            ).pack(side="left")
            ctk.CTkButton(
                hdr,
                text="Copiar",
                width=92,
                height=32,
                corner_radius=7,
                fg_color=BTN_NEUTRAL,
                hover_color=BTN_NEUTRAL_HOVER,
                border_width=1,
                border_color=BTN_BORDER,
                text_color=BTN_TEXT,
                font=ctk.CTkFont(size=13, weight="bold"),
                command=lambda idx=i: self._copy_veo_prompt(idx),
            ).pack(side="right")

            box = ctk.CTkTextbox(
                d2_veo,
                height=68,
                fg_color=BG_INPUT,
                border_width=1,
                border_color=BORDER_INPUT,
                corner_radius=8,
                text_color=TEXT_MAIN,
                font=ctk.CTkFont(size=14),
                wrap="word",
            )
            box.grid(row=i * 2 + 1, column=0, sticky="nsew", padx=16, pady=(0, 12 if i == 2 else 2))
            box.insert("1.0", "Gere o Passo 1 para ver o prompt Veo 3.")
            box.configure(state="disabled")
            self.veo_boxes.append(box)

        # ----- PASSO 3: NARRAÇÃO (seleção de voz, Gerar Voz & Timeline + progresso/log) -----
        d3.grid_columnconfigure(0, weight=1)
        d3.grid_rowconfigure(0, weight=0)
        d3.grid_rowconfigure(1, weight=1)

        d3_ctrl = ctk.CTkFrame(d3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d3_ctrl.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        d3_ctrl.grid_columnconfigure(2, weight=1)

        ctk.CTkLabel(
            d3_ctrl, text="Voz do Narrador (EN-US)", font=ctk.CTkFont(size=14, weight="bold"), text_color=TEXT_MAIN
        ).grid(row=0, column=0, sticky="w", padx=(16, 12), pady=14)

        self.voice_var = ctk.StringVar(value="Charon (Grave)")
        ctk.CTkSegmentedButton(
            d3_ctrl,
            values=["Charon (Grave)", "Puck (Dinâmico)"],
            variable=self.voice_var,
            height=38,
            width=300,
            fg_color=BG_INPUT,
            selected_color=ACCENT,
            selected_hover_color=ACCENT_HOVER,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(0, 14), pady=14)

        self.btn_step3 = ctk.CTkButton(
            d3_ctrl,
            text="Gerar Voz & Timeline",
            width=224,
            height=40,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_step3,
        )
        self.btn_step3.grid(row=0, column=3, sticky="e", padx=16, pady=14)

        d3_log_card = ctk.CTkFrame(d3, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d3_log_card.grid(row=1, column=0, sticky="nsew")
        d3_log_card.grid_columnconfigure(0, weight=1)
        d3_log_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            d3_log_card,
            text="Console de Produção & Sincronia (Vault Ledger)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(12, 6))

        self.doc_log_box = ctk.CTkTextbox(
            d3_log_card,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_INPUT,
            corner_radius=8,
            text_color=TEXT_MUTED,
            font=ctk.CTkFont(family="Consolas", size=12),
            wrap="word",
        )
        self.doc_log_box.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.doc_log_box.configure(state="disabled")

        # ----- PASSO 4: RENDER & PUBLICAR (Render 16:9, Short 9:16, Assistir, Abrir Pasta + Metadados YouTube) -----
        d4.grid_columnconfigure(0, weight=1)
        d4.grid_rowconfigure(0, weight=0)
        d4.grid_rowconfigure(1, weight=1)

        d4_ctrl = ctk.CTkFrame(d4, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d4_ctrl.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        d4_ctrl.grid_columnconfigure(0, weight=1)

        d4_top = ctk.CTkFrame(d4_ctrl, fg_color="transparent")
        d4_top.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        for col in range(5):
            d4_top.grid_columnconfigure(col, weight=1 if col < 2 else 0)

        self.btn_step4_doc = ctk.CTkButton(
            d4_top,
            text="Renderizar Documentário 16:9",
            height=42,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_step4_doc,
        )
        self.btn_step4_doc.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.btn_step4_short = ctk.CTkButton(
            d4_top,
            text="Exportar Short 9:16",
            height=42,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._run_step4_short,
        )
        self.btn_step4_short.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.btn_play_doc = ctk.CTkButton(
            d4_top,
            text="Assistir 16:9",
            width=126,
            height=42,
            corner_radius=8,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_doc_mp4),
        )
        self.btn_play_doc.grid(row=0, column=2, padx=(0, 8))

        self.btn_play_short = ctk.CTkButton(
            d4_top,
            text="Assistir Short",
            width=130,
            height=42,
            corner_radius=8,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_short_mp4),
        )
        self.btn_play_short.grid(row=0, column=3, padx=(0, 8))

        ctk.CTkButton(
            d4_top,
            text="Abrir Pasta",
            width=118,
            height=42,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._open_project_folder,
        ).grid(row=0, column=4)

        h4 = ctk.CTkLabel(
            d4_ctrl,
            text="Renderiza o documentário final 16:9 (1080p) ou exporta 1 Short 9:16 de chamada do mesmo roteiro.",
            font=ctk.CTkFont(size=12),
            text_color=TEXT_SUB,
            anchor="w",
        )
        h4.grid(row=1, column=0, sticky="w", padx=16, pady=(0, 10))
        self.doc_hint_labels.append(h4)

        d4_meta = ctk.CTkFrame(d4, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        d4_meta.grid(row=1, column=0, sticky="nsew")
        d4_meta.grid_columnconfigure(0, weight=1)
        d4_meta.grid_rowconfigure(1, weight=1)

        meta_hdr = ctk.CTkFrame(d4_meta, fg_color="transparent")
        meta_hdr.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 6))
        meta_hdr.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            meta_hdr,
            text="Metadados YouTube (Títulos, Thumbnail, Descrição & Tags)",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        self.btn_copy_meta = ctk.CTkButton(
            meta_hdr,
            text="Copiar Metadados YT",
            width=182,
            height=34,
            corner_radius=8,
            fg_color=BTN_DISABLED_BG,
            hover_color=BTN_DISABLED_BG,
            border_width=1,
            border_color=BTN_DISABLED_BORDER,
            text_color=BTN_DISABLED_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._copy_youtube_metadata,
        )
        self.btn_copy_meta.grid(row=0, column=1, sticky="e")

        self.meta_box = ctk.CTkTextbox(
            d4_meta,
            fg_color=BG_INPUT,
            border_width=1,
            border_color=BORDER_INPUT,
            corner_radius=8,
            text_color=TEXT_MAIN,
            font=ctk.CTkFont(size=14),
            wrap="word",
        )
        self.meta_box.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 14))
        self.meta_box.insert("1.0", "Gere o Passo 1 para ver os metadados prontos de YouTube.")
        self.meta_box.configure(state="disabled")

        # Rodapé fixo compartilhado do YouTube (16:9): Status + Progresso + Parar | Voltar / Avançar
        foot_doc = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER, height=64)
        foot_doc.grid(row=2, column=0, sticky="ew")
        foot_doc.grid_propagate(False)
        foot_doc.grid_columnconfigure(0, weight=1)
        foot_doc.grid_rowconfigure(0, weight=1)

        prog_wrap = ctk.CTkFrame(foot_doc, fg_color="transparent")
        prog_wrap.grid(row=0, column=0, sticky="ew", padx=(16, 12), pady=8)
        prog_wrap.grid_columnconfigure(0, weight=1)

        st_line = ctk.CTkFrame(prog_wrap, fg_color="transparent")
        st_line.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        self.status_label = ctk.CTkLabel(
            st_line, text="Pronto — comece pelo Passo 1", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MAIN
        )
        self.status_label.pack(side="left")
        self.pct_label = ctk.CTkLabel(
            st_line, text="0%", font=ctk.CTkFont(family="Consolas", size=13, weight="bold"), text_color=TEXT_MUTED
        )
        self.pct_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(prog_wrap, height=6, fg_color=BG_INPUT, progress_color=ACCENT, corner_radius=3)
        self.progress_bar.set(0.0)
        self.progress_bar.grid(row=1, column=0, sticky="ew")

        nav_wrap = ctk.CTkFrame(foot_doc, fg_color="transparent")
        nav_wrap.grid(row=0, column=1, sticky="e", padx=(0, 16), pady=10)

        self.btn_doc_stop = ctk.CTkButton(
            nav_wrap,
            text="Parar",
            width=102,
            height=40,
            corner_radius=8,
            border_width=1,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._on_doc_stop,
        )
        _apply_stop_btn_state(self.btn_doc_stop, False)
        self.btn_doc_stop.grid(row=0, column=0, padx=(0, 10))

        self.btn_doc_prev = ctk.CTkButton(
            nav_wrap,
            text="← Voltar",
            width=106,
            height=40,
            corner_radius=8,
            fg_color=BTN_NEUTRAL,
            hover_color=BTN_NEUTRAL_HOVER,
            border_width=1,
            border_color=BTN_BORDER,
            text_color=BTN_TEXT,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._set_doc_step(self._doc_step - 1),
        )
        self.btn_doc_prev.grid(row=0, column=1, padx=(0, 8))

        self.btn_doc_next = ctk.CTkButton(
            nav_wrap,
            text="Avançar →",
            width=126,
            height=40,
            corner_radius=8,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=lambda: self._set_doc_step(self._doc_step + 1),
        )
        self.btn_doc_next.grid(row=0, column=2)

        self._set_doc_step(1)

    def _set_doc_step(self, step_num: int) -> None:
        self._doc_step = max(1, min(4, int(step_num)))
        for n, fr in self.doc_step_frames.items():
            if n == self._doc_step:
                fr.grid(row=0, column=0, sticky="nsew")
            else:
                fr.grid_forget()
        for n, cell in self.doc_step_buttons.items():
            is_act = n == self._doc_step
            cell.configure(
                fg_color=BG_ROW_SELECTED if is_act else BG_INPUT,
                border_width=2 if is_act else 1,
                border_color=ACCENT if is_act else BORDER_INPUT,
            )
        if hasattr(self, "btn_doc_prev"):
            _apply_secondary_btn_state(self.btn_doc_prev, self._doc_step > 1)
        if hasattr(self, "btn_doc_next"):
            if self._doc_step >= 4:
                self.btn_doc_next.configure(
                    state="disabled",
                    fg_color=BTN_DISABLED_BG,
                    hover_color=BTN_DISABLED_BG,
                    text_color=BTN_DISABLED_TEXT,
                )
            else:
                self.btn_doc_next.configure(
                    state="normal",
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    text_color="#FFFFFF",
                )

    def _apply_doc_responsive_widths(self) -> None:
        self._doc_layout_after_id = None

    def _update_doc_step_badges(self) -> None:
        pdir = self.current_project_dir
        states = {
            1: bool(pdir and (pdir / "script.json").exists()),
            2: bool(pdir and (pdir / "cards" / "cards_manifest.json").exists()),
            3: bool(pdir and (pdir / "audio" / "timeline.json").exists()),
            4: bool(self.last_doc_mp4 or self.last_short_mp4),
        }
        for step_i, done in states.items():
            pair = self.doc_step_badges.get(step_i)
            if not pair:
                continue
            pill, lbl = pair
            if done:
                pill.configure(fg_color="#122B24", border_color=STATUS_OK)
                lbl.configure(text="Pronto", text_color=STATUS_OK)
            else:
                pill.configure(fg_color=BG_CARD, border_color=BORDER_INPUT)
                lbl.configure(text="Pendente", text_color=TEXT_SUB)

    # ==================== ESTADO COMPARTILHADO & AÇÕES VAULT LEDGER ====================
    def _set_all_busy(self, busy: bool) -> None:
        self.is_busy = busy
        st = "disabled" if busy else "normal"
        for btn in (
            self.btn_fetch_rss,
            self.btn_sports_go,
            self.btn_step1,
            self.btn_step2,
            self.btn_step3,
            self.btn_step4_doc,
            self.btn_step4_short,
        ):
            btn.configure(state=st)
        if not busy:
            _apply_secondary_btn_state(self.btn_fetch_rss, self.input_mode_var.get() != "Texto Manual")
        else:
            _apply_secondary_btn_state(self.btn_fetch_rss, False)

    def _load_existing_projects(self) -> None:
        projs = list_projects()
        names = ["(Novo Projeto)"] + [p.name for p in projs[:20]]
        self.project_menu.configure(values=names)
        if projs and self.current_project_dir is None:
            self._open_project(projs[0])

    def _on_project_selected(self, name: str) -> None:
        if name == "(Novo Projeto)":
            self.current_project_dir = None
            self.current_script = None
            self.last_doc_mp4 = None
            self.last_short_mp4 = None
            self._update_doc_step_badges()
            return
        for p in list_projects():
            if p.name == name:
                self._open_project(p)
                break

    def _open_project(self, pdir: Path) -> None:
        self.current_project_dir = pdir
        self.project_var.set(pdir.name)
        sp = pdir / "script.json"
        if sp.exists():
            self.current_script = json.loads(sp.read_text(encoding="utf-8"))
            self._populate_script_views(self.current_script)
        self._refresh_flow_status()
        out_dir = pdir / "output"
        docs = sorted(out_dir.glob("documentary_16x9_*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)
        shorts = sorted(out_dir.glob("short_9x16_*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)
        self.last_doc_mp4 = docs[0] if docs else None
        self.last_short_mp4 = shorts[0] if shorts else None
        _apply_secondary_btn_state(self.btn_play_doc, bool(self.last_doc_mp4))
        _apply_secondary_btn_state(self.btn_play_short, bool(self.last_short_mp4))
        _apply_secondary_btn_state(self.btn_copy_meta, bool(self.current_script))
        self._update_doc_step_badges()

    def _populate_script_views(self, data: dict[str, Any]) -> None:
        prompts = data.get("hook_veo_prompts") or []
        for idx, box in enumerate(self.veo_boxes):
            box.configure(state="normal")
            box.delete("1.0", "end")
            box.insert("1.0", prompts[idx] if idx < len(prompts) else "")
            box.configure(state="disabled")

        lines = [
            f"TÍTULO: {data.get('title', '')}",
            f"PALAVRAS: {data.get('word_count', 0)}  |  CENAS: {len(data.get('scenes') or [])}",
            "",
        ]
        for sc in data.get("scenes") or []:
            lines.append(f"[{sc['id']:02d} • {sc['visual_type'].upper()}] {sc.get('headline', '')}")
            lines.append(sc.get("narration", ""))
            lines.append("")
        self.script_box.configure(state="normal")
        self.script_box.delete("1.0", "end")
        self.script_box.insert("1.0", "\n".join(lines))
        self.script_box.configure(state="disabled")

        ym = data.get("youtube_metadata") or {}
        meta_lines = [
            "3 TÍTULOS SUGERIDOS:",
            *[f"  {i+1}. {t}" for i, t in enumerate(ym.get("titles") or [])],
            "",
            "PROMPT DE THUMBNAIL:",
            str(ym.get("thumbnail_prompt") or ""),
            "",
            "DESCRIÇÃO (EN-US + AFILIADOS):",
            str(ym.get("description") or ""),
            "",
            "TAGS:",
            ", ".join(str(t) for t in (ym.get("tags") or [])),
        ]
        self.meta_box.configure(state="normal")
        self.meta_box.delete("1.0", "end")
        self.meta_box.insert("1.0", "\n".join(meta_lines))
        self.meta_box.configure(state="disabled")
        _apply_secondary_btn_state(self.btn_copy_meta, True)

    def _refresh_flow_status(self) -> None:
        if not self.current_project_dir:
            return
        st = inspect_flow_clips(self.current_project_dir)
        parts = [f"hook_{i}: {'ok' if st.get(f'hook_{i}') else 'pendente'}" for i in (1, 2, 3)]
        found_n = sum(1 for v in st.values() if v)
        self.flow_status_label.configure(
            text="Flow: " + " · ".join(parts),
            text_color=STATUS_OK if found_n == 3 else TEXT_MUTED,
        )

    def _set_doc_progress(self, ratio: float, label: str) -> None:
        self.progress_bar.set(max(0.0, min(1.0, ratio)))
        self.pct_label.configure(text=f"{int(round(ratio * 100))}%")
        self.status_label.configure(text=label)

    def _run_doc_bg(self, label: str, fn: Any, on_ok: Any) -> None:
        if self.is_busy:
            return
        cancel_token = CancellationToken()
        self._doc_cancel_token = cancel_token
        self._set_all_busy(True)
        _apply_stop_btn_state(self.btn_doc_stop, True)
        self._set_doc_progress(0.04, label)

        def _worker() -> None:
            try:
                res = fn(cancel_token)
                cancel_token.check()
                self.after(0, lambda r=res: self._finish_doc_ok(r, on_ok))
            except JobCancelledError:
                self.after(0, self._finish_doc_cancelled)
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_doc_err(e))

        threading.Thread(target=_worker, daemon=True, name="FabricaTK-DocStep").start()

    def _on_doc_stop(self) -> None:
        tok = self._doc_cancel_token
        if tok is None or tok.is_cancelled:
            return
        _apply_stop_btn_state(self.btn_doc_stop, False, stopping=True)
        self.status_label.configure(text="Interrompendo geração...")
        self._log_doc("Cancelamento solicitado pelo usuário — encerrando processos ativos...")
        threading.Thread(target=tok.cancel, daemon=True, name="FabricaTK-CancelDoc").start()

    def _finish_doc_ok(self, res: Any, on_ok: Any) -> None:
        self._doc_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_doc_stop, False)
        on_ok(res)
        self._update_doc_step_badges()

    def _finish_doc_cancelled(self) -> None:
        self._doc_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_doc_stop, False)
        self._set_doc_progress(0.0, "Geração interrompida pelo usuário")
        self._log_doc("Geração interrompida pelo usuário.")

    def _finish_doc_err(self, err: str) -> None:
        self._doc_cancel_token = None
        self._set_all_busy(False)
        _apply_stop_btn_state(self.btn_doc_stop, False)
        self.status_label.configure(text="Erro — veja o log abaixo")
        self._log_doc(f"ERRO: {err}")

    def _run_step1(self) -> None:
        topic = self.topic_entry.get().strip() or SUGGESTED_TOPICS[0]
        g_map = {"Pokémon": "pokemon", "Magic": "magic", "Ambos": "both"}
        game = g_map.get(self.game_var.get(), "both")
        pilot = "60s" in self.len_var.get()

        def _work(tok: CancellationToken) -> tuple[Path, dict[str, Any]]:
            return step1_generate_script(
                topic=topic,
                game_focus=game,
                pilot_60s=pilot,
                config=self.global_cfg,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
                cancel_token=tok,
            )

        def _done(res: tuple[Path, dict[str, Any]]) -> None:
            pdir, data = res
            self._load_existing_projects()
            self._open_project(pdir)
            self._set_doc_progress(1.0, f"Passo 1 OK ({len(data['scenes'])} cenas)")

        self._run_doc_bg("Passo 1: Gerando roteiro + prompts Veo 3...", _work, _done)

    def _run_step2(self) -> None:
        if not self.current_project_dir:
            self._log_doc("Execute o Passo 1 primeiro.")
            return
        pdir = self.current_project_dir

        def _work(tok: CancellationToken) -> dict[str, Any]:
            return step2_fetch_assets(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
                cancel_token=tok,
            )

        def _done(res: dict[str, Any]) -> None:
            self._refresh_flow_status()
            self._set_doc_progress(1.0, f"Passo 2 OK ({len(res.get('cards') or {})} cartas HD)")

        self._run_doc_bg("Passo 2: Baixando cartas oficiais em HD...", _work, _done)

    def _run_step3(self) -> None:
        if not self.current_project_dir:
            self._log_doc("Execute o Passo 1 primeiro.")
            return
        pdir = self.current_project_dir
        v_choice = "doc_charon" if "Charon" in self.voice_var.get() else "doc_puck"

        def _work(tok: CancellationToken) -> dict[str, Any]:
            return step3_generate_narration(
                project_dir=pdir,
                voice_choice=v_choice,
                config=self.global_cfg,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
                cancel_token=tok,
            )

        def _done(tl: dict[str, Any]) -> None:
            self._set_doc_progress(1.0, f"Passo 3 OK ({tl['totalDurationSec']:.1f}s)")

        self._run_doc_bg("Passo 3: Gerando narração...", _work, _done)

    def _run_step4_doc(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log_doc("Execute os Passos 1, 2 e 3 antes de renderizar.")
            return
        pdir = self.current_project_dir

        def _work(tok: CancellationToken) -> Path:
            return step4_render_documentary_16x9(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
                cancel_token=tok,
            )

        def _done(mp4: Path) -> None:
            self.last_doc_mp4 = mp4
            _apply_secondary_btn_state(self.btn_play_doc, True)
            self._set_doc_progress(1.0, f"Documentário 16:9 pronto: {mp4.name}")

        self._run_doc_bg("Passo 4: Renderizando Documentário 16:9...", _work, _done)

    def _run_step4_short(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log_doc("Execute os Passos 1, 2 e 3 antes de exportar o Short.")
            return
        pdir = self.current_project_dir

        def _work(tok: CancellationToken) -> Path:
            return step4_export_short_9x16(
                project_dir=pdir,
                duration_sec=45.0,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
                cancel_token=tok,
            )

        def _done(mp4: Path) -> None:
            self.last_short_mp4 = mp4
            _apply_secondary_btn_state(self.btn_play_short, True)
            self._set_doc_progress(1.0, f"Short 9:16 pronto: {mp4.name}")

        self._run_doc_bg("Exportando Short de chamada 9:16...", _work, _done)

    # ==================== UTILITÁRIOS ====================
    def _random_topic(self) -> None:
        cur = self.topic_entry.get().strip()
        pool = [t for t in SUGGESTED_TOPICS if t != cur] or SUGGESTED_TOPICS
        self.topic_entry.delete(0, "end")
        self.topic_entry.insert(0, random.choice(pool))

    def _copy_veo_prompt(self, idx: int) -> None:
        if not self.current_script:
            return
        prompts = self.current_script.get("hook_veo_prompts") or []
        if idx < len(prompts):
            self.clipboard_clear()
            self.clipboard_append(prompts[idx])
            self._log_doc(f"Prompt Veo 3 #{idx+1} copiado.")

    def _copy_youtube_metadata(self) -> None:
        if not self.current_project_dir:
            return
        txt = self.current_project_dir / "output" / "youtube_metadata.txt"
        if txt.exists():
            self.clipboard_clear()
            self.clipboard_append(txt.read_text(encoding="utf-8"))
            self._log_doc("Metadados YouTube copiados.")

    def _open_url(self, url: str) -> None:
        webbrowser.open(url)
        self._log_sports(f"Abrindo {url}...")

    def _open_folder(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            self._log_sports(f"Erro ao abrir pasta: {exc}")

    def _open_project_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir)
        else:
            self._open_folder(Path("projects").resolve())

    def _open_flow_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir / "flow_clips")
        else:
            self._log_doc("Crie um projeto no Passo 1 primeiro.")

    def _open_file(self, path: Path | None) -> None:
        if path and path.exists():
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
            except Exception as exc:
                self._log_sports(f"Erro ao abrir arquivo: {exc}")

    def _log_sports(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.sports_log_box.configure(state="normal")
        self.sports_log_box.insert("end", f"[{ts}] {msg}\n")
        self.sports_log_box.see("end")
        self.sports_log_box.configure(state="disabled")

    def _log_doc(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.doc_log_box.configure(state="normal")
        self.doc_log_box.insert("end", f"[{ts}] {msg}\n")
        self.doc_log_box.see("end")
        self.doc_log_box.configure(state="disabled")


def main() -> None:
    app = TcgStudioApp()
    app.mainloop()


if __name__ == "__main__":
    main()
