"""Fábrica TK — TCG Doc Studio (YouTube Longo 16:9 EN-US + Short 9:16 45s).

Interface linear cirúrgica em 4 passos:
1. Pauta & Roteiro Investigativo (Gemini Flash + 3 prompts Veo 3 + metadados YouTube)
2. Cartas Oficiais HD (TCGdex / Scryfall) + Pasta de Clipes Google Flow (`hook_1..3.mp4`)
3. Narração Sincronizada Bloco-a-Bloco (`Charon` / `Puck`) + `timeline.json`
4. Renderização Motion Graphics 16:9 (Remotion) + Exportação 1-clique do Short 9:16 (45s)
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

# Paleta Editorial Dark Documentary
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

    def __init__(self, master: TcgDocStudioApp) -> None:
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
        self.app._log("Configuração da Gemini API salva!")
        self.destroy()


class TcgDocStudioApp(ctk.CTk):
    """Interface cirúrgica em 4 passos para Mini-Documentários TCG 16:9 (EN-US) + Short 9:16."""

    def __init__(self) -> None:
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Fábrica TK — TCG Doc Studio (16:9 EN-US)")
        self.geometry("1120x720")
        self.minsize(1020, 660)
        self.configure(fg_color=BG_APP)

        self.global_cfg: dict[str, Any] = load_config()
        self.current_project_dir: Path | None = None
        self.current_script: dict[str, Any] | None = None
        self.last_doc_mp4: Path | None = None
        self.last_short_mp4: Path | None = None
        self.is_busy = False

        self._build_ui()
        self._load_existing_projects()
        self._log("TCG Doc Studio pronto! Siga os 4 passos na coluna esquerda (Piloto 60s ou Completo 8–11 min).")

    # ==================== INTERFACE ====================
    def _build_ui(self) -> None:
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # TOP BAR
        top = ctk.CTkFrame(self, fg_color=BG_PANEL, corner_radius=0, height=58)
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
            text="TCG DOC 16:9",
            font=ctk.CTkFont(family="Consolas", size=12, weight="bold"),
            text_color=GOLD,
            fg_color=BG_CARD,
            corner_radius=6,
            padx=9,
            pady=3,
        ).pack(side="left", padx=(10, 18))

        ctk.CTkLabel(
            left_brand, text="Projeto:", font=ctk.CTkFont(size=12, weight="bold"), text_color=TEXT_MUTED
        ).pack(side="left", padx=(0, 6))

        self.project_var = ctk.StringVar(value="(Novo Projeto)")
        self.project_menu = ctk.CTkOptionMenu(
            left_brand,
            values=["(Novo Projeto)"],
            variable=self.project_var,
            command=self._on_project_selected,
            fg_color=BG_INPUT,
            button_color=CYAN_DARK,
            width=260,
            height=32,
        )
        self.project_menu.pack(side="left")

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
            text="📁 Pasta Projeto",
            width=122,
            height=32,
            fg_color=BG_CARD,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_project_folder,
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

        # CORPO PRINCIPAL (2 COLUNAS LIMPAS)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=16, pady=14)
        body.grid_columnconfigure(0, weight=0, minsize=465)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # ==================== COLUNA ESQUERDA: FLUXO LINEAR EM 4 PASSOS ====================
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
            height=34,
        )
        self.topic_entry.insert(0, SUGGESTED_TOPICS[0])
        self.topic_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            topic_row,
            text="🎲",
            width=36,
            height=34,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            command=self._random_topic,
        ).grid(row=0, column=1)

        opt1 = ctk.CTkFrame(c1, fg_color="transparent")
        opt1.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 8))
        opt1.grid_columnconfigure(0, weight=1)
        opt1.grid_columnconfigure(1, weight=1)

        self.game_var = ctk.StringVar(value="Ambos")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Pokémon", "Magic", "Ambos"],
            variable=self.game_var,
            height=30,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.len_var = ctk.StringVar(value="Piloto 60s")
        ctk.CTkSegmentedButton(
            opt1,
            values=["Piloto 60s", "Full 8–11m"],
            variable=self.len_var,
            height=30,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=1, sticky="ew", padx=(5, 0))

        self.btn_step1 = ctk.CTkButton(
            c1,
            text="1. Gerar Roteiro + 3 Prompts Veo 3",
            height=36,
            fg_color=CYAN_DARK,
            hover_color=CYAN,
            text_color="#041219",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step1,
        )
        self.btn_step1.grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))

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
        row2.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        row2.grid_columnconfigure(0, weight=1)

        self.btn_step2 = ctk.CTkButton(
            row2,
            text="2. Baixar Cartas HD",
            height=34,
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
            height=34,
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
            height=34,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            command=self._refresh_flow_status,
        ).grid(row=0, column=2)

        # PASSO 3
        c3 = self._step_card(left, "PASSO 3 • NARRAÇÃO SINCRONIZADA (GEMINI TTS)", row=2)
        row3 = ctk.CTkFrame(c3, fg_color="transparent")
        row3.grid(row=1, column=0, sticky="ew", padx=12, pady=(4, 10))
        row3.grid_columnconfigure(0, weight=1)
        row3.grid_columnconfigure(1, weight=1)

        self.voice_var = ctk.StringVar(value="Charon (Grave)")
        ctk.CTkSegmentedButton(
            row3,
            values=["Charon (Grave)", "Puck (Dinâmico)"],
            variable=self.voice_var,
            height=34,
            fg_color=BG_INPUT,
            selected_color=CYAN_DARK,
            font=ctk.CTkFont(size=11, weight="bold"),
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.btn_step3 = ctk.CTkButton(
            row3,
            text="3. Gerar Voz & Timeline",
            height=34,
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
            height=46,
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
            height=36,
            corner_radius=10,
            fg_color=BG_PANEL,
            hover_color=BORDER,
            border_width=1.5,
            border_color=GOLD,
            text_color=GOLD,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._run_step4_short,
        )
        self.btn_step4_short.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))

        # ==================== COLUNA DIREITA: PROMPTS VEO, ROTEIRO, METADADOS & SAÍDA ====================
        right = ctk.CTkFrame(body, fg_color=BG_PANEL, corner_radius=14, border_width=1, border_color=BORDER)
        right.grid(row=0, column=1, sticky="nsew")
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        # Barra de Progresso + Botões de Reprodução
        prog = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        prog.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 10))
        prog.grid_columnconfigure(0, weight=1)

        st_row = ctk.CTkFrame(prog, fg_color="transparent")
        st_row.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 4))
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
        self.progress_bar.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))

        play_row = ctk.CTkFrame(prog, fg_color="transparent")
        play_row.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        for col in range(3):
            play_row.grid_columnconfigure(col, weight=1)

        self.btn_play_doc = ctk.CTkButton(
            play_row,
            text="▶ Assistir 16:9",
            height=32,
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
            height=32,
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
            height=32,
            fg_color=BG_INPUT,
            hover_color=BORDER,
            border_width=1,
            border_color=BORDER,
            font=ctk.CTkFont(size=12, weight="bold"),
            state="disabled",
            command=self._copy_youtube_metadata,
        )
        self.btn_copy_meta.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        # Abas do Painel de Inspeção (Prompts Veo 3 | Roteiro & Cenas | Metadados YouTube)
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
        tabs.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))

        t_veo = tabs.add("🎥 3 Prompts Veo 3")
        t_script = tabs.add("📜 Roteiro & Cenas")
        t_meta = tabs.add("📈 Metadados YouTube")

        # Conteúdo da aba 3 Prompts Veo 3 (com botão copiar individual!)
        t_veo.grid_columnconfigure(0, weight=1)
        self.veo_boxes: list[ctk.CTkTextbox] = []
        for i in range(3):
            hdr = ctk.CTkFrame(t_veo, fg_color="transparent")
            hdr.grid(row=i * 2, column=0, sticky="ew", padx=8, pady=(6 if i == 0 else 8, 2))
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
                t_veo,
                height=62,
                fg_color=BG_INPUT,
                text_color=TEXT_MAIN,
                font=ctk.CTkFont(size=11),
                wrap="word",
            )
            box.grid(row=i * 2 + 1, column=0, sticky="ew", padx=8)
            box.insert("1.0", "Gere o Passo 1 para ver o prompt cinematográfico pronto do Google Flow / Veo 3.")
            box.configure(state="disabled")
            self.veo_boxes.append(box)

        # Conteúdo da aba Roteiro & Cenas
        t_script.grid_columnconfigure(0, weight=1)
        t_script.grid_rowconfigure(0, weight=1)
        self.script_box = ctk.CTkTextbox(
            t_script, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=12), wrap="word"
        )
        self.script_box.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.script_box.configure(state="disabled")

        # Conteúdo da aba Metadados YouTube
        t_meta.grid_columnconfigure(0, weight=1)
        t_meta.grid_rowconfigure(0, weight=1)
        self.meta_box = ctk.CTkTextbox(
            t_meta, fg_color=BG_INPUT, text_color=TEXT_MAIN, font=ctk.CTkFont(size=12), wrap="word"
        )
        self.meta_box.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.meta_box.configure(state="disabled")

        # Log compacto embaixo
        log_card = ctk.CTkFrame(right, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        log_card.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 14))
        log_card.grid_columnconfigure(0, weight=1)
        self.log_box = ctk.CTkTextbox(
            log_card,
            height=96,
            fg_color="#05070C",
            text_color="#94A3B8",
            font=ctk.CTkFont(family="Consolas", size=11),
            wrap="word",
        )
        self.log_box.grid(row=0, column=0, sticky="ew", padx=8, pady=8)
        self.log_box.configure(state="disabled")

    def _step_card(self, parent: Any, title: str, row: int) -> ctk.CTkFrame:
        card = ctk.CTkFrame(parent, fg_color=BG_CARD, corner_radius=10, border_width=1, border_color=BORDER)
        card.grid(row=row, column=0, sticky="ew", padx=14, pady=(12 if row == 0 else 8, 2))
        card.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            card,
            text=title,
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=GOLD,
            anchor="w",
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(8, 2))
        return card

    # ==================== PROJETOS & ESTADO ====================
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
            "3 TÍTULOS DE ALTO CTR:",
            *[f"  {i+1}. {t}" for i, t in enumerate(ym.get("titles") or [])],
            "",
            "PROMPT DE THUMBNAIL (WHISK / IMAGEN):",
            str(ym.get("thumbnail_prompt") or ""),
            "",
            "DESCRIÇÃO OTIMIZADA (EN-US + AFILIADOS):",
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

    # ==================== AÇÕES DOS 4 PASSOS ====================
    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self.is_busy = busy
        st = "disabled" if busy else "normal"
        for btn in (self.btn_step1, self.btn_step2, self.btn_step3, self.btn_step4_doc, self.btn_step4_short):
            btn.configure(state=st)
        if status_text:
            self.status_label.configure(text=status_text)

    def _set_progress(self, ratio: float, label: str) -> None:
        self.progress_bar.set(max(0.0, min(1.0, ratio)))
        self.pct_label.configure(text=f"{int(round(ratio * 100))}%")
        self.status_label.configure(text=label)

    def _run_bg(self, label: str, fn: Any, on_ok: Any) -> None:
        if self.is_busy:
            return
        self._set_busy(True, label)
        self._set_progress(0.04, label)

        def _worker() -> None:
            try:
                res = fn()
                self.after(0, lambda r=res: self._finish_ok(r, on_ok))
            except Exception as exc:
                self.after(0, lambda e=str(exc): self._finish_err(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_ok(self, res: Any, on_ok: Any) -> None:
        self._set_busy(False)
        on_ok(res)

    def _finish_err(self, err: str) -> None:
        self._set_busy(False, "Erro — veja o log abaixo")
        self._log(f"ERRO: {err}")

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
                log_cb=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_progress(p, lbl)),
            )

        def _done(res: tuple[Path, dict[str, Any]]) -> None:
            pdir, data = res
            self._load_existing_projects()
            self._open_project(pdir)
            self._set_progress(1.0, f"Passo 1 OK! {len(data['scenes'])} cenas prontas.")

        self._run_bg("Passo 1: Gerando roteiro + prompts Veo 3...", _work, _done)

    def _run_step2(self) -> None:
        if not self.current_project_dir:
            self._log("Execute o Passo 1 primeiro para criar um projeto.")
            return
        pdir = self.current_project_dir

        def _work() -> dict[str, Any]:
            return step2_fetch_assets(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_progress(p, lbl)),
            )

        def _done(res: dict[str, Any]) -> None:
            self._refresh_flow_status()
            self._set_progress(1.0, f"Passo 2 OK! {len(res.get('cards') or {})} carta(s) HD baixadas.")

        self._run_bg("Passo 2: Baixando cartas oficiais em HD...", _work, _done)

    def _run_step3(self) -> None:
        if not self.current_project_dir:
            self._log("Execute o Passo 1 primeiro.")
            return
        pdir = self.current_project_dir
        v_choice = "doc_charon" if "Charon" in self.voice_var.get() else "doc_puck"

        def _work() -> dict[str, Any]:
            return step3_generate_narration(
                project_dir=pdir,
                voice_choice=v_choice,
                config=self.global_cfg,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_progress(p, lbl)),
            )

        def _done(tl: dict[str, Any]) -> None:
            self._set_progress(1.0, f"Passo 3 OK! Áudio sincronizado ({tl['totalDurationSec']:.1f}s).")

        self._run_bg("Passo 3: Gerando narração bloco-a-bloco...", _work, _done)

    def _run_step4_doc(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log("Execute os Passos 1, 2 e 3 antes de renderizar!")
            return
        pdir = self.current_project_dir

        def _work() -> Path:
            return step4_render_documentary_16x9(
                project_dir=pdir,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_progress(p, lbl)),
            )

        def _done(mp4: Path) -> None:
            self.last_doc_mp4 = mp4
            self.btn_play_doc.configure(state="normal")
            self._set_progress(1.0, f"Documentário 16:9 pronto: {mp4.name}")

        self._run_bg("Passo 4: Renderizando Documentário 16:9...", _work, _done)

    def _run_step4_short(self) -> None:
        if not self.current_project_dir or not (self.current_project_dir / "audio" / "timeline.json").exists():
            self._log("Execute os Passos 1, 2 e 3 antes de exportar o Short!")
            return
        pdir = self.current_project_dir

        def _work() -> Path:
            return step4_export_short_9x16(
                project_dir=pdir,
                duration_sec=45.0,
                log_cb=lambda m: self.after(0, lambda msg=m: self._log(msg)),
                progress_cb=lambda r, l: self.after(0, lambda p=r, lbl=l: self._set_progress(p, lbl)),
            )

        def _done(mp4: Path) -> None:
            self.last_short_mp4 = mp4
            self.btn_play_short.configure(state="normal")
            self._set_progress(1.0, f"Short 9:16 (45s) pronto: {mp4.name}")

        self._run_bg("Exportando Short de chamada 9:16 (45s)...", _work, _done)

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
            self._log(f"Prompt Veo 3 #{idx+1} copiado! Cole no Google Flow e salve como hook_{idx+1}.mp4.")

    def _copy_youtube_metadata(self) -> None:
        if not self.current_project_dir:
            return
        txt = self.current_project_dir / "output" / "youtube_metadata.txt"
        if txt.exists():
            self.clipboard_clear()
            self.clipboard_append(txt.read_text(encoding="utf-8"))
            self._log("Metadados YouTube (3 títulos, descrição com afiliados e prompt de capa) copiados!")

    def _open_url(self, url: str) -> None:
        webbrowser.open(url)
        self._log(f"Abrindo {url}...")

    def _open_folder(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            self._log(f"Erro ao abrir pasta: {exc}")

    def _open_project_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir)
        else:
            self._open_folder(Path("projects").resolve())

    def _open_flow_folder(self) -> None:
        if self.current_project_dir:
            self._open_folder(self.current_project_dir / "flow_clips")
        else:
            self._log("Crie um projeto no Passo 1 primeiro para abrir flow_clips/.")

    def _open_file(self, path: Path | None) -> None:
        if path and path.exists():
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
            except Exception as exc:
                self._log(f"Erro ao abrir arquivo: {exc}")

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{ts}] {msg}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")


def main() -> None:
    app = TcgDocStudioApp()
    app.mainloop()


if __name__ == "__main__":
    main()
