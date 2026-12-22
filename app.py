"""Fábrica TK — Estúdio TCG 100% EN-US (Monetização em Dólar).

Interface CustomTkinter Dark Minimalista travada em exatamente 2 abas:
1. Aba Principal (Padrão): `TikTok Pack Opening (65s • 9:16)`
   Vídeos diários de 62–68s (Creator Rewards > 1 min) com apresentadora em `assets/host/`,
   cartas oficiais HD em 3D (TCGdex / Scryfall), placar LIVE P&L em USD e voz Leda/Puck.
2. Aba Secundária: `YouTube Documentary (16:9)`
   Motor validado `Vault Ledger` (intocado) em 4 passos + Short 9:16 de chamada.
"""

from __future__ import annotations

import json
import os
import random
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any

import customtkinter as ctk

from src import load_config, save_config
from src.llm_client import GEMINI_MODELS, load_gemini_api_key, save_gemini_api_key
from src.pack_opening_engine import (
    HOST_CLIP_SLOTS,
    HOST_CLIPS_DIR,
    MAGIC_SETS,
    OUTCOME_OPTIONS,
    PACK_OUTPUT_ROOT,
    POKEMON_SETS,
    generate_pack_opening_65s,
    inspect_host_clips,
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

# Paleta Editorial Dark Minimalista
BG_APP = "#07090F"
BG_PANEL = "#0F1420"
BG_CARD = "#151C2C"
BG_INPUT = "#0A0E18"
BORDER = "#243047"
TEXT_MAIN = "#F8FAFC"
TEXT_MUTED = "#94A3B8"
GOLD = "#F5C451"
GOLD_HOVER = "#EAB308"
CYAN = "#22D3EE"
CYAN_DARK = "#0891B2"
GREEN = "#22C55E"
RED = "#EF4444"


class ApiKeyModal(ctk.CTkToplevel):
    """Modal minimalista para configurar a chave Gemini API e modelo."""

    def __init__(self, master: TcgStudioApp) -> None:
        super().__init__(master)
        self.app = master
        self.title("Configuração — Gemini API")
        self.geometry("460x260")
        self.resizable(False, False)
        self.configure(fg_color=BG_APP)
        self.transient(master)
        self.grab_set()

        frame = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=12, border_width=1, border_color=BORDER)
        frame.pack(fill="both", expand=True, padx=16, pady=16)
        frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            frame,
            text="CHAVE GEMINI API (GRÁTIS NO GOOGLE AI STUDIO)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=GOLD,
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(16, 4))

        self.key_entry = ctk.CTkEntry(
            frame,
            placeholder_text="Cole sua chave Gemini API (AQ... ou AIza...)",
            show="*",
            fg_color=BG_INPUT,
            border_color=BORDER,
            height=36,
        )
        cur_k = load_gemini_api_key()
        if cur_k:
            self.key_entry.insert(0, cur_k)
        self.key_entry.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 12))

        ctk.CTkLabel(
            frame,
            text="MODELO GEMINI FLASH",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_MUTED,
        ).grid(row=2, column=0, sticky="w", padx=16, pady=(0, 4))

        self.model_var = ctk.StringVar(value=master.global_cfg.get("gemini_modelo", GEMINI_MODELS[0]))
        ctk.CTkOptionMenu(
            frame,
            values=GEMINI_MODELS,
            variable=self.model_var,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
            height=34,
        ).grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 16))

        ctk.CTkButton(
            frame,
            text="SALVAR",
            height=40,
            fg_color=GOLD,
            hover_color=GOLD_HOVER,
            text_color="#07090F",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save,
        ).grid(row=4, column=0, sticky="ew", padx=16, pady=(0, 14))

    def _save(self) -> None:
        key = self.key_entry.get().strip()
        if key:
            save_gemini_api_key(key)
        self.app.global_cfg["provedor_ia"] = "gemini"
        self.app.global_cfg["gemini_modelo"] = self.model_var.get().strip() or GEMINI_MODELS[0]
        try:
            save_config(self.app.global_cfg)
        except Exception:
            pass
        self.app._log_pack("Configuração da Gemini API salva!")
        self.app._log_doc("Configuração da Gemini API salva!")
        self.destroy()


