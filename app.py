"""Fábrica TK — Estúdio Minimalista de Vídeos Virais (CustomTkinter)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageOps

from src import (
    BASE_DIR,
    build_runtime_config,
    get_niche_paths,
    list_niches,
    load_config,
    load_niche_config,
    save_config,
    save_niche_config,
)
from src.avatar_animator import ANIMATOR_LABELS, load_animator_key, save_animator_key
from src.clay3d_engine import CLAY3D_NICHES
from src.llm_client import GEMINI_MODELS, load_gemini_api_key, save_gemini_api_key
from src.pipeline import FabricaPipeline
from src.remotion_bridge import AVATARS_DIR, list_available_avatars
from src.scraper import NewsArticle
from src.scriptwriter import ScriptPackage, list_ollama_models
from src.video_engine import VIDEO_FILTER_PRESETS

# Paleta Minimalista Dark Studio
BG_APP = "#090D14"
BG_PANEL = "#111723"
BG_CARD = "#161E2E"
BG_INPUT = "#0C111C"
BORDER_SUBTLE = "#232F46"
TEXT_PRIMARY = "#F8FAFC"
TEXT_SECONDARY = "#94A3B8"
ACCENT_CYAN = "#22D3EE"
ACCENT_CYAN_DARK = "#0891B2"
ACCENT_YELLOW = "#FACC15"
ACCENT_YELLOW_HOVER = "#EAB308"
ACCENT_GREEN = "#22C55E"
ACCENT_DANGER = "#EF4444"

TAB_CLAY = "🧊 3D Massinha $"
TAB_TCG = "🃏 Pack TCG"
TAB_CLONE = "🎬 Clonar"
TAB_YOUTUBE = "🎮 YT / GTA"
TAB_AUTO = "🔥 Canal"

CLAY_NICHE_LABEL_TO_KEY = {v["label"]: k for k, v in CLAY3D_NICHES.items()}

YT_SUBMODES = {
    "Capítulo 60fps (Sincronia 100%)": "remotion_capitulo",
    "Corte Viral (Áudio Original)": "corte_original",
    "Adaptador Clássico": "adaptador_yt",
}

AUTO_SUBMODES = {
    "Notícia Quente (Portais + IA)": "noticia",
    "Moldura Página Viral (Logo + ✓)": "moldura_viral",
    "Highlights Futebol Pro": "highlights_pro",
    "História Longa YouTube (16:9)": "historia_longa",
    "Top 5 / Curiosidades": "top5",
}

VOICE_PROVIDER_LABELS = {
    "auto": "Gemini Flash TTS (Voz Realista Grátis)",
    "edge_tts": "Edge-TTS (Rápido)",
    "omnivoice": "OmniVoice (Local)",
    "elevenlabs": "ElevenLabs (API)",
}
LABEL_TO_VOICE_PROVIDER = {v: k for k, v in VOICE_PROVIDER_LABELS.items()}

PROVIDER_LABELS = {
    "gemini": "Gemini API (Grátis • Recomendado)",
    "ollama": "Ollama Local (PC)",
}
LABEL_TO_PROVIDER = {v: k for k, v in PROVIDER_LABELS.items()}

FILTER_LABELS = {k: v["label"] for k, v in VIDEO_FILTER_PRESETS.items()}
LABEL_TO_FILTER = {v: k for k, v in FILTER_LABELS.items()}

FORMAT_LABELS = {
    "auto": "Automático (9:16 ou 1:1)",
    "9x16": "Vertical 9:16 (TikTok / Shorts)",
    "1x1": "Quadrado 1:1 (Highlights)",
}
LABEL_TO_FORMAT = {v: k for k, v in FORMAT_LABELS.items()}
LABEL_TO_ANIMATOR = {v: k for k, v in ANIMATOR_LABELS.items()}


class SettingsModal(ctk.CTkToplevel):
    """Janela limpa de configurações técnicas (ajusta uma vez e esquece)."""

    def __init__(self, master: FabricaTKApp) -> None:
        super().__init__(master)
        self.app = master
        self.title("Configurações — Fábrica TK")
        self.geometry("500x610")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(master)
        self.grab_set()

        cfg = master.global_cfg
        video_cfg = cfg.get("video", {})

        scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=16, pady=(14, 8))
        scroll.grid_columnconfigure(0, weight=1)

        row = 0

        def _hdr(text: str) -> None:
            nonlocal row
            ctk.CTkLabel(
                scroll,
                text=text,
                font=ctk.CTkFont(size=11, weight="bold"),
                text_color=ACCENT_CYAN,
                anchor="w",
            ).grid(row=row, column=0, sticky="w", pady=(10, 3))
            row += 1

        # 1. IA & Chave Gemini
        _hdr("INTELIGÊNCIA ARTIFICIAL (ROTEIRO & VISÃO)")
        cur_prov = str(cfg.get("provedor_ia", "gemini")).strip().lower()
        self.prov_var = ctk.StringVar(value=PROVIDER_LABELS.get(cur_prov, PROVIDER_LABELS["gemini"]))
        ctk.CTkOptionMenu(
            scroll,
            values=list(PROVIDER_LABELS.values()),
            variable=self.prov_var,
            command=self._on_prov_changed,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 6))
        row += 1

        self.gemini_key_entry = ctk.CTkEntry(
            scroll,
            placeholder_text="Chave Gemini API (grátis em aistudio.google.com/apikey)",
            show="*",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=34,
        )
        saved_key = load_gemini_api_key()
        if saved_key:
            self.gemini_key_entry.insert(0, saved_key)
        self.gemini_key_entry.grid(row=row, column=0, sticky="ew", pady=(0, 6))
        row += 1

        default_model = (
            cfg.get("gemini_modelo", GEMINI_MODELS[0])
            if cur_prov == "gemini"
            else cfg.get("ollama_modelo", "qwen3:8b")
        )
        self.model_var = ctk.StringVar(value=default_model)
        self.model_combo = ctk.CTkComboBox(
            scroll,
            values=GEMINI_MODELS if cur_prov == "gemini" else master.ollama_models_cache,
            variable=self.model_var,
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        )
        self.model_combo.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        row += 1

        # 2. Motor de Voz
        _hdr("MOTOR DE NARRAÇÃO")
        cur_vp = str(cfg.get("provedor_voz", "auto")).strip().lower()
        self.vp_var = ctk.StringVar(value=VOICE_PROVIDER_LABELS.get(cur_vp, VOICE_PROVIDER_LABELS["auto"]))
        ctk.CTkOptionMenu(
            scroll,
            values=list(VOICE_PROVIDER_LABELS.values()),
            variable=self.vp_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 8))
        row += 1

        # 3. Voz padrão do nicho (para Edge-TTS fallback)
        vozes = master.runtime_cfg.get("vozes") or [
            {"id": "pt-BR-AntonioNeural", "label": "PT-BR • Antonio", "idioma": "pt-BR"}
        ]
        self.voice_label_to_meta = {v["label"]: v for v in vozes}
        voice_id_to_label = {v["id"]: v["label"] for v in vozes}
        cur_v = master.runtime_cfg.get("tts_voz", vozes[0]["id"])
        self.voice_var = ctk.StringVar(value=voice_id_to_label.get(cur_v, vozes[0]["label"]))
        ctk.CTkOptionMenu(
            scroll,
            values=[v["label"] for v in vozes],
            variable=self.voice_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 8))
        row += 1

        # 4. Filtro Visual & Formato
        _hdr("VISUAL & FORMATO (MODOS CLÁSSICOS)")
        cur_f = str(video_cfg.get("filtro_cor", "vivido2")).strip().lower()
        self.filter_var = ctk.StringVar(value=FILTER_LABELS.get(cur_f, FILTER_LABELS["vivido2"]))
        ctk.CTkOptionMenu(
            scroll,
            values=list(FILTER_LABELS.values()),
            variable=self.filter_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 6))
        row += 1

        cur_fmt = str(video_cfg.get("formato_tela", "auto")).strip().lower()
        self.fmt_var = ctk.StringVar(value=FORMAT_LABELS.get(cur_fmt, FORMAT_LABELS["auto"]))
        ctk.CTkOptionMenu(
            scroll,
            values=list(FORMAT_LABELS.values()),
            variable=self.fmt_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 8))
        row += 1

        # 5. API de Animador de Avatar (Opcional)
        _hdr("API DE AVATAR FALANTE (OPCIONAL)")
        cur_anim = str(cfg.get("animador_avatar", "none")).strip().lower()
        self.anim_var = ctk.StringVar(value=ANIMATOR_LABELS.get(cur_anim, ANIMATOR_LABELS["none"]))
        ctk.CTkOptionMenu(
            scroll,
            values=list(ANIMATOR_LABELS.values()),
            variable=self.anim_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            height=34,
        ).grid(row=row, column=0, sticky="ew", pady=(0, 6))
        row += 1

        self.anim_key_entry = ctk.CTkEntry(
            scroll,
            placeholder_text="Opcional: Token HF (hf_...) ou chave fal.ai",
            show="*",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=34,
        )
        saved_ak = load_animator_key("hf_token") or load_animator_key("fal_api_key")
        if saved_ak:
            self.anim_key_entry.insert(0, saved_ak)
        self.anim_key_entry.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        row += 1

        # 6. Switches
        _hdr("OPÇÕES DE RENDER")
        self.music_var = ctk.BooleanVar(value=bool(video_cfg.get("usar_musica", True)))
        ctk.CTkSwitch(scroll, text="Música de fundo automática", variable=self.music_var).grid(
            row=row, column=0, sticky="w", pady=4
        )
        row += 1
        self.broll_var = ctk.BooleanVar(value=bool(video_cfg.get("usar_broll", True)))
        ctk.CTkSwitch(scroll, text="Baixar vídeo real HD automático", variable=self.broll_var).grid(
            row=row, column=0, sticky="w", pady=4
        )
        row += 1
        self.intro_var = ctk.BooleanVar(value=bool(video_cfg.get("usar_intro", True)))
        ctk.CTkSwitch(scroll, text="Usar intro curta (assets/intros)", variable=self.intro_var).grid(
            row=row, column=0, sticky="w", pady=4
        )
        row += 1
        self.clean_var = ctk.BooleanVar(value=bool(video_cfg.get("limpar_temp", True)))
        ctk.CTkSwitch(scroll, text="Limpar arquivos temporários ao terminar", variable=self.clean_var).grid(
            row=row, column=0, sticky="w", pady=4
        )

        # Botão Salvar
        ctk.CTkButton(
            self,
            text="SALVAR CONFIGURAÇÕES",
            height=42,
            fg_color=ACCENT_YELLOW,
            hover_color=ACCENT_YELLOW_HOVER,
            text_color="#090D14",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_and_close,
        ).pack(fill="x", padx=16, pady=(4, 14))

    def _on_prov_changed(self, label: str) -> None:
        prov = LABEL_TO_PROVIDER.get(label, "gemini")
        if prov == "gemini":
            self.model_combo.configure(values=GEMINI_MODELS)
            self.model_var.set(self.app.global_cfg.get("gemini_modelo", GEMINI_MODELS[0]))
        else:
            vals = self.app.ollama_models_cache or ["qwen3:8b"]
            self.model_combo.configure(values=vals)
            self.model_var.set(vals[0])

    def _save_and_close(self) -> None:
        cfg = self.app.global_cfg
        prov = LABEL_TO_PROVIDER.get(self.prov_var.get(), "gemini")
        cfg["provedor_ia"] = prov
        if prov == "gemini":
            cfg["gemini_modelo"] = self.model_var.get().strip() or GEMINI_MODELS[0]
        else:
            cfg["ollama_modelo"] = self.model_var.get().strip() or "qwen3:8b"
        cfg["provedor_voz"] = LABEL_TO_VOICE_PROVIDER.get(self.vp_var.get(), "auto")
        cfg["animador_avatar"] = LABEL_TO_ANIMATOR.get(self.anim_var.get(), "none")

        v_cfg = dict(cfg.get("video", {}))
        v_cfg["filtro_cor"] = LABEL_TO_FILTER.get(self.filter_var.get(), "vivido2")
        v_cfg["formato_tela"] = LABEL_TO_FORMAT.get(self.fmt_var.get(), "auto")
        v_cfg["usar_musica"] = bool(self.music_var.get())
        v_cfg["usar_broll"] = bool(self.broll_var.get())
        v_cfg["usar_intro"] = bool(self.intro_var.get())
        v_cfg["limpar_temp"] = bool(self.clean_var.get())
        cfg["video"] = v_cfg

        g_key = self.gemini_key_entry.get().strip()
        if g_key:
            save_gemini_api_key(g_key)
        a_key = self.anim_key_entry.get().strip()
        if a_key:
            save_animator_key(a_key, field="hf_token" if a_key.startswith("hf_") else "fal_api_key")

        try:
            save_config(cfg)
            niche_data = load_niche_config(self.app.active_niche_id)
            v_meta = self.voice_label_to_meta.get(self.voice_var.get())
            if v_meta:
                niche_data["voz_padrao"] = v_meta["id"]
                niche_data["idioma_padrao"] = v_meta.get("idioma", niche_data.get("idioma_padrao", "pt-BR"))
                save_niche_config(self.app.active_niche_id, niche_data)
        except Exception as exc:
            self.app._log(f"Aviso ao salvar: {exc}")

        self.app.runtime_cfg = build_runtime_config(cfg, self.app.active_niche_id)
        self.app._refresh_summary_badge()
        self.app._log("Configurações salvas com sucesso!")
        self.destroy()


class FabricaTKApp(ctk.CTk):
    """Interface minimalista e direta da Fábrica TK — 3 cliques do zero ao vídeo pronto."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Fábrica TK — Estúdio Viral")
        self.geometry("1040x680")
        self.minsize(960, 630)
        self.configure(fg_color=BG_APP)

        self.global_cfg: dict[str, Any] = load_config()
        # Se há chave Gemini salva, prioriza Gemini por padrão para melhor qualidade
        if load_gemini_api_key() and not self.global_cfg.get("provedor_ia"):
            self.global_cfg["provedor_ia"] = "gemini"

        self.niches_list: list[dict[str, Any]] = list_niches()
        self.niche_name_to_id = {n["nome"]: n["id"] for n in self.niches_list}
        self.niche_id_to_name = {n["id"]: n["nome"] for n in self.niches_list}
        self.active_niche_id: str = self.global_cfg.get("nicho_ativo", "gta_vi")
        if self.active_niche_id not in self.niche_id_to_name and self.niches_list:
            self.active_niche_id = self.niches_list[0]["id"]

        self.runtime_cfg: dict[str, Any] = build_runtime_config(self.global_cfg, self.active_niche_id)
        self.ollama_models_cache: list[str] = [self.global_cfg.get("ollama_modelo", "qwen3:8b")]

        self.is_running = False
        self.stop_event = threading.Event()
        self.worker_thread: threading.Thread | None = None
        self.last_video_path: Path | None = None
        self.last_caption_text: str = ""
        self._avatar_ctk_img: ctk.CTkImage | None = None

        self._build_ui()
        self._switch_tab(TAB_CLAY)
        self._update_avatar_preview()
        self._refresh_summary_badge()
        self._log("Pronto! Escolha o formato, clique em GERAR VÍDEO AGORA e pronto.")
        self.after(400, self._preload_ollama_quiet)

    # ==================== LAYOUT MINIMALISTA ====================
    def _build_ui(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # 1) TOP BAR LIMPA
        topbar = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=0, height=58)
        topbar.grid(row=0, column=0, sticky="ew")
        topbar.grid_propagate(False)

        brand = ctk.CTkFrame(topbar, fg_color="transparent")
        brand.pack(side="left", padx=20)
        ctk.CTkLabel(
            brand,
            text="FÁBRICA",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).pack(side="left")
        ctk.CTkLabel(
            brand,
            text="TK",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=ACCENT_YELLOW,
        ).pack(side="left", padx=(4, 18))

        ctk.CTkLabel(
            brand,
            text="Canal:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).pack(side="left", padx=(0, 6))

        niche_names = [n["nome"] for n in self.niches_list] or ["GTA VI"]
        self.niche_var = ctk.StringVar(value=self.niche_id_to_name.get(self.active_niche_id, niche_names[0]))
        ctk.CTkOptionMenu(
            brand,
            values=niche_names,
            variable=self.niche_var,
            command=self._on_niche_changed,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            button_hover_color=ACCENT_CYAN,
            dropdown_fg_color=BG_CARD,
            width=210,
            height=32,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).pack(side="left")

        right_bar = ctk.CTkFrame(topbar, fg_color="transparent")
        right_bar.pack(side="right", padx=18)

        self.summary_pill = ctk.CTkLabel(
            right_bar,
            text="Gemini • Voz Realista",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=ACCENT_CYAN,
            fg_color=BG_CARD,
            corner_radius=8,
            padx=10,
            pady=4,
        )
        self.summary_pill.pack(side="left", padx=(0, 10))

        ctk.CTkButton(
            right_bar,
            text="📁 Vídeos",
            width=92,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_output_folder,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_bar,
            text="⚙ Config",
            width=92,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_settings,
        ).pack(side="left")

        # 2) CORPO PRINCIPAL (2 COLUNAS LIMPAS — SEM SCROLLBAR INFINITA)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=14)
        body.grid_columnconfigure(0, weight=1, minsize=460)
        body.grid_columnconfigure(1, weight=1, minsize=420)
        body.grid_rowconfigure(0, weight=1)

        # ==================== ESQUERDA: CRIAR VÍDEO (3 PASSOS) ====================
        left = ctk.CTkFrame(body, fg_color=BG_PANEL, corner_radius=16, border_width=1, border_color=BORDER_SUBTLE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(
            left,
            text="1. O que você quer criar agora?",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=18, pady=(16, 8))

        self.tab_var = ctk.StringVar(value=TAB_CLAY)
        self.tab_seg = ctk.CTkSegmentedButton(
            left,
            values=[TAB_CLAY, TAB_TCG, TAB_CLONE, TAB_YOUTUBE, TAB_AUTO],
            variable=self.tab_var,
            command=self._switch_tab,
            fg_color=BG_INPUT,
            selected_color=ACCENT_CYAN_DARK,
            selected_hover_color=ACCENT_CYAN,
            unselected_color=BG_CARD,
            unselected_hover_color=BORDER_SUBTLE,
            text_color=TEXT_PRIMARY,
            text_color_disabled=TEXT_SECONDARY,
            height=38,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.tab_seg.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))

        # Área dinâmica que só mostra o que pertence à aba escolhida!
        self.dynamic_area = ctk.CTkFrame(left, fg_color=BG_CARD, corner_radius=12, border_width=1, border_color=BORDER_SUBTLE)
        self.dynamic_area.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 12))
        self.dynamic_area.grid_columnconfigure(0, weight=1)

        self._build_tab_frames()

        # Rodapé: Quantidade + Botão Gigante GERAR
        footer = ctk.CTkFrame(left, fg_color="transparent")
        footer.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 16))
        footer.grid_columnconfigure(0, weight=1)

        qty_row = ctk.CTkFrame(footer, fg_color="transparent")
        qty_row.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ctk.CTkLabel(
            qty_row,
            text="Quantidade de vídeos:",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).pack(side="left")
        self.batch_var = ctk.StringVar(value="1")
        self.batch_seg = ctk.CTkSegmentedButton(
            qty_row,
            values=["1", "2", "3"],
            variable=self.batch_var,
            width=140,
            height=28,
            fg_color=BG_INPUT,
            selected_color=ACCENT_CYAN_DARK,
            unselected_color=BG_CARD,
        )
        self.batch_seg.pack(side="right")

        btn_row = ctk.CTkFrame(footer, fg_color="transparent")
        btn_row.grid(row=1, column=0, sticky="ew")
        btn_row.grid_columnconfigure(0, weight=1)

        self.generate_btn = ctk.CTkButton(
            btn_row,
            text="▶  GERAR VÍDEO AGORA",
            height=52,
            corner_radius=12,
            fg_color=ACCENT_YELLOW,
            hover_color=ACCENT_YELLOW_HOVER,
            text_color="#090D14",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
            command=self._on_generate_clicked,
        )
        self.generate_btn.grid(row=0, column=0, sticky="ew")

        self.stop_btn = ctk.CTkButton(
            btn_row,
            text="■ Parar",
            width=92,
            height=52,
            corner_radius=12,
            fg_color=BG_CARD,
            hover_color=ACCENT_DANGER,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled",
            command=self._on_stop_clicked,
        )
        self.stop_btn.grid(row=0, column=1, padx=(8, 0))

        # ==================== DIREITA: PRÉVIA & VÍDEO PRONTO ====================
        right = ctk.CTkFrame(body, fg_color=BG_PANEL, corner_radius=16, border_width=1, border_color=BORDER_SUBTLE)
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        # Status & Progresso
        prog_card = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=12, border_width=1, border_color=BORDER_SUBTLE)
        prog_card.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 10))
        prog_card.grid_columnconfigure(0, weight=1)

        st_row = ctk.CTkFrame(prog_card, fg_color="transparent")
        st_row.grid(row=0, column=0, sticky="ew", padx=14, pady=(10, 4))
        self.status_label = ctk.CTkLabel(
            st_row,
            text="Pronto para criar",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        )
        self.status_label.pack(side="left")
        self.percent_label = ctk.CTkLabel(
            st_row,
            text="0%",
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
            text_color=ACCENT_CYAN,
        )
        self.percent_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(
            prog_card, height=8, fg_color=BG_INPUT, progress_color=ACCENT_CYAN, corner_radius=4
        )
        self.progress_bar.set(0.0)
        self.progress_bar.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 12))

        # Cartão Visual Central (Avatar Preview + Ações do Vídeo Pronto)
        center = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=12, border_width=1, border_color=BORDER_SUBTLE)
        center.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 10))
        center.grid_columnconfigure(0, weight=0)
        center.grid_columnconfigure(1, weight=1)
        center.grid_rowconfigure(1, weight=1)

        # Miniatura da apresentadora + setinhas ◀ ▶ para navegar por TODAS visualmente
        av_preview_col = ctk.CTkFrame(center, fg_color="transparent")
        av_preview_col.grid(row=0, column=0, rowspan=2, padx=(14, 12), pady=14, sticky="n")

        self.avatar_preview_label = ctk.CTkLabel(
            av_preview_col,
            text="Sem Avatar",
            width=142,
            height=210,
            fg_color=BG_INPUT,
            corner_radius=12,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(size=11),
        )
        self.avatar_preview_label.pack()

        nav_row = ctk.CTkFrame(av_preview_col, fg_color="transparent")
        nav_row.pack(fill="x", pady=(6, 0))
        nav_row.grid_columnconfigure(0, weight=1)
        nav_row.grid_columnconfigure(1, weight=1)
        ctk.CTkButton(
            nav_row,
            text="◀",
            height=26,
            fg_color=BG_INPUT,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            command=lambda: self._step_avatar(-1),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        ctk.CTkButton(
            nav_row,
            text="▶",
            height=26,
            fg_color=BG_INPUT,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            command=lambda: self._step_avatar(1),
        ).grid(row=0, column=1, sticky="ew", padx=(3, 0))

        # Informações & Botões Pós-Render
        info_col = ctk.CTkFrame(center, fg_color="transparent")
        info_col.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(0, 14), pady=14)
        info_col.grid_columnconfigure(0, weight=1)
        info_col.grid_rowconfigure(2, weight=1)

        self.result_title_label = ctk.CTkLabel(
            info_col,
            text="Prévia do Projeto",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=TEXT_PRIMARY,
            anchor="w",
        )
        self.result_title_label.grid(row=0, column=0, sticky="ew")

        self.result_actions = ctk.CTkFrame(info_col, fg_color="transparent")
        self.result_actions.grid(row=1, column=0, sticky="ew", pady=(8, 8))
        self.result_actions.grid_columnconfigure(0, weight=1)
        self.result_actions.grid_columnconfigure(1, weight=1)

        self.play_btn = ctk.CTkButton(
            self.result_actions,
            text="▶ Assistir Vídeo",
            height=34,
            fg_color=ACCENT_GREEN,
            hover_color="#16A34A",
            text_color="#052E16",
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._play_last_video,
        )
        self.play_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.copy_btn = ctk.CTkButton(
            self.result_actions,
            text="📋 Copiar Legenda",
            height=34,
            fg_color=BG_INPUT,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._copy_caption,
        )
        self.copy_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0))

        self.preview_box = ctk.CTkTextbox(
            info_col,
            fg_color=BG_INPUT,
            text_color=TEXT_PRIMARY,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(family="Segoe UI", size=12),
            wrap="word",
        )
        self.preview_box.grid(row=2, column=0, sticky="nsew")
        self.preview_box.insert(
            "1.0",
            "Escolha uma das 4 abas à esquerda:\n\n"
            "• Pack TCG: gera abertura 60fps de Pokémon ou Magic com preços reais e sua apresentadora.\n"
            "• Clonar Exemplo: suba qualquer .MP4 ou link e a IA cria nossa versão original.\n"
            "• YouTube / GTA: corta 1 capítulo com 100% de sincronia.\n"
            "• Automático: notícias, moldura viral, futebol ou histórias 16:9.",
        )
        self.preview_box.configure(state="disabled")

        # Log Compacto e Discreto embaixo
        log_frame = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=12, border_width=1, border_color=BORDER_SUBTLE)
        log_frame.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 16))
        log_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            log_frame,
            text="ATIVIDADE",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=TEXT_SECONDARY,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(6, 2))

        self.log_box = ctk.CTkTextbox(
            log_frame,
            height=96,
            fg_color="#070A10",
            text_color="#94A3B8",
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
        )
        self.log_box.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 10))
        self.log_box.configure(state="disabled")

    # ==================== CONTEÚDO COERENTE DE CADA ABA ====================
    def _build_tab_frames(self) -> None:
        self.tab_frames: dict[str, ctk.CTkFrame] = {}

        # Variável compartilhada do Avatar (usada em Pack TCG e Clonar)
        avatar_entries = list_available_avatars()
        self.avatar_id_to_label = {k: v for k, v in avatar_entries}
        self.avatar_label_to_id = {v: k for k, v in avatar_entries}
        cur_av = str(self.global_cfg.get("avatar_selecionado", "ruiva_pack_pokemon.png")).strip()
        self.avatar_var = ctk.StringVar(value=self.avatar_id_to_label.get(cur_av, avatar_entries[0][1]))

        # -------- ABA 0: 3D MASSINHA ALTO RPM ($) --------
        f_clay = ctk.CTkFrame(self.dynamic_area, fg_color="transparent")
        f_clay.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f_clay, text="Nicho de Alto RPM (100% Original)", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        clay_labels = [v["label"] for v in CLAY3D_NICHES.values()]
        self.clay_niche_var = ctk.StringVar(value=clay_labels[0])
        ctk.CTkOptionMenu(
            f_clay,
            values=clay_labels,
            variable=self.clay_niche_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            dropdown_fg_color=BG_CARD,
            height=36,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=1, column=0, sticky="ew", pady=(0, 12))

        row_lf = ctk.CTkFrame(f_clay, fg_color="transparent")
        row_lf.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        row_lf.grid_columnconfigure(0, weight=1)
        row_lf.grid_columnconfigure(1, weight=1)

        self.clay_lang_var = ctk.StringVar(value="🇺🇸 Inglês EUA ($)")
        ctk.CTkSegmentedButton(
            row_lf,
            values=["🇺🇸 Inglês EUA ($)", "🇧🇷 Português"],
            variable=self.clay_lang_var,
            height=34,
            fg_color=BG_INPUT,
            selected_color=ACCENT_CYAN_DARK,
            unselected_color=BG_PANEL,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.clay_aspect_var = ctk.StringVar(value="9:16 (+1 min)")
        ctk.CTkSegmentedButton(
            row_lf,
            values=["9:16 (+1 min)", "16:9 YouTube"],
            variable=self.clay_aspect_var,
            height=34,
            fg_color=BG_INPUT,
            selected_color=ACCENT_CYAN_DARK,
            unselected_color=BG_PANEL,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        ctk.CTkLabel(
            f_clay,
            text="Tema específico (opcional — vazio = IA escolhe tema viral)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=3, column=0, sticky="w", pady=(0, 6))

        self.clay_topic_entry = ctk.CTkEntry(
            f_clay,
            placeholder_text="Ex: Why 90% of people stay broke... (ou deixe vazio)",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=36,
        )
        self.clay_topic_entry.grid(row=4, column=0, sticky="ew", pady=(0, 10))

        ctk.CTkLabel(
            f_clay,
            text="Bonequinhos 3D de massinha animados por código (Three.js + Remotion) • Custo R$ 0 • Zero cota de imagem • Voz humana grátis.",
            font=ctk.CTkFont(size=11),
            text_color=ACCENT_GREEN,
            wraplength=410,
            justify="left",
        ).grid(row=5, column=0, sticky="w")

        self.tab_frames[TAB_CLAY] = f_clay

        # -------- ABA 1: PACK TCG (POKÉMON / MAGIC) --------
        f_tcg = ctk.CTkFrame(self.dynamic_area, fg_color="transparent")
        f_tcg.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f_tcg, text="Qual jogo abrir?", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self.tcg_game_var = ctk.StringVar(value="Pokémon TCG")
        ctk.CTkSegmentedButton(
            f_tcg,
            values=["Pokémon TCG", "Magic: The Gathering"],
            variable=self.tcg_game_var,
            command=self._on_tcg_game_changed,
            height=38,
            fg_color=BG_INPUT,
            selected_color=ACCENT_CYAN_DARK,
            selected_hover_color=ACCENT_CYAN,
            unselected_color=BG_PANEL,
            font=ctk.CTkFont(size=13, weight="bold"),
        ).grid(row=1, column=0, sticky="ew", pady=(0, 16))

        ctk.CTkLabel(
            f_tcg, text="Apresentadora (Avatar)", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY
        ).grid(row=2, column=0, sticky="w", pady=(0, 6))

        av_row = ctk.CTkFrame(f_tcg, fg_color="transparent")
        av_row.grid(row=3, column=0, sticky="ew", pady=(0, 14))
        av_row.grid_columnconfigure(0, weight=1)

        self.tcg_avatar_menu = ctk.CTkOptionMenu(
            av_row,
            values=[v for _, v in avatar_entries],
            variable=self.avatar_var,
            command=lambda _: self._update_avatar_preview(),
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            dropdown_fg_color=BG_CARD,
            height=36,
        )
        self.tcg_avatar_menu.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            av_row,
            text="↻",
            width=38,
            height=36,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._refresh_avatars,
        ).grid(row=0, column=1)

        # Atalho discreto e limpo para animar grátis no navegador
        ctk.CTkLabel(
            f_tcg,
            text="Quer ela falando e se mexendo de graça? (Sem baixar nada)",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
        ).grid(row=4, column=0, sticky="w", pady=(4, 6))

        link_row = ctk.CTkFrame(f_tcg, fg_color="transparent")
        link_row.grid(row=5, column=0, sticky="ew")
        for col in range(4):
            link_row.grid_columnconfigure(col, weight=1)

        ctk.CTkButton(
            link_row,
            text="🌐 Hedra",
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_url("https://www.hedra.com/", "Hedra"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 4))

        ctk.CTkButton(
            link_row,
            text="🌐 Kling",
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_url("https://app.klingai.com/global/ai-human/video/new", "Kling"),
        ).grid(row=0, column=1, sticky="ew", padx=2)

        ctk.CTkButton(
            link_row,
            text="📁 Kit",
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_folder(AVATARS_DIR / "kit_animacao_gratis"),
        ).grid(row=0, column=2, sticky="ew", padx=2)

        ctk.CTkButton(
            link_row,
            text="📁 .MP4",
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=1,
            border_color=BORDER_SUBTLE,
            text_color=ACCENT_YELLOW,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_folder(AVATARS_DIR),
        ).grid(row=0, column=3, sticky="ew", padx=(4, 0))

        self.tab_frames[TAB_TCG] = f_tcg

        # -------- ABA 2: CLONAR VÍDEO DE EXEMPLO --------
        f_clone = ctk.CTkFrame(self.dynamic_area, fg_color="transparent")
        f_clone.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f_clone,
            text="Envie um vídeo de exemplo ou cole um link",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", pady=(0, 8))

        ctk.CTkButton(
            f_clone,
            text="📂  ESCOLHER VÍDEO DO PC (.MP4 / .MOV)",
            height=46,
            corner_radius=10,
            fg_color=BG_PANEL,
            hover_color=BORDER_SUBTLE,
            border_width=2,
            border_color=ACCENT_CYAN_DARK,
            text_color=ACCENT_CYAN,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._pick_clone_video,
        ).grid(row=1, column=0, sticky="ew", pady=(0, 10))

        self.clone_ref_entry = ctk.CTkEntry(
            f_clone,
            placeholder_text="Ou cole aqui um link do YouTube Shorts / TikTok...",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=38,
        )
        self.clone_ref_entry.grid(row=2, column=0, sticky="ew", pady=(0, 14))

        ctk.CTkLabel(
            f_clone, text="Apresentadora na nossa versão", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_SECONDARY
        ).grid(row=3, column=0, sticky="w", pady=(0, 6))

        self.clone_avatar_menu = ctk.CTkOptionMenu(
            f_clone,
            values=[v for _, v in avatar_entries],
            variable=self.avatar_var,
            command=lambda _: self._update_avatar_preview(),
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            dropdown_fg_color=BG_CARD,
            height=36,
        )
        self.clone_avatar_menu.grid(row=4, column=0, sticky="ew", pady=(0, 12))

        ctk.CTkLabel(
            f_clone,
            text="A IA analisa os quadros do exemplo e recria nossa versão original em 60fps com sua logo, voz e avatar.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            wraplength=400,
            justify="left",
        ).grid(row=5, column=0, sticky="w")

        self.tab_frames[TAB_CLONE] = f_clone

        # -------- ABA 3: YOUTUBE / GTA POR CAPÍTULO --------
        f_yt = ctk.CTkFrame(self.dynamic_area, fg_color="transparent")
        f_yt.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f_yt, text="Estilo do corte", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self.yt_mode_var = ctk.StringVar(value=list(YT_SUBMODES.keys())[0])
        ctk.CTkOptionMenu(
            f_yt,
            values=list(YT_SUBMODES.keys()),
            variable=self.yt_mode_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            dropdown_fg_color=BG_CARD,
            height=38,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=1, column=0, sticky="ew", pady=(0, 14))

        ctk.CTkLabel(
            f_yt,
            text="Link do YouTube (opcional — vazio busca sozinho)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=2, column=0, sticky="w", pady=(0, 6))

        self.yt_url_entry = ctk.CTkEntry(
            f_yt,
            placeholder_text="Ex: https://www.youtube.com/watch?v=... (ou deixe vazio)",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=38,
        )
        self.yt_url_entry.grid(row=3, column=0, sticky="ew", pady=(0, 12))

        ctk.CTkLabel(
            f_yt,
            text="No modo Capítulo 60fps, o motor baixa 1 capítulo fechado (ex: Gameranx/IGN) e narra na mesma ordem exata das cenas.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            wraplength=400,
            justify="left",
        ).grid(row=4, column=0, sticky="w")

        self.tab_frames[TAB_YOUTUBE] = f_yt

        # -------- ABA 4: AUTOMÁTICO DO CANAL --------
        f_auto = ctk.CTkFrame(self.dynamic_area, fg_color="transparent")
        f_auto.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            f_auto, text="Formato automático", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_PRIMARY
        ).grid(row=0, column=0, sticky="w", pady=(0, 6))

        self.auto_mode_var = ctk.StringVar(value=list(AUTO_SUBMODES.keys())[0])
        ctk.CTkOptionMenu(
            f_auto,
            values=list(AUTO_SUBMODES.keys()),
            variable=self.auto_mode_var,
            fg_color=BG_INPUT,
            button_color=ACCENT_CYAN_DARK,
            dropdown_fg_color=BG_CARD,
            height=38,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=1, column=0, sticky="ew", pady=(0, 14))

        ctk.CTkLabel(
            f_auto,
            text="Tema, placar ou frase (opcional — vazio = IA cria)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_SECONDARY,
        ).grid(row=2, column=0, sticky="w", pady=(0, 6))

        self.auto_hint_entry = ctk.CTkEntry(
            f_auto,
            placeholder_text="Deixe vazio para 100% automático...",
            fg_color=BG_INPUT,
            border_color=BORDER_SUBTLE,
            height=38,
        )
        self.auto_hint_entry.grid(row=3, column=0, sticky="ew", pady=(0, 12))

        ctk.CTkLabel(
            f_auto,
            text="Usa automaticamente a logo, idioma e fontes configuradas no canal selecionado no topo.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_SECONDARY,
            wraplength=400,
            justify="left",
        ).grid(row=4, column=0, sticky="w")

        self.tab_frames[TAB_AUTO] = f_auto

    def _switch_tab(self, tab_name: str) -> None:
        self.tab_var.set(tab_name)
        for frame in self.tab_frames.values():
            frame.grid_forget()
        target = self.tab_frames.get(tab_name)
        if target:
            target.grid(row=0, column=0, sticky="nsew", padx=16, pady=16)

    def _on_tcg_game_changed(self, game_label: str) -> None:
        """Sincronia inteligente: trocar Pokémon/Magic já seleciona a foto do booster certo!"""
        preferred = "ruiva_pack_pokemon.png" if "Pok" in game_label else "ruiva_pack_magic.png"
        if preferred in self.avatar_id_to_label:
            self.avatar_var.set(self.avatar_id_to_label[preferred])
            self._update_avatar_preview()

    def _on_niche_changed(self, selected_name: str) -> None:
        niche_id = self.niche_name_to_id.get(selected_name)
        if not niche_id:
            return
        self.active_niche_id = niche_id
        self.runtime_cfg = build_runtime_config(self.global_cfg, niche_id)
        self._log(f"Canal alterado para: {selected_name}")

    def _update_avatar_preview(self) -> None:
        av_file = self.avatar_label_to_id.get(self.avatar_var.get(), "")
        if not av_file or av_file == "none":
            self.avatar_preview_label.configure(image=None, text="Sem Avatar")
            return
        path = AVATARS_DIR / av_file
        if not path.exists():
            self.avatar_preview_label.configure(image=None, text="Foto não encontrada")
            return
        if path.suffix.lower() in {".mp4", ".webm", ".mov"}:
            self.avatar_preview_label.configure(image=None, text=f"🎬 Vídeo Falante\n\n{path.name}")
            return
        try:
            img = Image.open(path).convert("RGB")
            img = ImageOps.fit(img, (142, 210), method=Image.Resampling.LANCZOS, centering=(0.5, 0.2))
            self._avatar_ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(142, 210))
            self.avatar_preview_label.configure(image=self._avatar_ctk_img, text="")
        except Exception:
            self.avatar_preview_label.configure(image=None, text=path.name)

    def _step_avatar(self, delta: int) -> None:
        labels = list(self.avatar_label_to_id.keys())
        if not labels:
            return
        cur = self.avatar_var.get()
        idx = labels.index(cur) if cur in labels else 0
        nxt = labels[(idx + delta) % len(labels)]
        self.avatar_var.set(nxt)
        self._update_avatar_preview()

    def _refresh_avatars(self) -> None:
        entries = list_available_avatars()
        self.avatar_id_to_label = {k: v for k, v in entries}
        self.avatar_label_to_id = {v: k for k, v in entries}
        labels = [v for _, v in entries]
        self.tcg_avatar_menu.configure(values=labels)
        self.clone_avatar_menu.configure(values=labels)
        if self.avatar_var.get() not in labels and labels:
            self.avatar_var.set(labels[0])
        self._update_avatar_preview()
        self._log(f"Avatares atualizados ({len(labels) - 1} disponíveis).")

    def _refresh_summary_badge(self) -> None:
        prov = "Gemini" if self.global_cfg.get("provedor_ia", "gemini") == "gemini" else "Ollama"
        vp_map = {"auto": "Voz Realista", "edge_tts": "Edge-TTS", "elevenlabs": "ElevenLabs", "omnivoice": "OmniVoice"}
        vp = vp_map.get(str(self.global_cfg.get("provedor_voz", "auto")), "Voz Realista")
        self.summary_pill.configure(text=f"{prov} • {vp}")

    def _open_settings(self) -> None:
        SettingsModal(self)

    def _pick_clone_video(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Escolha o vídeo de exemplo (.mp4 / .mov / .mkv)",
            filetypes=[("Vídeos", "*.mp4 *.mov *.mkv *.webm *.m4v"), ("Todos", "*.*")],
        )
        if chosen:
            self.clone_ref_entry.delete(0, "end")
            self.clone_ref_entry.insert(0, chosen)
            self._log(f"Vídeo selecionado: {Path(chosen).name}")

    # ==================== EXECUÇÃO ====================
    def _build_config_for_active_tab(self) -> dict[str, Any]:
        tab = self.tab_var.get()
        av_id = self.avatar_label_to_id.get(self.avatar_var.get(), "ruiva_pack_pokemon.png")

        self.global_cfg["nicho_ativo"] = self.active_niche_id
        self.global_cfg["avatar_selecionado"] = av_id

        custom_url = ""
        hint_text = ""

        if tab == TAB_CLAY:
            modo = "clay3d_rpm"
            hint_text = self.clay_topic_entry.get().strip()
        elif tab == TAB_TCG:
            modo = "remotion_tcg"
            hint_text = "pokemon" if "Pok" in self.tcg_game_var.get() else "magic"
        elif tab == TAB_CLONE:
            modo = "clonar_exemplo"
            custom_url = self.clone_ref_entry.get().strip()
        elif tab == TAB_YOUTUBE:
            modo = YT_SUBMODES.get(self.yt_mode_var.get(), "remotion_capitulo")
            custom_url = self.yt_url_entry.get().strip()
            # No modo YouTube/GTA não sobrepõe avatar sem necessidade
            self.global_cfg["avatar_selecionado"] = "none"
        else:
            modo = AUTO_SUBMODES.get(self.auto_mode_var.get(), "noticia")
            hint_text = self.auto_hint_entry.get().strip()

        self.global_cfg["modo_conteudo"] = modo
        try:
            save_config(self.global_cfg)
        except Exception:
            pass

        cfg = build_runtime_config(self.global_cfg, self.active_niche_id)
        cfg["gemini_api_key"] = load_gemini_api_key()
        cfg["hf_token"] = load_animator_key("hf_token")
        cfg["fal_api_key"] = load_animator_key("fal_api_key")
        cfg["video_url_opcional"] = custom_url
        cfg["placar_opcional"] = hint_text
        if tab == TAB_CLAY:
            cfg["clay3d_niche"] = CLAY_NICHE_LABEL_TO_KEY.get(self.clay_niche_var.get(), "money_psychology")
            cfg["clay3d_lang"] = "en-US" if "Ingl" in self.clay_lang_var.get() else "pt-BR"
            cfg["clay3d_aspect"] = "16:9" if "16:9" in self.clay_aspect_var.get() else "9:16"
        return cfg

    def _on_generate_clicked(self) -> None:
        if self.is_running:
            return
        cfg = self._build_config_for_active_tab()
        if cfg["modo_conteudo"] == "clonar_exemplo" and not cfg["video_url_opcional"]:
            self._log("Escolha um arquivo .MP4 ou cole um link antes de gerar!")
            self.status_label.configure(text="Falta escolher o vídeo de exemplo")
            return

        batch_count = int(self.batch_var.get() or "1")
        self.stop_event.clear()
        self.is_running = True
        self.generate_btn.configure(state="disabled", text="Gerando vídeo...")
        self.stop_btn.configure(state="normal", fg_color=ACCENT_DANGER, text_color=TEXT_PRIMARY)
        self.play_btn.configure(state="disabled")
        self.copy_btn.configure(state="disabled")
        self._update_progress(1, 5, "Iniciando produção...", 0.05)

        def _worker() -> None:
            pipeline = FabricaPipeline(
                config=cfg,
                on_log=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                on_progress=lambda st, tot, lbl, r: self.after(
                    0, lambda s=st, t=tot, l=lbl, p=r: self._update_progress(s, t, l, p)
                ),
                on_preview=lambda art, scr: self.after(
                    0, lambda a=art, s=scr: self._update_preview(a, s)
                ),
                stop_event=self.stop_event,
            )
            results = pipeline.run_batch(count=batch_count)
            self.after(0, lambda res=results: self._on_finished(res))

        self.worker_thread = threading.Thread(target=_worker, daemon=True)
        self.worker_thread.start()

    def _on_stop_clicked(self) -> None:
        if self.is_running:
            self.stop_event.set()
            self.status_label.configure(text="Parando...")
            self._log("Interrupção solicitada pelo usuário.")

    def _on_finished(self, results: list[Any]) -> None:
        self.is_running = False
        self.generate_btn.configure(state="normal", text="▶  GERAR VÍDEO AGORA")
        self.stop_btn.configure(state="disabled", fg_color=BG_CARD, text_color=TEXT_SECONDARY)

        ok_items = [r for r in results if r.success and r.mp4_path and r.mp4_path.exists()]
        if ok_items:
            last = ok_items[-1]
            self.last_video_path = last.mp4_path
            self.play_btn.configure(state="normal")
            if last.script:
                self.last_caption_text = f"{last.script.descricao_tiktok}\n\n{' '.join(last.script.hashtags)}".strip()
                self.copy_btn.configure(state="normal")
            self.status_label.configure(text=f"Pronto! {len(ok_items)} vídeo(s) gerado(s)")
            self.result_title_label.configure(text=f"✅ {last.mp4_path.name}")
            self.progress_bar.set(1.0)
            self.percent_label.configure(text="100%")
        else:
            err_msg = results[0].error if results and results[0].error else "Falha ao gerar vídeo."
            self.status_label.configure(text="Erro na geração — veja a atividade")
            self._log(f"ERRO: {err_msg}")

    def _update_progress(self, step: int, total: int, label: str, ratio: float) -> None:
        self.status_label.configure(text=label)
        self.progress_bar.set(max(0.0, min(1.0, ratio)))
        self.percent_label.configure(text=f"{int(round(ratio * 100))}%")

    def _update_preview(self, article: NewsArticle | None, script: ScriptPackage | None) -> None:
        if not article:
            return
        self.result_title_label.configure(text=article.title[:48])
        lines = [f"TÍTULO: {article.title}", ""]
        if script:
            lines.append(f"GANCHO: {script.gancho_tela}")
            lines.append("")
            lines.append(script.roteiro)
            lines.append("")
            lines.append(f"LEGENDA: {script.descricao_tiktok}")
            lines.append(" ".join(script.hashtags))
        self.preview_box.configure(state="normal")
        self.preview_box.delete("1.0", "end")
        self.preview_box.insert("1.0", "\n".join(lines))
        self.preview_box.configure(state="disabled")

    def _play_last_video(self) -> None:
        if self.last_video_path and self.last_video_path.exists():
            try:
                os.startfile(str(self.last_video_path))  # type: ignore[attr-defined]
            except Exception as exc:
                self._log(f"Não foi possível abrir o vídeo: {exc}")

    def _copy_caption(self) -> None:
        if self.last_caption_text:
            self.clipboard_clear()
            self.clipboard_append(self.last_caption_text)
            self._log("Legenda + hashtags copiadas! É só colar no TikTok / Shorts.")

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{ts}] {msg}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _open_url(self, url: str, name: str) -> None:
        webbrowser.open(url)
        self._log(f"Abrindo {name} no navegador...")

    def _open_folder(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            self._log(f"Erro ao abrir pasta: {exc}")

    def _open_output_folder(self) -> None:
        paths = get_niche_paths(self.active_niche_id)
        self._open_folder(paths["output_dir"])

    def _preload_ollama_quiet(self) -> None:
        def _bg() -> None:
            try:
                models = list_ollama_models(self.global_cfg.get("ollama_url", "http://localhost:11434"))
                if models:
                    self.ollama_models_cache = models
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()


def main() -> None:
    app = FabricaTKApp()
    app.mainloop()


if __name__ == "__main__":
    main()
