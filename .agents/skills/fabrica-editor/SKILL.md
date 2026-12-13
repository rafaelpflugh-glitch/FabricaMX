---
name: fabrica-editor
description: >-
  Skill profissional de edição de vídeos verticais 60fps (estilo Editor V1 / Remotion)
  da Fábrica TK, compatível com Antigravity e OpenCode (com modelos gratuitos como GLM 5.3 Flash / DeepSeek).
  Use quando quiser editar, animar ou renderizar Shorts virais (GTA VI por capítulo,
  Pokémon/Magic Pack Opening com preços reais, Quizzes rápidos ou Análises Musicais com callouts)
  usando Remotion + Voz Realista (Gemini Flash TTS / OmniVoice / Edge-TTS).
---

# Fábrica TK — Skill de Edição Pro (`fabrica-editor`)

Esta skill ensina o agente (no **Antigravity** ou no **OpenCode** com modelos gratuitos) a editar e renderizar vídeos verticais `1080x1920@60fps` de nível estúdio usando o estúdio **Remotion** (`remotion_studio/`) e o motor de voz **VoiceStudio** (`src/voice_studio.py`).

## 1. Arquitetura Disponível no Workspace

- **Estúdio Remotion 60fps:** `remotion_studio/`
  - `ViralShortPro` — Shorts cinematográficos com layout `framed_1x1` ou `fullscreen`, cabeçalho de canal com logo + selo azul, gancho animado (`spring()`), **legendas cinéticas palavra-por-palavra estilo CapCut/Hormozi**, **anotações técnicas educativas** (`annotations`, estilo *MusiciangoodsTV*), **avatar opcional no canto** (`avatarSrc`) e **SFX automáticos** (`whoosh`).
  - `TcgPackOpening` — Abertura de packs **Magic / Pokémon** estilo *ShortPocketMonster* com flip 3D (`rotateY`), brilho holográfico animado, **placar de lucro/prejuízo ao vivo**, carimbo de preço com bounce e explosão dourada em cartas raras + SFX (`ding` / `jackpot`).
  - `ViralQuizFast` — Quizzes/comparações de 10–18s estilo `@Pokepampz` com barra de contagem regressiva, grade 2×2 animada no beat e destaque da resposta.
- **Motor de Voz Realista + SFX:** `src/voice_studio.py`
  - Prioridade 1: **Gemini Flash TTS** (`gemini-3.8-flash-lite-tts` — voz humana expressiva grátis na chave AI Studio, sem precisar de GPU NVIDIA).
  - Prioridade 2: **OmniVoice Local** (`k2-fsa/OmniVoice` — caso esteja instalado localmente).
  - Fallback: **Edge-TTS** com `WordBoundary` exato.
- **Cartas Oficiais HD + Preços Reais (Grátis):** `src/tcg_fetcher.py` (Scryfall Magic API + Pokémon TCG API).
- **Ponte Python → Remotion:** `src/remotion_bridge.py`.
- **Logos dos 11 Canais:** `nichos/<nicho>/assets/branding/logo_<nicho>.png`.

## 2. Regras de Ouro de Edição Viral (OBRIGATÓRIAS)

1. **Clipe Primeiro, Roteiro Depois:**
   - Para **GTA VI** (*gameranx*, *T5G*, *IGN*) ou **Shark Tank / Tone Lab**, SEMPRE inspecione os `chapters` oficiais do YouTube (`yt-dlp --dump-single-json`) e selecione **1 único capítulo fechado de 45–85s**!
   - Baixe APENAS aquele capítulo em 1080p HD (`--download-sections *start-end`) e adapte a fala acompanhando exatamente a ordem visual daqueles segundos (100% coerência visual!).
2. **Gancho em 0–3 segundos:**
   - Nunca comece com saudações ("Fala galera"). Use `hookTitle` de 3–5 palavras em CAIXA ALTA com contraste máximo.
3. **Legendas Cinéticas Travadas:**
   - Máximo 3 palavras por bloco, fonte Impact/Arial Black com contorno preto 4px, cor da palavra ativa igual à cor de marca do canal (`#FF2ED1` Vice Radar, `#F59E0B` Timbre Bruto, `#10B981` Golazo MX, etc.).
4. **Identidade do Canal Sempre Presente:**
   - Sempre copie o logo circular de `nichos/<nicho>/assets/branding/logo_<nicho>.png` para o job do Remotion (`stage_asset_for_remotion`) e passe `channelName`, `channelHandle`, `logoSrc` e `accentColor`.
5. **Verificação Visual Antes de Entregar:**
   - Após renderizar o `.mp4`, extraia 1 ou 2 frames (`ffmpeg -ss 3 -i out.mp4 -frames:v 1 check.jpg`) e inspecione visualmente para garantir que nada cortou texto nem sobrepôs elementos.

## 3. Como Renderizar um Vídeo via CLI / Python

### A) Renderizar Pack Opening TCG (Magic ou Pokémon — custo R$ 0)
```python
from pathlib import Path
from src.tcg_fetcher import fetch_magic_booster_pack
from src.remotion_bridge import REMOTION_PUBLIC_JOBS, render_remotion_composition, stage_asset_for_remotion, stage_sfx_for_job
from src.voice_studio import synthesize_pro_voice
```
1. Chame `fetch_magic_booster_pack(tmp_dir, num_cards=5)` (ou `fetch_pokemon_booster_pack`).
2. Faça `stage_asset_for_remotion` para cada carta, para o logo do canal e para os SFX (`stage_sfx_for_job`).
3. Opcionalmente gere narração expressiva com `synthesize_pro_voice(...)`.
4. Chame `render_remotion_composition("TcgPackOpening", props, output_mp4)`.

### B) Renderizar Short Pro (GTA VI por Capítulo / Análise Musical / Corte)
1. Inspecione o vídeo fonte com `yt-dlp --dump-single-json` e escolha 1 capítulo (`55–75s`).
2. Baixe o recorte HD sem re-encodar (`download_video_hd(..., section=f"*{s}-{e}")`).
3. Gere a narração (`synthesize_pro_voice`) + lista de palavras `[{"text": ..., "start": ..., "end": ...}]`.
4. Monte `props` de `ViralShortPro` (com `segments`, `words`, `annotations`, `sfxWhooshSrc`, `logoSrc`) e chame `render_remotion_composition("ViralShortPro", props, output_mp4)`.

## 4. Como Rodar Esta Mesma Skill no OpenCode (Grátis, Economizando Créditos)

1. Instale o OpenCode (`npm install -g opencode-ai` ou via WSL conforme `opencode.ai/docs/windows-wsl`).
2. Abra o terminal na pasta `c:\Projetos\FabricaMX` e rode `opencode`.
3. Selecione um modelo gratuito (ex.: `GLM 5.3 Flash` ou `DeepSeek 4.1 Flash`).
4. Peça: *"Leia `.agents/skills/fabrica-editor/SKILL.md` e gere um Short `TcgPackOpening` de Magic (ou `ViralShortPro` do capítulo X deste link do YouTube) salvando em `nichos/gta_vi/output/`."*
