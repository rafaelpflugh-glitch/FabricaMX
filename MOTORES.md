# Versionamento de Motores — Fábrica TK

Este documento registra a linha de evolução dos motores editoriais de Shorts verticais (`9:16`) da Fábrica TK, permitindo evoluir formatos novos sem quebrar pipelines validados em produção.

---

## Motor v1 — `single_60s` (Estável / Congelado · Tag `v1.0-motor-pauta-unica-60s`)

- **Formato:** 1 notícia aprofundada em ~60–63s (ou modo adaptativo enxuto de 38–50s para notas curtas `< 1.200` chars).
- **Coleta Editorial (`src/sports_news_fetcher.py`):**
  - Buscas 2.0 multi-fonte (Google News RSS + Bing News RSS + DDGS) com whitelist Tier 1 / Tier 2 por liga/clube e balanceamento round-robin por domínio.
  - Bloqueio estrito de arquivos históricos (`Clausura`/`Apertura 2010..2024`, uso exclusivo de `datePublished`, nunca `dateModified`) e extração limpa de `og:image` / `article_images` restrita ao corpo real da matéria (sem cards laterais/relacionados).
  - Memória anti-repetição (`already_covered_recent`) filtrando stop-words do clube, anos e técnicos/dirigentes fixos.
- **Inteligência Visual & Mídia (`src/entity_photo_resolver.py`, `src/video_broll_fetcher.py`, `src/sports_viral_engine.py`):**
  - Mix híbrido real (~50% fotos editoriais/personalidades verificadas em Ken Burns + ~50% vídeo B-Roll 9:16 auditado).
  - Auditoria Vision em lote unificada em **`gemini-3-flash-preview`** (com fallback automático na família `3.x Flash`).
  - Detecção de clube externo para alvos de mercado/rivais, alinhamento exato de `subject_name` ao beat falado, trava de tom emocional em beats de derrota/lesão/luto, validação OpenCV de `videoStartOffsetSec` e cooldown calibrado nos últimos **2 vídeos** do clube.
- **Voz, Legendas & Renderização (`src/voice_studio.py`, `remotion_studio/src/compositions/SportsViral65s.tsx`):**
  - Narração contínua única via Gemini Flash TTS + alinhamento de palavras via `faster-whisper` + exportação automática de `.srt` sincronizado.
  - Duração exata (`Math.ceil((audioDurationSec + 0.45) * fps)`), abertura split-screen (quando há entidade verificada no Beat #01), `Versus Card`, `visual_callout` (`stat_badge` / `list_marker`) e micro-SFX sutis.
- **Porteiro Multimodal (`src/video_qa_reviewer.py`):**
  - Auditor **Olho Clínico** (`gemini-3-flash-preview`) com revisão de áudio, legendas, fidelidade factual, espanhol/gênero (`La Máquina bicampeona`), tom emocional, deduplicação de apontamentos, separação de defeitos de vídeo vs. metadados e trava contra excesso de mídia em cooldown.
- **Fluxo de Publicação (`app.py`, `src/phone_mirror.py`, `src/youtube_analytics_monitor.py`):**
  - Stepper em 3 passos (`Escolher Pauta` → `Produção` → `Revisar & Publicar`), atalhos isolados por clube (`YouTube Studio`, `Panorama`, `TikTok Studio`, `Perfil TikTok`), controle discreto do celular via `scrcpy`/`adb` (`Celular` e `Enviar p/ Celular`) e aba unificada `Métricas` (`YouTube` | `TikTok` | `Consolidado`).

---

## Motor v2 — `giro_3x20s` (Próxima Fase · Em Planejamento)

- **Objetivo:** elevar a retenção média de ~54% para **75%+** atacando a queda típica nos 25–35s com resets completos de assunto e estímulo visual.
- **Formato:** **3 notícias rápidas em ~50–60s** (bloco de abertura com loop aberto + 3 blocos curtos de ~14–18s cada):
  - **Gancho (0–3s):** promessa de 3 bombas do dia com *open loop* apontando para a notícia #3 como a principal.
  - **Bloco `01` (Notícia 1):** fato rápido de aquecimento (treino, data, bastidor curto) com `list_marker` dedicado (`01 · ...`).
  - **Bloco `02` (Notícia 2):** rivalidade ou número de impacto (`02 · ...`).
  - **Bloco `03` (Notícia 3):** a bomba principal do dia (fichaje, saída ou polêmica com valor) + **CTA único e polarizado** no encerramento focado exclusivamente na notícia #3.
- **Arquitetura prevista (preservando o Motor v1 intacto):**
  - Isolamento estrito de mídia por `block_index` (entidades, `article_images` e fotos editoriais da notícia 1 nunca vazam para os blocos 2 ou 3).
  - Seleção de 3 pautas no Passo 1 com opção de gerar como **1 vídeo `Giro 3×20s`** (em vez de 3 vídeos individuais do Motor v1).
  - Coexistência limpa entre `single_60s` (Slot 1) e `giro_3x20s` (Slot 2) para comparação direta na aba `Métricas`.