class TcgStudioApp(ctk.CTk):
    """Interface Dark Minimalista em 2 Abas: TikTok Pack Opening (65s) + YouTube Documentary (16:9)."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Fábrica TK — TCG Studio EN-US (Pack Opening 65s + Vault Ledger 16:9)")
        self.geometry("1160x760")
        self.minsize(1060, 700)
        self.configure(fg_color=BG_APP)

        self.global_cfg: dict[str, Any] = load_config()
        self.is_busy = False

        # Estado Aba 1 (Pack Opening 65s)
        self.last_pack_mp4: Path | None = None
        self.last_pack_meta: Path | None = None

        # Estado Aba 2 (Vault Ledger Documentary 16:9)
        self.current_project_dir: Path | None = None
        self.current_script: dict[str, Any] | None = None
        self.last_doc_mp4: Path | None = None
        self.last_short_mp4: Path | None = None

        self._build_ui()
        self._refresh_host_status()
        self._load_existing_projects()
        self._log_pack("Pack Opening 65s (EN-US • TikTok Creator Rewards) pronto! Escolha o set e clique em GERAR LOTE (65s).")
        self._log_doc("Vault Ledger 16:9 pronto! Siga os 4 passos na coluna esquerda.")

    # ==================== TOP BAR + 2 ABAS PRINCIPAIS ====================
    def _build_ui(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # TOP BAR
        top = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=0, height=56)
        top.grid(row=0, column=0, sticky="ew")
        top.grid_propagate(False)

        left_brand = ctk.CTkFrame(top, fg_color="transparent")
        left_brand.pack(side="left", padx=20)
        ctk.CTkLabel(
            left_brand,
            text="FÁBRICA TK",
            font=ctk.CTkFont(family="Segoe UI", size=19, weight="bold"),
            text_color=TEXT_MAIN,
        ).pack(side="left")
        ctk.CTkLabel(
            left_brand,
            text="TCG STUDIO • 100% EN-US",
            font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
            text_color=GOLD,
            fg_color=BG_CARD,
            corner_radius=6,
            padx=9,
            pady=3,
        ).pack(side="left", padx=(10, 0))

        right_top = ctk.CTkFrame(top, fg_color="transparent")
        right_top.pack(side="right", padx=18)

        ctk.CTkButton(
            right_top,
            text="🌐 Google Flow",
            width=118,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER,
            border_width=1,
            border_color=GOLD,
            text_color=GOLD,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._open_url("https://labs.google/fx/tools/flow"),
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_top,
            text="📁 assets/host/",
            width=118,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._open_folder(HOST_CLIPS_DIR),
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            right_top,
            text="⚙ API",
            width=74,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER,
            border_width=1,
            border_color=CYAN_DARK,
            text_color=CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: ApiKeyModal(self),
        ).pack(side="left")

        # TABVIEW PRINCIPAL — EXATAMENTE 2 ABAS
        self.main_tabs = ctk.CTkTabview(
            self,
            fg_color=BG_APP,
            segmented_button_fg_color=BG_PANEL,
            segmented_button_selected_color=GOLD,
            segmented_button_selected_hover_color=GOLD_HOVER,
            segmented_button_unselected_color=BG_CARD,
            segmented_button_unselected_hover_color=BORDER,
            text_color="#07090F",
            text_color_disabled=TEXT_MUTED,
            corner_radius=12,
        )
        self.main_tabs.grid(row=1, column=0, sticky="nsew", padx=14, pady=(8, 12))
        self.main_tabs._segmented_button.configure(font=ctk.CTkFont(size=13, weight="bold"), height=36)

        tab_pack = self.main_tabs.add("TikTok Pack Opening (65s • 9:16)")
        tab_doc = self.main_tabs.add("YouTube Documentary (16:9)")
        self.main_tabs.set("TikTok Pack Opening (65s • 9:16)")

        self._build_pack_tab(tab_pack)
        self._build_doc_tab(tab_doc)

    # ==================== ABA 1 (PADRÃO): TIKTOK PACK OPENING 65s ====================
    def _build_pack_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=0, minsize=470)
        parent.grid_columnconfigure(1, weight=1)
        parent.grid_rowconfigure(0, weight=1)

        # COLUNA ESQUERDA: CONFIGURAÇÃO LIMPA DO LOTE 65s
        left = ctk.CTkFrame(parent, fg_color=BG_PANEL, corner_radius=14, border_width=1, border_color=BORDER)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=6)
        left.grid_columnconfigure(0, weight=1)

        # Card 1: Jogo, Set & Custo USD
        c_cfg = self._step_card(left, "1. CONFIGURAÇÃO DO PACOTE (100% EN-US • 62–68s)", row=0)

        self.pack_game_var = ctk.StringVar(value="Pokémon TCG")
        ctk.CTkSegmentedButton(
            c_cfg,
            values=["Pokémon TCG", "Magic: The Gathering"],
            variable=self.pack_game_var,
            command=self._on_pack_game_changed,
            height=34,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 8))

        set_cost_row = ctk.CTkFrame(c_cfg, fg_color="transparent")
        set_cost_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        set_cost_row.grid_columnconfigure(0, weight=1)
        set_cost_row.grid_columnconfigure(1, weight=0)

        ctk.CTkLabel(
            set_cost_row, text="Set / Pacote:", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        ctk.CTkLabel(
            set_cost_row, text="Custo (USD):", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_MUTED
        ).grid(row=0, column=1, sticky="w", padx=(10, 0), pady=(0, 2))

        self.pack_set_var = ctk.StringVar(value="Pokémon 151")
        self.pack_set_menu = ctk.CTkOptionMenu(
            set_cost_row,
            values=list(POKEMON_SETS.keys()),
            variable=self.pack_set_var,
            command=self._on_pack_set_changed,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
            height=34,
        )
        self.pack_set_menu.grid(row=1, column=0, sticky="ew")

        self.pack_cost_entry = ctk.CTkEntry(
            set_cost_row,
            width=96,
            height=34,
            fg_color=BG_INPUT,
            border_color=BORDER,
            font=ctk.CTkFont(family="Consolas", size=13, weight="bold"),
        )
        self.pack_cost_entry.insert(0, "14.99")
        self.pack_cost_entry.grid(row=1, column=1, padx=(10, 0))

        # Desfecho do Pack
        ctk.CTkLabel(
            c_cfg, text="Desfecho do Pack (Engajamento):", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_MUTED
        ).grid(row=3, column=0, sticky="w", padx=12, pady=(2, 2))

        self.pack_outcome_var = ctk.StringVar(value=OUTCOME_OPTIONS[0])
        ctk.CTkOptionMenu(
            c_cfg,
            values=OUTCOME_OPTIONS,
            variable=self.pack_outcome_var,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
            height=34,
        ).grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 10))

        # Card 2: Voz Gemini TTS + Quantidade no Lote
        c_voice = self._step_card(left, "2. VOZ GEMINI FLASH TTS & LOTE", row=1)
        vr = ctk.CTkFrame(c_voice, fg_color="transparent")
        vr.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 10))
        vr.grid_columnconfigure(0, weight=1)
        vr.grid_columnconfigure(1, weight=0)

        self.pack_voice_var = ctk.StringVar(value="Leda (Feminina)")
        ctk.CTkSegmentedButton(
            vr,
            values=["Leda (Feminina)", "Puck (Dinâmico)"],
            variable=self.pack_voice_var,
            height=34,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 10))

        qty_frame = ctk.CTkFrame(vr, fg_color="transparent")
        qty_frame.grid(row=0, column=1)
        ctk.CTkLabel(
            qty_frame, text="Qtd:", font=ctk.CTkFont(size=11, weight="bold"), text_color=TEXT_MUTED
        ).pack(side="left", padx=(0, 5))
        self.pack_qty_var = ctk.StringVar(value="1")
        ctk.CTkOptionMenu(
            qty_frame,
            values=["1", "2", "3", "4", "5"],
            variable=self.pack_qty_var,
            width=66,
            height=34,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
        ).pack(side="left")

        # Card 3: Status dos 5 Clipes da Apresentadora em assets/host/
        c_host = self._step_card(left, "3. CLIPES DA APRESENTADORA (assets/host/)", row=2)
        self.host_status_box = ctk.CTkLabel(
            c_host,
            text="Verificando assets/host/...",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=TEXT_MUTED,
            justify="left",
            anchor="w",
        )
        self.host_status_box.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 6))

        h_btns = ctk.CTkFrame(c_host, fg_color="transparent")
        h_btns.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        h_btns.grid_columnconfigure(0, weight=1)

        ctk.CTkButton(
            h_btns,
            text="📁 Abrir assets/host/ (Colar 5 MP4 do Flow)",
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=GOLD,
            text_color=GOLD,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: self._open_folder(HOST_CLIPS_DIR),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            h_btns,
            text="↻",
            width=36,
            height=30,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            command=self._refresh_host_status,
        ).grid(row=0, column=1)

        # Card 4: Botões Principais
        c_act = self._step_card(left, "4. RENDERIZAR PACK OPENING (TRAVA 62–68s)", row=3)
        self.btn_pack_go = ctk.CTkButton(
            c_act,
            text="▶  GERAR LOTE (65s)",
            height=48,
            corner_radius=10,
            fg_color=GOLD,
            hover_color=GOLD_HOVER,
            text_color="#07090F",
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._run_pack_batch,
        )
        self.btn_pack_go.grid(row=1, column=0, sticky="ew", padx=12, pady=(6, 6))

        ctk.CTkButton(
            c_act,
            text="📁 Abrir Pasta Output",
            height=34,
            corner_radius=10,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=CYAN_DARK,
            text_color=CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=lambda: self._open_folder(PACK_OUTPUT_ROOT),
        ).grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))

        # COLUNA DIREITA: PROGRESSO, PREVIEW, METADATA TIKTOK & LOG
        right = ctk.CTkFrame(parent, fg_color=BG_PANEL, corner_radius=14, border_width=1, border_color=BORDER)
        right.grid(row=0, column=1, sticky="nsew", pady=6)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        prog = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        prog.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 10))
        prog.grid_columnconfigure(0, weight=1)

        st_row = ctk.CTkFrame(prog, fg_color="transparent")
        st_row.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
        self.pack_status_label = ctk.CTkLabel(
            st_row, text="Pronto — escolha o set e gere vídeos 62–68s", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MAIN
        )
        self.pack_status_label.pack(side="left")
        self.pack_pct_label = ctk.CTkLabel(
            st_row, text="0%", font=ctk.CTkFont(family="Consolas", size=13, weight="bold"), text_color=GOLD
        )
        self.pack_pct_label.pack(side="right")

        self.pack_progress_bar = ctk.CTkProgressBar(prog, height=8, fg_color=BG_INPUT, progress_color=GOLD, corner_radius=4)
        self.pack_progress_bar.set(0.0)
        self.pack_progress_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))

        play_row = ctk.CTkFrame(prog, fg_color="transparent")
        play_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        play_row.grid_columnconfigure(0, weight=1)
        play_row.grid_columnconfigure(1, weight=1)

        self.btn_play_pack = ctk.CTkButton(
            play_row,
            text="▶ Assistir Último Pack 65s",
            height=34,
            fg_color=GREEN,
            hover_color="#16A34A",
            text_color="#052E16",
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_pack_mp4),
        )
        self.btn_play_pack.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.btn_copy_pack_meta = ctk.CTkButton(
            play_row,
            text="📋 Copiar Legenda & Hashtags TikTok",
            height=34,
            fg_color=BG_INPUT,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._copy_pack_metadata,
        )
        self.btn_copy_pack_meta.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # Painel de Metadados TikTok / Resumo das Cartas
        meta_card = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        meta_card.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        meta_card.grid_columnconfigure(0, weight=1)
        meta_card.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            meta_card,
            text="RESUMO DO PACK & LEGENDA TIKTOK (EN-US)",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=GOLD,
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(8, 4))

        self.pack_meta_box = ctk.CTkTextbox(
            meta_card, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=12), wrap="word"
        )
        self.pack_meta_box.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.pack_meta_box.insert(
            "1.0",
            "Gere seu primeiro vídeo Pack Opening 65s para ver aqui:\n"
            "• Duração exata travada entre 62s e 68s (TikTok Creator Rewards)\n"
            "• Lista das 5 cartas reais puxadas + preços em USD e P&L líquido\n"
            "• Legenda pronta em Inglês (EN-US) + 6 hashtags de nicho\n",
        )
        self.pack_meta_box.configure(state="disabled")

        # Log compacto Pack Opening
        log_card = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        log_card.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 14))
        log_card.grid_columnconfigure(0, weight=1)
        self.pack_log_box = ctk.CTkTextbox(
            log_card,
            height=115,
            fg_color="#05070C",
            text_color="#94A3B8",
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
        )
        self.pack_log_box.grid(row=0, column=0, sticky="ew", padx=8, pady=8)
        self.pack_log_box.configure(state="disabled")

    def _on_pack_game_changed(self, value: str) -> None:
        sets = MAGIC_SETS if "Magic" in value else POKEMON_SETS
        keys = list(sets.keys())
        self.pack_set_menu.configure(values=keys)
        default_k = keys[1] if len(keys) > 1 else keys[0]
        self.pack_set_var.set(default_k)
        self._on_pack_set_changed(default_k)

    def _on_pack_set_changed(self, set_name: str) -> None:
        sets = MAGIC_SETS if "Magic" in self.pack_game_var.get() else POKEMON_SETS
        info = sets.get(set_name) or {}
        cost = float(info.get("default_cost") or 14.99)
        self.pack_cost_entry.delete(0, "end")
        self.pack_cost_entry.insert(0, f"{cost:.2f}")

    def _refresh_host_status(self) -> None:
        st = inspect_host_clips()
        found_n = sum(1 for v in st.values() if v)
        line1 = "  •  ".join(f"{s}.mp4 {'✅' if st.get(s) else '⬜'}" for s in HOST_CLIP_SLOTS[:3])
        line2 = "  •  ".join(f"{s}.mp4 {'✅' if st.get(s) else '⬜'}" for s in HOST_CLIP_SLOTS[3:])
        note = (
            "Todos os 5 clipes do Flow ativos!"
            if found_n == 5
            else f"{found_n}/5 clipes MP4 encontrados (faltantes usam fallback fotorrealista animado)."
        )
        self.host_status_box.configure(
            text=f"{line1}\n{line2}\n{note}",
            text_color=GREEN if found_n == 5 else TEXT_MUTED,
        )

    def _set_pack_progress(self, ratio: float, label: str) -> None:
        self.pack_progress_bar.set(max(0.0, min(1.0, ratio)))
        self.pack_pct_label.configure(text=f"{int(round(ratio * 100))}%")
        self.pack_status_label.configure(text=label)

    def _run_pack_batch(self) -> None:
        if self.is_busy:
            return
        game = "magic" if "Magic" in self.pack_game_var.get() else "pokemon"
        set_choice = self.pack_set_var.get()
        outcome = self.pack_outcome_var.get()
        voice = "pack_leda" if "Leda" in self.pack_voice_var.get() else "pack_puck"
        qty = max(1, min(5, int(self.pack_qty_var.get() or "1")))
        try:
            cost = max(1.0, float(self.pack_cost_entry.get().strip().replace("$", "").replace(",", ".")))
        except Exception:
            cost = 14.99

        self._set_all_busy(True)
        self._set_pack_progress(0.03, f"Iniciando lote de {qty} vídeo(s) 65s...")

        def _worker() -> None:
            last_res: dict[str, Any] | None = None
            try:
                for i in range(qty):
                    prefix = f"[{i+1}/{qty}] "
                    self.after(0, lambda m=f"{prefix}Gerando Pack Opening 65s ({set_choice})...": self._log_pack(m))
                    last_res = generate_pack_opening_65s(
                        game=game,
                        set_choice=set_choice,
                        outcome_label=outcome,
                        pack_cost_usd=cost,
                        voice_choice=voice,
                        config=self.global_cfg,
                        log_cb=lambda m, p=prefix: self.after(0, lambda msg=f"{p}{m}": self._log_pack(msg)),
                        progress_cb=lambda r, l, idx=i: self.after(
                            0,
                            lambda pr=(idx + r) / qty, lbl=f"[{idx+1}/{qty}] {l}": self._set_pack_progress(pr, lbl),
                        ),
                    )
                self.after(0, lambda r=last_res: self._finish_pack_ok(r, qty))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_pack_err(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_pack_ok(self, res: dict[str, Any] | None, qty: int) -> None:
        self._set_all_busy(False)
        if res:
            self.last_pack_mp4 = Path(res["mp4_path"])
            self.last_pack_meta = Path(res["metadata_path"])
            self.btn_play_pack.configure(state="normal")
            self.btn_copy_pack_meta.configure(state="normal")
            self.pack_meta_box.configure(state="normal")
            self.pack_meta_box.delete("1.0", "end")
            self.pack_meta_box.insert(
                "1.0",
                f"ARQUIVO: {self.last_pack_mp4.name}\n"
                f"DURAÇÃO EXATA: {res['duration_sec']:.2f}s (TikTok Creator Rewards OK ✅)\n\n"
                + str(res.get("metadata_text") or ""),
            )
            self.pack_meta_box.configure(state="disabled")
            self._set_pack_progress(1.0, f"Lote concluído ({qty} vídeo(s)) • {res['duration_sec']:.1f}s!")

    def _finish_pack_err(self, err: str) -> None:
        self._set_all_busy(False)
        self.pack_status_label.configure(text="Erro — veja o log abaixo")
        self._log_pack(f"ERRO: {err}")

    def _copy_pack_metadata(self) -> None:
        if self.last_pack_meta and self.last_pack_meta.exists():
            self.clipboard_clear()
            self.clipboard_append(self.last_pack_meta.read_text(encoding="utf-8"))
            self._log_pack("Legenda & Hashtags TikTok (EN-US) copiadas!")

    # ==================== ABA 2 (SECUNDÁRIA): YOUTUBE DOCUMENTARY 16:9 (VAULT LEDGER INTOCADO) ====================
    def _build_doc_tab(self, parent: ctk.CTkFrame) -> None:
        parent.grid_rowconfigure(1, weight=1)
        parent.grid_columnconfigure(0, weight=1)

        # Barra de projeto exclusiva da aba Documentary 16:9
        proj_bar = ctk.CTkFrame(parent, fg_color=BG_PANEL, corner_radius=10, height=46, border_width=1, border_color=BORDER)
        proj_bar.grid(row=0, column=0, sticky="ew", pady=(4, 8))
        proj_bar.grid_propagate(False)

        ctk.CTkLabel(
            proj_bar, text="VAULT LEDGER 16:9  •  Projeto:", font=ctk.CTkFont(size=12, weight="bold"), text_color=GOLD
        ).pack(side="left", padx=(14, 8))

        self.project_var = ctk.StringVar(value="(Novo Projeto)")
        self.project_menu = ctk.CTkOptionMenu(
            proj_bar,
            values=["(Novo Projeto)"],
            variable=self.project_var,
            command=self._on_project_selected,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
            width=300,
            height=30,
        )
        self.project_menu.pack(side="left")

        ctk.CTkButton(
            proj_bar,
            text="📁 Pasta Projeto",
            width=124,
            height=30,
            fg_color=BG_CARD,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._open_project_folder,
        ).pack(side="right", padx=12)

        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=0, minsize=465)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # COLUNA ESQUERDA: 4 PASSOS LINEARES
        left = ctk.CTkFrame(body, fg_color=BG_PANEL, corner_radius=14, border_width=1, border_color=BORDER)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left.grid_columnconfigure(0, weight=1)

        # PASSO 1
        c1 = self._step_card(left, "PASSO 1 • PAUTA & ROTEIRO INVESTIGATIVO (EN-US)", row=0)
        topic_row = ctk.CTkFrame(c1, fg_color="transparent")
        topic_row.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 6))
        topic_row.grid_columnconfigure(0, weight=1)

        self.topic_entry = ctk.CTkEntry(
            topic_row,
            placeholder_text="Tema de economia, golpe ou raridade Pokémon/Magic...",
            fg_color=BG_INPUT,
            border_color=BORDER,
            height=32,
        )
        self.topic_entry.insert(0, SUGGESTED_TOPICS[0])
        self.topic_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            topic_row,
            text="🎲",
            width=36,
            height=32,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            command=self._random_topic,
        ).grid(row=0, column=1)

        opt1 = ctk.CTkFrame(c1, fg_color="transparent")
        opt1.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 6))
        opt1.grid_columnconfigure(0, weight=1)
        opt1.grid_columnconfigure(1, weight=1)

        self.game_var = ctk.StringVar(value="Ambos")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Pokémon", "Magic", "Ambos"],
            variable=self.game_var,
            height=28,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.len_var = ctk.StringVar(value="Full 8–11m")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Piloto 60s", "Full 8–11m"],
            variable=self.len_var,
            height=28,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=1, sticky="ew", padx=(5, 0))

        self.btn_step1 = ctk.CTkButton(
            c1,
            text="1. Gerar Roteiro + 3 Prompts Veo 3",
            height=34,
            fg_color=CYAN_DARK,
            hover_color=CYAN,
            text_color="#041219",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step1,
        )
        self.btn_step1.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 8))

        # PASSO 2
        c2 = self._step_card(left, "PASSO 2 • CARTAS HD + CLIPES GOOGLE FLOW", row=1)
        self.flow_status_label = ctk.CTkLabel(
            c2,
            text="Flow clips: hook_1 ❌  •  hook_2 ❌  •  hook_3 ❌  (fallback elegante ativo)",
            font=ctk.CTkFont(family="Consolas", size=11),
            text_color=TEXT_MUTED,
            anchor="w",
        )
        self.flow_status_label.grid(row=1, column=0, sticky="w", padx=12, pady=(2, 6))

        row2 = ctk.CTkFrame(c2, fg_color="transparent")
        row2.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        row2.grid_columnconfigure(0, weight=1)

        self.btn_step2 = ctk.CTkButton(
            row2,
            text="2. Baixar Cartas HD",
            height=32,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=CYAN_DARK,
            text_color=CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step2,
        )
        self.btn_step2.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            row2,
            text="📁 flow_clips/",
            width=108,
            height=32,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=GOLD,
            text_color=GOLD,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._open_flow_folder,
        ).grid(row=0, column=1, padx=(0, 6))

        ctk.CTkButton(
            row2,
            text="↻",
            width=34,
            height=32,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            command=self._refresh_flow_status,
        ).grid(row=0, column=2)

        # PASSO 3
        c3 = self._step_card(left, "PASSO 3 • NARRAÇÃO SINCRONIZADA (GEMINI TTS)", row=2)
        row3 = ctk.CTkFrame(c3, fg_color="transparent")
        row3.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 8))
        row3.grid_columnconfigure(0, weight=1)
        row3.grid_columnconfigure(1, weight=1)

        self.voice_var = ctk.StringVar(value="Charon (Grave)")
        ctk.CTkSegmentedButton(
            row3,
            values=["Charon (Grave)", "Puck (Dinâmico)"],
            variable=self.voice_var,
            height=32,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.btn_step3 = ctk.CTkButton(
            row3,
            text="3. Gerar Voz & Timeline",
            height=32,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=CYAN_DARK,
            text_color=CYAN,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step3,
        )
        self.btn_step3.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # PASSO 4
        c4 = self._step_card(left, "PASSO 4 • RENDERIZAÇÃO REMOTION (16:9 + SHORT 9:16)", row=3)
        self.btn_step4_doc = ctk.CTkButton(
            c4,
            text="▶  4. RENDERIZAR DOCUMENTÁRIO 16:9",
            height=42,
            corner_radius=10,
            fg_color=GOLD,
            hover_color=GOLD_HOVER,
            text_color="#07090F",
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._run_step4_doc,
        )
        self.btn_step4_doc.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 6))

        self.btn_step4_short = ctk.CTkButton(
            c4,
            text="📱 Exportar Short de Chamada (9:16 • 45s)",
            height=34,
            corner_radius=10,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1.5,
            border_color=GOLD,
            text_color=GOLD,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step4_short,
        )
        self.btn_step4_short.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))

        # COLUNA DIREITA: PROMPTS VEO, ROTEIRO, METADADOS & SAÍDA
        right = ctk.CTkFrame(body, fg_color=BG_PANEL, corner_radius=14, border_width=1, border_color=BORDER)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        prog = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        prog.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))
        prog.grid_columnconfigure(0, weight=1)

        st_row = ctk.CTkFrame(prog, fg_color="transparent")
        st_row.grid(row=0, column=0, sticky="ew", padx=12, pady=(6, 4))
        self.status_label = ctk.CTkLabel(
            st_row, text="Pronto — comece pelo Passo 1", font=ctk.CTkFont(size=13, weight="bold"), text_color=TEXT_MAIN
        )
        self.status_label.pack(side="left")
        self.pct_label = ctk.CTkLabel(
            st_row, text="0%", font=ctk.CTkFont(family="Consolas", size=13, weight="bold"), text_color=GOLD
        )
        self.pct_label.pack(side="right")

        self.progress_bar = ctk.CTkProgressBar(prog, height=8, fg_color=BG_INPUT, progress_color=GOLD, corner_radius=4)
        self.progress_bar.set(0.0)
        self.progress_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 8))

        play_row = ctk.CTkFrame(prog, fg_color="transparent")
        play_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        for col in range(3):
            play_row.grid_columnconfigure(col, weight=1)

        self.btn_play_doc = ctk.CTkButton(
            play_row,
            text="▶ Assistir 16:9",
            height=30,
            fg_color=GREEN,
            hover_color="#16A34A",
            text_color="#052E16",
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_doc_mp4),
        )
        self.btn_play_doc.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_play_short = ctk.CTkButton(
            play_row,
            text="▶ Assistir Short 9:16",
            height=30,
            fg_color=CYAN_DARK,
            hover_color=CYAN,
            text_color="#041219",
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=lambda: self._open_file(self.last_short_mp4),
        )
        self.btn_play_short.grid(row=0, column=1, sticky="ew", padx=4)

        self.btn_copy_meta = ctk.CTkButton(
            play_row,
            text="📋 Copiar Metadados YT",
            height=30,
            fg_color=BG_INPUT,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._copy_youtube_metadata,
        )
        self.btn_copy_meta.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        tabs = ctk.CTkTabview(
            right,
            fg_color=BG_CARD,
            segmented_button_fg_color=BG_INPUT,
            segmented_button_selected_color=CYAN_DARK,
            segmented_button_unselected_color=BG_PANEL,
            border_width=1,
            border_color=BORDER,
            corner_radius=10,
        )
        tabs.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 8))

        t_veo = tabs.add("🎥 3 Prompts Veo 3")
        t_script = tabs.add("📜 Roteiro & Cenas")
        t_meta = tabs.add("📈 Metadados YouTube")

        t_veo.grid_columnconfigure(0, weight=1)
        self.veo_boxes: list[ctk.CTkTextbox] = []
        for i in range(3):
            hdr = ctk.CTkFrame(t_veo, fg_color="transparent")
            hdr.grid(row=i * 2, column=0, sticky="ew", padx=8, pady=(4 if i == 0 else 6, 2))
            ctk.CTkLabel(
                hdr,
                text=f"CLIP {i+1} • Salve no projeto como: hook_{i+1}.mp4",
                font=ctk.CTkFont(family="Consolas", size=11, weight="bold"),
                text_color=GOLD,
            ).pack(side="left")
            ctk.CTkButton(
                hdr,
                text="📋 Copiar",
                width=74,
                height=22,
                fg_color=BG_INPUT,
                hover_color=BORDER,
                border_width=1,
                border_color=GOLD,
                text_color=GOLD,
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda idx=i: self._copy_veo_prompt(idx),
            ).pack(side="right")

            box = ctk.CTkTextbox(
                t_veo, height=54, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=11), wrap="word"
            )
            box.grid(row=i * 2 + 1, column=0, sticky="ew", padx=8)
            box.insert("1.0", "Gere o Passo 1 para ver o prompt cinematográfico pronto do Google Flow / Veo 3.")
            box.configure(state="disabled")
            self.veo_boxes.append(box)

        t_script.grid_columnconfigure(0, weight=1)
        t_script.grid_rowconfigure(0, weight=1)
        self.script_box = ctk.CTkTextbox(
            t_script, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=12), wrap="word"
        )
        self.script_box.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.script_box.configure(state="disabled")

        t_meta.grid_columnconfigure(0, weight=1)
        t_meta.grid_rowconfigure(0, weight=1)
        self.meta_box = ctk.CTkTextbox(
            t_meta, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=12), wrap="word"
        )
        self.meta_box.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.meta_box.configure(state="disabled")

        log_card = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        log_card.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 12))
        log_card.grid_columnconfigure(0, weight=1)
        self.doc_log_box = ctk.CTkTextbox(
            log_card,
            height=84,
            fg_color="#05070C",
            text_color="#94A3B8",
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
        )
        self.doc_log_box.grid(row=0, column=0, sticky="ew", padx=8, pady=8)
        self.doc_log_box.configure(state="disabled")

    def _step_card(self, parent: Any, title: str, row: int) -> ctk.CTkFrame:
        card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        card.grid(row=row, column=0, sticky="ew", padx=14, pady=(10 if row == 0 else 6, 2))
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            card,
            text=title,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=GOLD,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(7, 2))
        return card

    # ==================== ESTADO COMPARTILHADO & AÇÕES VAULT LEDGER ====================
    def _set_all_busy(self, busy: bool) -> None:
        self.is_busy = busy
        st = "disabled" if busy else "normal"
        for btn in (
            self.btn_pack_go,
            self.btn_step1,
            self.btn_step2,
            self.btn_step3,
            self.btn_step4_doc,
            self.btn_step4_short,
        ):
            btn.configure(state=st)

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
        self.btn_play_doc.configure(state="normal" if self.last_doc_mp4 else "disabled")
        self.btn_play_short.configure(state="normal" if self.last_short_mp4 else "disabled")
        self.btn_copy_meta.configure(state="normal" if self.current_script else "disabled")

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
        self.btn_copy_meta.configure(state="normal")

    def _refresh_flow_status(self) -> None:
        if not self.current_project_dir:
            return
        st = inspect_flow_clips(self.current_project_dir)
        parts = [f"hook_{i} {'✅' if st.get(f'hook_{i}') else '❌'}" for i in (1, 2, 3)]
        found_n = sum(1 for v in st.values() if v)
        suffix = " (pronto!)" if found_n == 3 else " (fallback HD ativo)"
        self.flow_status_label.configure(
            text="Flow: " + "  •  ".join(parts) + suffix,
            text_color=GREEN if found_n == 3 else TEXT_MUTED,
        )

    def _set_doc_progress(self, ratio: float, label: str) -> None:
        self.progress_bar.set(max(0.0, min(1.0, ratio)))
        self.pct_label.configure(text=f"{int(round(ratio * 100))}%")
        self.status_label.configure(text=label)

    def _run_doc_bg(self, label: str, fn: Any, on_ok: Any) -> None:
        if self.is_busy:
            return
        self._set_all_busy(True)
        self._set_doc_progress(0.04, label)

        def _worker() -> None:
            try:
                res = fn()
                self.after(0, lambda r=res: self._finish_doc_ok(r, on_ok))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_doc_err(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_doc_ok(self, res: Any, on_ok: Any) -> None:
        self._set_all_busy(False)
        on_ok(res)

    def _finish_doc_err(self, err: str) -> None:
        self._set_all_busy(False)
        self.status_label.configure(text="Erro — veja o log abaixo")
        self._log_doc(f"ERRO: {err}")

    def _run_step1(self) -> None:
        topic = self.topic_entry.get().strip() or SUGGESTED_TOPICS[0]
        g_map = {"Pokémon": "pokemon", "Magic": "magic", "Ambos": "both"}
        game = g_map.get(self.game_var.get(), "both")
        pilot = "60s" in self.len_var.get()

        def _work() -> tuple[Path, dict[str, Any]]:
            return step1_generate_script(
                topic=topic,
                game_focus=game,
                pilot_60s=pilot,
                config=self.global_cfg,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
            )

        def _done(res: tuple[Path, dict[str, Any]]) -> None:
            pdir, data = res
            self._load_existing_projects()
            self._open_project(pdir)
            self._set_doc_progress(1.0, f"Passo 1 OK! {len(data['scenes'])} cenas prontas.")

        self._run_doc_bg("Passo 1: Gerando roteiro + prompts Veo 3...", _work, _done)

    def _run_step2(self) -> None:
        if not self.current_project_dir:
            self._log_doc("Execute o Passo 1 primeiro para criar um projeto.")
            return
        pdir = self.current_project_dir

        def _work() -> dict[str, Any]:
            return step2_fetch_assets(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
            )

        def _done(res: dict[str, Any]) -> None:
            self._refresh_flow_status()
            self._set_doc_progress(1.0, f"Passo 2 OK! {len(res.get('cards') or {})} carta(s) HD baixadas.")

        self._run_doc_bg("Passo 2: Baixando cartas oficiais em HD...", _work, _done)

    def _run_step3(self) -> None:
        if not self.current_project_dir:
            self._log_doc("Execute o Passo 1 primeiro.")
            return
        pdir = self.current_project_dir
        v_choice = "doc_charon" if "Charon" in self.voice_var.get() else "doc_puck"

        def _work() -> dict[str, Any]:
            return step3_generate_narration(
                project_dir=pdir,
                voice_choice=v_choice,
                config=self.global_cfg,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
            )

        def _done(tl: dict[str, Any]) -> None:
            self._set_doc_progress(1.0, f"Passo 3 OK! Áudio sincronizado ({tl['totalDurationSec']:.1f}s).")

        self._run_doc_bg("Passo 3: Gerando narração bloco-a-bloco...", _work, _done)

    def _run_step4_doc(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log_doc("Execute os Passos 1, 2 e 3 antes de renderizar!")
            return
        pdir = self.current_project_dir

        def _work() -> Path:
            return step4_render_documentary_16x9(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
            )

        def _done(mp4: Path) -> None:
            self.last_doc_mp4 = mp4
            self.btn_play_doc.configure(state="normal")
            self._set_doc_progress(1.0, f"Documentário 16:9 pronto: {mp4.name}")

        self._run_doc_bg("Passo 4: Renderizando Documentário 16:9...", _work, _done)

    def _run_step4_short(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log_doc("Execute os Passos 1, 2 e 3 antes de exportar o Short!")
            return
        pdir = self.current_project_dir

        def _work() -> Path:
            return step4_export_short_9x16(
                project_dir=pdir,
                duration_sec=45.0,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log_doc(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_doc_progress(p, lbl)),
            )

        def _done(mp4: Path) -> None:
            self.last_short_mp4 = mp4
            self.btn_play_short.configure(state="normal")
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
            self._log_doc(f"Prompt Veo 3 #{idx+1} copiado! Cole no Google Flow e salve como hook_{idx+1}.mp4.")

    def _copy_youtube_metadata(self) -> None:
        if not self.current_project_dir:
            return
        txt = self.current_project_dir / "output" / "youtube_metadata.txt"
        if txt.exists():
            self.clipboard_clear()
            self.clipboard_append(txt.read_text(encoding="utf-8"))
            self._log_doc("Metadados YouTube copiados!")

    def _open_url(self, url: str) -> None:
        webbrowser.open(url)
        self._log_pack(f"Abrindo {url}...")

    def _open_folder(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            self._log_pack(f"Erro ao abrir pasta: {exc}")

    def _open_project_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir)
        else:
            self._open_folder(Path("projects").resolve())

    def _open_flow_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir / "flow_clips")
        else:
            self._log_doc("Crie um projeto no Passo 1 primeiro para abrir flow_clips/.")

    def _open_file(self, path: Path | None) -> None:
        if path and path.exists():
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
            except Exception as exc:
                self._log_pack(f"Erro ao abrir arquivo: {exc}")

    def _log_pack(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.pack_log_box.configure(state="normal")
        self.pack_log_box.insert("end", f"[{ts}] {msg}\n")
        self.pack_log_box.see("end")
        self.pack_log_box.configure(state="disabled")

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
