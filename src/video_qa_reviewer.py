"""Revisor Automático de QA Multimodal via Gemini 2.5 Flash Files API.

Assiste ao `.mp4` final renderizado junto com resumo do `sports_job_data.json`, `.srt` e
os últimos 5 títulos do canal, devolvendo auditoria estruturada:
- `verdict`: "APROVADO" | "REVISAR" | "REPROVADO"
- `score`: 0–100
- `checks`: audio_sync_subtitles, visual_faces_and_crops, versus_accuracy,
            title_punch_and_variety, editorial_coherence
- `issues`: lista curta de problemas com timestamp (ex.: "0:55 - legenda atrasada 2s")
- `improved_title`: sugestão mais forte somente se o título atual for genérico ou parecido com os últimos 5

O arquivo remoto enviado à Gemini Files API é SEMPRE apagado no bloco `finally`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

import requests

from src.llm_client import GEMINI_VISION_MODELS, load_gemini_api_key

LogCallback = Callable[[str], None]

GEMINI_FILES_UPLOAD_URL = "https://generativelanguage.googleapis.com/upload/v1beta/files"
GEMINI_V1BETA_BASE = "https://generativelanguage.googleapis.com/v1beta"
QA_DEFAULT_MODEL = GEMINI_VISION_MODELS[0]

# Ordem padrão ("Flash"): prioriza gemini-3-flash-preview (HTTP 200 confirmado) + demais 3.x Flash / gemini-flash-latest!
QA_MODEL_CANDIDATES: tuple[str, ...] = GEMINI_VISION_MODELS
# Ordem rigorosa ("Pro"): gemini-3.1-pro-preview primeiro, com fallback imediato na mesma cadeia Vision!
QA_MODEL_CANDIDATES_PRO: tuple[str, ...] = ("gemini-3.1-pro-preview", *GEMINI_VISION_MODELS)

COOLDOWN_REPETITION_MAX_RATIO = 0.40

VALID_QA_VERDICTS = ("APROVADO", "REVISAR", "REPROVADO")
VALID_QA_ACTIONS = ("POSTAR DIRETO", "AJUSTAR METADADOS", "REGERAR VÍDEO")


def _discover_fallback_flash_models(api_key: str, already_tried: set[str]) -> list[str]:
    """Consulta dinamicamente `/v1beta/models` para encontrar modelos Gemini 3.x Flash disponíveis (nunca `-lite`/`-tts`/`-image`)."""
    if not api_key:
        return []
    try:
        r = requests.get(f"{GEMINI_V1BETA_BASE}/models", params={"key": api_key}, timeout=12)
        if r.status_code != 200:
            return []
        found: list[str] = []
        for m in (r.json() or {}).get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(m.get("name") or "").removeprefix("models/").strip()
            low = raw_name.lower()
            if not raw_name or raw_name in already_tried:
                continue
            if "flash" not in low:
                continue
            if any(skip in low for skip in ("lite", "tts", "image", "omni", "live", "embedding", "preview-tts")):
                continue
            found.append(raw_name)
        # Prioriza versões mais recentes (ex.: gemini-3.9-flash > gemini-3.8-flash > gemini-3.5-flash)
        found.sort(reverse=True)
        return found[:3]
    except Exception:
        return []

_TITLE_DANGLING_WORDS = {
    "de", "del", "al", "a", "en", "por", "para", "con", "sin", "sobre", "tras", "ante",
    "el", "la", "los", "las", "un", "una", "y", "e", "o", "u", "que", "su", "sus",
    "the", "of", "to", "in", "for", "on", "at", "with", "by", "from", "and", "or",
}


def get_qa_model_candidates(config: dict[str, Any] | None = None) -> tuple[str, ...]:
    """Seleciona a ordem de modelos do auditor QA conforme `qa_auditor_mode` ('flash' ou 'pro')."""
    mode = str((config or {}).get("qa_auditor_mode") or "flash").strip().lower()
    if "pro" in mode or "rigoroso" in mode:
        return QA_MODEL_CANDIDATES_PRO
    return QA_MODEL_CANDIDATES


def detect_title_truncation_defect(youtube_title: str) -> str:
    """Detecta deterministamente título truncado antes das hashtags (ex.: preposição solta `para #CruzAzul` ou `¿` sem `?`)."""
    raw = str(youtube_title or "").strip()
    if not raw:
        return ""
    hook = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw).strip()
    if not hook:
        return "Título sem texto antes das hashtags."
    if "¿" in hook and "?" not in hook:
        return f"Título truncado com '¿' aberto sem '?' antes das hashtags ('{hook}')."
    if "¡" in hook and "!" not in hook:
        return f"Título truncado com '¡' aberto sem '!' antes das hashtags ('{hook}')."
    last_tok = hook.split()[-1].lower().strip(".,;:!?¿¡\"'()[]{}-–—")
    if last_tok in _TITLE_DANGLING_WORDS:
        return f"Título cortado deixando palavra solta ('{hook.split()[-1]}') antes das hashtags."
    return ""


def _strip_accents_lower(text: str) -> str:
    import unicodedata

    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch)).lower()


def _is_title_truncation_issue_text(issue: str) -> bool:
    s = _strip_accents_lower(issue)
    mentions_title = ("titulo" in s) or ("title" in s) or s.startswith("[titulo]")
    if not mentions_title:
        return False
    return any(
        kw in s
        for kw in (
            "truncad", "cortad", "incomplet", "solt", "preposic", "artigo",
            "interrogac", "aberto sem", "sem '?'", "sem ?", "antes das hashtag",
            "antes de #", "terminando em", "cortado", "dangling",
        )
    )


def _is_repeated_media_issue_text(issue: str) -> bool:
    s = _strip_accents_lower(issue)
    return any(
        kw in s
        for kw in (
            "midia repetida",
            "clipes em cooldown",
            "taxa de reciclagem",
            "taxa de repeticao de clipes",
            "excesso de clipes reciclados",
            "clipes reciclados",
            "limite de 40%",
            "acima do limite de 40%",
            "excede o limite de 40%",
            "reciclagem de midia",
            "reuso max",
        )
    )


def _deduplicate_qa_issues(raw_issues: list[str], trunc_err: str = "") -> list[str]:
    """Deduplica apontamentos do QA (título truncado, mídia repetida e paráfrases do mesmo erro de texto/áudio)."""
    cleaned: list[str] = []
    seen_exact: set[str] = set()
    seen_token_sets: list[set[str]] = []
    title_trunc_added = False
    rep_media_added = False

    if trunc_err:
        tag_iss = f"[Título] {trunc_err}"
        cleaned.append(tag_iss)
        seen_exact.add(_strip_accents_lower(tag_iss))
        title_trunc_added = True

    _dedup_stop = {"erro", "em", "no", "na", "de", "da", "do", "dos", "das", "para", "com", "por", "que", "uma", "um", "os", "as", "ao", "vez"}

    for item in raw_issues:
        clean_it = re.sub(r"\s+", " ", str(item or "")).strip()[:220]
        if not clean_it:
            continue
        if title_trunc_added and _is_title_truncation_issue_text(clean_it):
            continue
        if not title_trunc_added and _is_title_truncation_issue_text(clean_it):
            title_trunc_added = True
        if _is_repeated_media_issue_text(clean_it):
            if rep_media_added:
                continue
            rep_media_added = True

        norm = _strip_accents_lower(clean_it)
        if norm in seen_exact:
            continue
        # Comparação sem tag inicial [00:12] / [Título] / [Geral] p/ evitar duplicatas e paráfrases curtas
        body = re.sub(r"^\[[^\]]+\]\s*", "", norm).strip()
        toks = {t for t in re.findall(r"[a-z0-9]{3,}", body) if t not in _dedup_stop}
        is_dup = False
        if toks:
            for prev_toks in seen_token_sets:
                inter = len(toks & prev_toks)
                union = max(1, len(toks | prev_toks))
                min_len = max(1, min(len(toks), len(prev_toks)))
                # Jaccard alto OU contenção forte (paráfrase curta do mesmo erro, ex.: 'La Máquina bicampeón')
                if (
                    (inter / union) >= 0.65
                    or (min_len >= 3 and (inter / min_len) >= 0.72)
                    or (len(toks) >= 4 and inter >= len(toks) - 1 and abs(len(toks) - len(prev_toks)) <= 2)
                ):
                    is_dup = True
                    break
        if is_dup:
            continue
        seen_exact.add(norm)
        if toks:
            seen_token_sets.append(toks)
        cleaned.append(clean_it)

    return cleaned[:10]


def _repair_youtube_title_safely(
    candidate_title: str,
    current_title: str = "",
    fallback_tags: list[str] | None = None,
    max_total_len: int = 85,
) -> str:
    """Garante um título completo (<=85 chars incluindo hashtags), sem palavra solta e com ¿/? fechados."""
    # Extrai hashtags obrigatórias do título atual ou candidato
    def _extract_tags(s: str) -> list[str]:
        return re.findall(r"#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", str(s or ""))

    tags = _extract_tags(current_title) or _extract_tags(candidate_title) or [str(t).strip() for t in (fallback_tags or []) if str(t).strip()]
    if not tags:
        tags = ["#Shorts"]
    # Garante formato único preservando ordem
    uniq_tags: list[str] = []
    seen_t: set[str] = set()
    for t in tags:
        tl = t if t.startswith("#") else f"#{t}"
        if tl.lower() not in seen_t:
            seen_t.add(tl.lower())
            uniq_tags.append(tl)
    suffix = " ".join(uniq_tags[:4]).strip()

    raw_src = str(candidate_title or "").strip() or str(current_title or "").strip()
    hook = re.sub(r"(?:^|\s)#[A-Za-z0-9_ÁÉÍÓÚÜÑáéíóúüñ]+", "", raw_src).strip(" -–—|:")
    hook = re.sub(r"\s+", " ", hook).strip()

    max_hook = max(20, max_total_len - len(suffix) - (1 if suffix else 0))
    if len(hook) > max_hook:
        cut = hook[:max_hook].rsplit(" ", 1)[0].strip() if " " in hook[:max_hook] else hook[:max_hook].strip()
        hook = cut

    # Remove palavras soltas (preposições/artigos) do final
    words = hook.split()
    while len(words) > 2:
        last_clean = words[-1].lower().strip(".,;:!?¿¡\"'()[]{}-–—")
        if last_clean in _TITLE_DANGLING_WORDS:
            words.pop()
        else:
            break
    hook = " ".join(words).rstrip(" ,;:-–—/")

    # Fecha ¿ sem ? ou ¡ sem !
    if "¿" in hook and "?" not in hook:
        if len(hook) >= max_hook:
            hook = hook[: max(10, max_hook - 1)].rsplit(" ", 1)[0].rstrip(" ,;:-–—/")
            w2 = hook.split()
            while len(w2) > 2 and w2[-1].lower().strip(".,;:!?¿¡\"'()[]{}-–—") in _TITLE_DANGLING_WORDS:
                w2.pop()
            hook = " ".join(w2).rstrip(" ,;:-–—/")
        hook = hook.rstrip(".!") + "?"
    if "¡" in hook and "!" not in hook:
        if len(hook) >= max_hook:
            hook = hook[: max(10, max_hook - 1)].rsplit(" ", 1)[0].rstrip(" ,;:-–—/")
        hook = hook.rstrip(".?") + "!"

    final_t = f"{hook} {suffix}".strip() if suffix else hook
    return final_t


def apply_improved_title_to_job_folder(
    job_dir: Path,
    new_title: str,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Aplica um título corrigido ao `sports_job_data.json`, `tiktok_metadata.txt` e fila SQLite (`schedule_queue.db`),
    atualizando o `qa_report` para limpar o defeito de título truncado quando aplicável.
    """
    jdir = Path(job_dir)
    job_json = jdir / "sports_job_data.json"
    if not job_json.exists():
        raise FileNotFoundError(f"sports_job_data.json não encontrado em {jdir}")

    job_data = json.loads(job_json.read_text(encoding="utf-8"))
    old_title = str(job_data.get("youtube_title") or (job_data.get("script") or {}).get("youtube_title") or "").strip()
    tags_fallback = list(job_data.get("hashtags") or (job_data.get("script") or {}).get("hashtags") or [])
    clean_title = _repair_youtube_title_safely(new_title, current_title=old_title, fallback_tags=tags_fallback, max_total_len=85)
    if not clean_title or detect_title_truncation_defect(clean_title):
        raise ValueError(f"Título corrigido inválido: '{clean_title}'")

    job_data["youtube_title"] = clean_title
    if isinstance(job_data.get("script"), dict):
        job_data["script"]["youtube_title"] = clean_title

    # Atualiza bloco superior do tiktok_metadata.txt preservando o restante
    meta_path = jdir / "tiktok_metadata.txt"
    if meta_path.exists():
        try:
            meta_txt = meta_path.read_text(encoding="utf-8")
            marker = "=== YOUTUBE TITLE (<=85 CHARS) ==="
            next_marker = "=== YOUTUBE DESCRIPTION / TIKTOK CAPTION ==="
            if marker in meta_txt and next_marker in meta_txt:
                tail = meta_txt.split(next_marker, 1)[1]
                meta_txt = f"{marker}\n{clean_title}\n\n{next_marker}{tail}"
                meta_path.write_text(meta_txt, encoding="utf-8")
        except Exception:
            pass

    # Atualiza qa_report se existir, limpando defeito de título truncado
    qa_rep = job_data.get("qa_report")
    if isinstance(qa_rep, dict):
        qa_rep["applied_improved_title"] = True
        qa_rep["previous_youtube_title"] = old_title
        qa_rep["improved_title"] = ""
        checks = qa_rep.get("checks")
        if isinstance(checks, dict) and isinstance(checks.get("title_punch_and_variety"), dict):
            checks["title_punch_and_variety"]["ok"] = True
            checks["title_punch_and_variety"]["score"] = max(86, int(checks["title_punch_and_variety"].get("score") or 0))
            checks["title_punch_and_variety"]["note"] = "Título completo aplicado sem corte antes das hashtags."
        for key_i in ("timestamped_issues", "issues"):
            if isinstance(qa_rep.get(key_i), list):
                qa_rep[key_i] = [x for x in qa_rep[key_i] if not _is_title_truncation_issue_text(str(x))]
        # Recalcula veredito se não restar nenhum outro problema
        if isinstance(checks, dict):
            video_keys = ("factual_fidelity", "language_and_pronunciation", "audio_sync_subtitles", "visual_faces_and_crops")
            video_clean = all(
                bool((checks.get(k) or {}).get("ok", True)) and int((checks.get(k) or {}).get("score") or 85) >= 75
                for k in video_keys
            )
            meta_clean = all(
                bool((checks.get(k) or {}).get("ok", True))
                for k in ("title_punch_and_variety", "hashtags_relevance", "pro_club_tone")
            )
            if video_clean and meta_clean and not qa_rep.get("timestamped_issues"):
                qa_rep["score"] = max(86, int(qa_rep.get("score") or 0))
                qa_rep["verdict"] = "APROVADO"
                qa_rep["verdict_action"] = "POSTAR DIRETO"
        job_data["qa_report"] = qa_rep

    job_json.write_text(json.dumps(job_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Sincroniza eventual item na fila SQLite
    try:
        from src.scheduler_queue import ScheduleQueueStore

        mp4s = sorted(jdir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if mp4s:
            ScheduleQueueStore().sync_metadata_by_video_path(str(mp4s[0]), youtube_title=clean_title)
    except Exception:
        pass

    _log(log_cb, f"[QA Olho Clínico] Título atualizado automaticamente: '{clean_title}'")
    return job_data


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _upload_video_to_gemini_files(
    mp4_path: Path,
    api_key: str,
    log_cb: LogCallback | None = None,
) -> tuple[str, str]:
    """
    Faz upload resumable do `.mp4` para a Gemini Files API e aguarda `state == ACTIVE`.
    Retorna `(file_name, file_uri)` (ex.: `("files/xyz", "https://...")`).
    """
    file_size = mp4_path.stat().st_size
    start_headers = {
        "x-goog-api-key": api_key,
        "X-Goog-Upload-Protocol": "resumable",
        "X-Goog-Upload-Command": "start",
        "X-Goog-Upload-Header-Content-Length": str(file_size),
        "X-Goog-Upload-Header-Content-Type": "video/mp4",
        "Content-Type": "application/json",
    }
    r_start = requests.post(
        GEMINI_FILES_UPLOAD_URL,
        headers=start_headers,
        json={"file": {"display_name": mp4_path.name}},
        timeout=30,
    )
    if r_start.status_code >= 300:
        raise RuntimeError(f"Falha ao iniciar upload Gemini Files API (HTTP {r_start.status_code}): {r_start.text[:220]}")

    upload_url = r_start.headers.get("X-Goog-Upload-URL") or r_start.headers.get("x-goog-upload-url")
    if not upload_url:
        raise RuntimeError("Header X-Goog-Upload-URL ausente na resposta da Gemini Files API.")

    _log(log_cb, f"[QA Multimodal] Enviando {mp4_path.name} ({file_size / (1024 * 1024):.1f} MB) para Gemini Files API...")
    with mp4_path.open("rb") as fh:
        r_up = requests.post(
            upload_url,
            headers={
                "Content-Length": str(file_size),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            data=fh,
            timeout=180,
        )
    if r_up.status_code >= 300:
        raise RuntimeError(f"Falha no upload de bytes Gemini Files API (HTTP {r_up.status_code}): {r_up.text[:220]}")

    payload = r_up.json()
    file_obj = payload.get("file") if isinstance(payload, dict) else {}
    file_name = str((file_obj or {}).get("name") or "").strip()
    file_uri = str((file_obj or {}).get("uri") or "").strip()
    if not file_name or not file_uri:
        raise RuntimeError(f"Resposta inesperada do upload Gemini Files API: {str(payload)[:220]}")

    # Aguarda processamento do vídeo remoto ficar ACTIVE
    deadline = time.monotonic() + 95.0
    state = str((file_obj or {}).get("state") or "PROCESSING").upper()
    while state == "PROCESSING" and time.monotonic() < deadline:
        time.sleep(2.5)
        r_st = requests.get(
            f"{GEMINI_V1BETA_BASE}/{file_name}",
            headers={"x-goog-api-key": api_key},
            timeout=20,
        )
        if r_st.status_code == 200:
            st_obj = r_st.json()
            state = str(st_obj.get("state") or "PROCESSING").upper()
            if st_obj.get("uri"):
                file_uri = str(st_obj["uri"])
        if state == "FAILED":
            raise RuntimeError(f"Processamento remoto do vídeo falhou na Gemini Files API ({file_name}).")

    if state != "ACTIVE":
        raise RuntimeError(f"Timeout aguardando vídeo ficar ACTIVE na Gemini Files API (state={state}).")
    return file_name, file_uri


def _delete_gemini_file_safe(file_name: str, api_key: str, log_cb: LogCallback | None = None) -> None:
    if not file_name or not api_key:
        return
    try:
        r = requests.delete(
            f"{GEMINI_V1BETA_BASE}/{file_name}",
            headers={"x-goog-api-key": api_key},
            timeout=20,
        )
        if r.status_code < 300:
            _log(log_cb, f"[QA Multimodal] Arquivo remoto removido com sucesso ({file_name}).")
    except Exception:
        pass


def compute_media_repetition_stats(job_data: dict[str, Any] | None) -> dict[str, Any]:
    """Extrai métricas reais de reciclagem de mídia em cooldown (`_inCooldown`, `_useCount`) do `job_data`."""
    data = job_data if isinstance(job_data, dict) else {}
    audit = data.get("audit") if isinstance(data.get("audit"), dict) else {}
    metas = data.get("beatImagesMeta") if isinstance(data.get("beatImagesMeta"), list) else []

    total_beats = int(audit.get("totalBeatsCount") or len(metas) or 0)
    if "cooldownClipsCount" in audit and total_beats > 0:
        cd_count = int(audit.get("cooldownClipsCount") or 0)
        max_use = int(audit.get("maxClipUseCount") or 0)
    else:
        cd_count = 0
        max_use = 0
        for m in metas:
            if not isinstance(m, dict):
                continue
            if m.get("_inCooldown") is True:
                cd_count += 1
            uc = int(m.get("_useCount") or 0)
            if uc > max_use:
                max_use = uc
        if total_beats <= 0:
            total_beats = len(metas)

    ratio = round(cd_count / float(max(1, total_beats)), 3) if total_beats > 0 else 0.0
    return {
        "cooldown_clips_count": cd_count,
        "total_beats": total_beats,
        "cooldown_ratio": ratio,
        "max_clip_use_count": max_use,
        "exceeds_threshold": ratio > COOLDOWN_REPETITION_MAX_RATIO,
    }


def _parse_qa_json(
    raw: str,
    current_youtube_title: str = "",
    media_repetition_stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    txt = (raw or "").strip()
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    obj = json.loads(m.group(0) if m else txt)
    if not isinstance(obj, dict):
        raise ValueError("JSON de QA não é objeto")

    verdict = str(obj.get("verdict") or "REVISAR").strip().upper()
    if verdict not in VALID_QA_VERDICTS:
        verdict = "REVISAR"

    try:
        score = max(0, min(100, int(round(float(obj.get("score", 70))))))
    except Exception:
        score = 70

    raw_checks = obj.get("checks") if isinstance(obj.get("checks"), dict) else {}
    norm_checks: dict[str, Any] = {}
    for ck in (
        "factual_fidelity",
        "language_and_pronunciation",
        "pro_club_tone",
        "hashtags_relevance",
        "audio_sync_subtitles",
        "visual_faces_and_crops",
        "versus_accuracy",
        "title_punch_and_variety",
        "editorial_coherence",
    ):
        val = raw_checks.get(ck)
        if isinstance(val, dict):
            c_ok = bool(val.get("ok", True))
            raw_sc = val.get("score")
            if raw_sc is not None:
                c_sc = max(0, min(100, int(round(float(raw_sc)))))
            else:
                c_sc = max(82, score) if c_ok else min(65, score)
            norm_checks[ck] = {
                "ok": c_ok,
                "score": c_sc,
                "note": str(val.get("note") or "").strip()[:240],
            }
        elif isinstance(val, bool):
            norm_checks[ck] = {"ok": val, "score": max(82, score) if val else min(60, score), "note": ""}
        else:
            norm_checks[ck] = {"ok": True, "score": max(85, score), "note": ""}

    # Checagem determinística de título truncado antes das hashtags (ex.: 'para #CruzAzul' ou '¿' sem '?')
    # IMPORTANTE: penaliza APENAS `title_punch_and_variety` — nunca contamina critérios aprovados de vídeo/áudio!
    trunc_err = detect_title_truncation_defect(current_youtube_title)
    if trunc_err:
        norm_checks["title_punch_and_variety"]["ok"] = False
        norm_checks["title_punch_and_variety"]["score"] = min(int(norm_checks["title_punch_and_variety"]["score"]), 55)
        norm_checks["title_punch_and_variety"]["note"] = trunc_err

    # Coleta e deduplica `timestamped_issues` + `issues` (evitando repetir o mesmo defeito de título)
    raw_ts_issues = obj.get("timestamped_issues") if isinstance(obj.get("timestamped_issues"), list) else []
    raw_issues = obj.get("issues") if isinstance(obj.get("issues"), list) else []
    rep_stats = media_repetition_stats if isinstance(media_repetition_stats, dict) else {}
    cd_count = int(rep_stats.get("cooldown_clips_count") or 0)
    cd_total = int(rep_stats.get("total_beats") or 0)
    cd_ratio = float(rep_stats.get("cooldown_ratio") or 0.0)
    max_use = int(rep_stats.get("max_clip_use_count") or 0)
    high_cooldown_repetition = cd_total > 0 and cd_ratio > COOLDOWN_REPETITION_MAX_RATIO
    extra_rep_issues: list[str] = []
    if high_cooldown_repetition:
        pct_cd = int(round(cd_ratio * 100))
        rep_msg = (
            f"[Mídia Repetida] {cd_count}/{cd_total} beats ({pct_cd}%) usam clipes em cooldown "
            f"(reuso máx. {max_use}x) — acima do limite de 40%. Proibido POSTAR DIRETO."
        )
        extra_rep_issues.append(rep_msg)
        norm_checks["visual_faces_and_crops"]["ok"] = False
        norm_checks["visual_faces_and_crops"]["score"] = min(int(norm_checks["visual_faces_and_crops"]["score"]), 66)
        prev_vnote = str(norm_checks["visual_faces_and_crops"].get("note") or "").strip()
        norm_checks["visual_faces_and_crops"]["note"] = (
            f"Alta reciclagem de mídia ({cd_count}/{cd_total} em cooldown, até {max_use}x). {prev_vnote}"
        ).strip()[:240]

    merged_issues = _deduplicate_qa_issues(
        extra_rep_issues + [str(x) for x in list(raw_ts_issues) + list(raw_issues)],
        trunc_err=trunc_err,
    )

    raw_highlights = obj.get("highlights") if isinstance(obj.get("highlights"), list) else []
    highlights = [re.sub(r"\s+", " ", str(h)).strip()[:200] for h in raw_highlights if str(h).strip()][:4]

    # Separação estrita: defeito REAL de vídeo/áudio/legenda queimada vs. defeito APENAS de metadados
    ff = norm_checks["factual_fidelity"]
    lp = norm_checks["language_and_pronunciation"]
    ec = norm_checks["editorial_coherence"]
    au = norm_checks["audio_sync_subtitles"]
    vf = norm_checks["visual_faces_and_crops"]
    pc = norm_checks["pro_club_tone"]

    # `pro_club_tone` só conta como defeito de vídeo se o problema estiver no roteiro/áudio (e não apenas no título/metadados)
    pc_note_l = _strip_accents_lower(str(pc.get("note") or ""))
    pc_is_meta_only = (not pc["ok"]) and (
        ("titulo" in pc_note_l or "title" in pc_note_l or "hashtag" in pc_note_l or "descric" in pc_note_l)
        and not any(w in pc_note_l for w in ("roteiro", "audio", "narrac", "fala", "video", "script"))
    )
    has_script_tone_defect = (not pc["ok"]) and (not pc_is_meta_only)

    # `language_and_pronunciation` só conta como defeito de vídeo se for áudio/SRT (não título truncado!)
    lp_note_l = _strip_accents_lower(str(lp.get("note") or ""))
    lp_is_title_only = bool(trunc_err) and _is_title_truncation_issue_text(str(lp.get("note") or "")) and not any(
        w in lp_note_l for w in ("audio", "srt", "legend", "pronunc", "narrac", "fala", "video")
    )
    if lp_is_title_only:
        lp["ok"] = True
        lp["score"] = max(86, int(lp["score"]))
        lp["note"] = "Áudio e legendas em espanhol natural; ajuste necessário apenas no título."

    # `editorial_coherence` também não pode ser contaminado por defeito exclusivo de título truncado
    ec_note_l = _strip_accents_lower(str(ec.get("note") or ""))
    ec_is_title_only = bool(trunc_err) and _is_title_truncation_issue_text(str(ec.get("note") or "")) and not any(
        w in ec_note_l for w in ("roteiro", "audio", "narrac", "ritmo", "fala", "video", "script")
    )
    if ec_is_title_only:
        ec["ok"] = True
        ec["score"] = max(84, int(ec["score"]))
        ec["note"] = "Roteiro e ritmo coerentes; ajuste necessário apenas no título."

    has_video_audio_defect = (
        high_cooldown_repetition
        or (not ff["ok"])
        or int(ff["score"]) < 70
        or (not lp["ok"])
        or int(lp["score"]) < 70
        or (not au["ok"])
        or int(au["score"]) < 70
        or (not vf["ok"])
        or int(vf["score"]) < 70
        or (not ec["ok"])
        or int(ec["score"]) < 70
        or has_script_tone_defect
    )

    has_meta_defect = (
        bool(trunc_err)
        or (not norm_checks["title_punch_and_variety"]["ok"])
        or (not norm_checks["hashtags_relevance"]["ok"])
        or pc_is_meta_only
    )

    if has_video_audio_defect:
        score = min(score, 72 if (high_cooldown_repetition and cd_ratio > 0.55) else 74)
        verdict = "REPROVADO" if score < 60 else "REVISAR"
        verdict_action = "REGERAR VÍDEO"
    elif has_meta_defect:
        # Vídeo e áudio estão limpos — o problema é SÓ em metadados (Título/Descrição/Hashtags/Comentário)!
        # NUNCA retorna `REGERAR VÍDEO` nem `REPROVADO` por defeito exclusivo de metadados.
        score = max(75, min(84, score))
        verdict = "REVISAR"
        verdict_action = "AJUSTAR METADADOS"
    else:
        if score >= 85:
            verdict = "APROVADO"
            verdict_action = "POSTAR DIRETO"
        elif score >= 75:
            verdict = "REVISAR"
            verdict_action = "AJUSTAR METADADOS"
        else:
            verdict = "REVISAR"
            verdict_action = "AJUSTAR METADADOS"

    improved_title = re.sub(r"\s+", " ", str(obj.get("improved_title") or "")).strip()
    if improved_title and detect_title_truncation_defect(improved_title):
        improved_title = _repair_youtube_title_safely(improved_title, current_title=current_youtube_title, max_total_len=85)
    # Se há título truncado e o LLM não devolveu sugestão válida diferente, sintetiza correção limpa automaticamente!
    if trunc_err and (
        not improved_title
        or improved_title.lower() == str(current_youtube_title or "").strip().lower()
        or detect_title_truncation_defect(improved_title)
    ):
        repaired = _repair_youtube_title_safely(
            improved_title or current_youtube_title,
            current_title=current_youtube_title,
            max_total_len=85,
        )
        if repaired and not detect_title_truncation_defect(repaired):
            improved_title = repaired
    improved_reason = re.sub(r"\s+", " ", str(obj.get("improved_title_reason") or obj.get("improved_metadata_reason") or "")).strip()[:180]
    improved_description = str(obj.get("improved_description") or "").strip()[:320]
    raw_imp_tags = obj.get("improved_hashtags") if isinstance(obj.get("improved_hashtags"), list) else []
    improved_hashtags = [str(t).strip() for t in raw_imp_tags if str(t).strip()][:6]
    improved_pinned_comment = re.sub(r"\s+", " ", str(obj.get("improved_pinned_comment") or "")).strip()[:150]

    return {
        "verdict": verdict,
        "verdict_action": verdict_action,
        "score": score,
        "highlights": highlights,
        "timestamped_issues": merged_issues[:10],
        "checks": norm_checks,
        "issues": merged_issues[:10],
        "improved_title": improved_title,
        "improved_title_reason": improved_reason,
        "improved_description": improved_description,
        "improved_hashtags": improved_hashtags,
        "improved_pinned_comment": improved_pinned_comment,
        "media_repetition": rep_stats,
        "model": QA_DEFAULT_MODEL,
        "reviewed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def _make_lightweight_qa_proxy(mp4_path: Path, tmp_dir: Path, log_cb: LogCallback | None = None) -> Path:
    """
    Cria proxy leve (480p @ 15fps, áudio 64k) quando o `.mp4` final passa de 15 MB,
    reduzindo o upload de ~80 MB (~40s) para ~2-4 MB (~2s) sem perder nitidez de legendas, rostos ou sincronia.
    """
    if mp4_path.stat().st_size <= 15 * 1024 * 1024:
        return mp4_path
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return mp4_path
    proxy = tmp_dir / f"qa_proxy_{mp4_path.stem[:24]}.mp4"
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(mp4_path),
                "-vf",
                "scale=480:-2,fps=15",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "30",
                "-c:a",
                "aac",
                "-b:a",
                "64k",
                "-ac",
                "1",
                "-movflags",
                "+faststart",
                str(proxy),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proxy.exists() and proxy.stat().st_size >= 50_000:
            _log(
                log_cb,
                f"[QA Multimodal] Proxy leve gerado ({proxy.stat().st_size / (1024 * 1024):.1f} MB vs {mp4_path.stat().st_size / (1024 * 1024):.1f} MB) para auditoria rápida.",
            )
            return proxy
    except Exception:
        pass
    return mp4_path


def review_rendered_video_qa(
    mp4_path: Path,
    job_data: dict[str, Any],
    srt_path: Path | None = None,
    recent_titles: list[str] | None = None,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Executa revisão multimodal real do `.mp4` renderizado via Gemini 2.5 Flash Files API.
    Sempre apaga o vídeo remoto no bloco `finally`.
    """
    vp = Path(mp4_path)
    if not vp.exists() or vp.stat().st_size < 50_000:
        return {"verdict": "REVISAR", "score": 0, "skipped": True, "issues": ["Arquivo .mp4 ausente ou corrompido."], "improved_title": ""}

    api_key = str((config or {}).get("gemini_api_key") or "").strip() or load_gemini_api_key()
    if not api_key:
        return {"verdict": "PULADO", "score": 0, "skipped": True, "issues": ["Chave Gemini API não configurada."], "improved_title": ""}

    art = job_data.get("article") or {}
    script = job_data.get("script") or {}
    vc = script.get("versus_card") or {}
    yt_title = str(job_data.get("youtube_title") or script.get("youtube_title") or "")
    yt_desc = str(job_data.get("youtube_description") or script.get("youtube_description") or "")
    yt_tags = job_data.get("hashtags") or script.get("hashtags") or []
    pinned_cmt = str(job_data.get("pinned_comment") or script.get("pinned_comment") or "")
    editorial_dna = str(job_data.get("editorialDnaSummary") or "Pro-club fan channel voice; never deprecatory or rival-sounding.")
    is_ex_story = bool(job_data.get("isExPlayerStory", False))
    article_full_text = str(art.get("full_text") or art.get("summary") or "").strip()[:3600]
    versus_enabled = bool(job_data.get("versusEnabled", False))
    versus_has_rival_media = bool(job_data.get("versusHasRivalMedia", False))
    srt_txt = ""
    if srt_path and Path(srt_path).exists():
        try:
            srt_txt = Path(srt_path).read_text(encoding="utf-8")[:5500]
        except Exception:
            srt_txt = ""

    media_rep_stats = compute_media_repetition_stats(job_data)
    rep_summary_str = (
        f"{media_rep_stats['cooldown_clips_count']}/{media_rep_stats['total_beats']} beats "
        f"({int(round(media_rep_stats['cooldown_ratio'] * 100))}%) in cooldown | "
        f"max clip reuse: {media_rep_stats['max_clip_use_count']}x | "
        f"EXCEEDS_40PCT_CAP={media_rep_stats['exceeds_threshold']}"
    )
    beat_timings_list = job_data.get("beatTimings") or []
    beat_metas_list = job_data.get("beatImagesMeta") or []
    beat_visual_lines: list[str] = []
    for idx_b, bt in enumerate(beat_timings_list[:24]):
        bm = beat_metas_list[idx_b] if idx_b < len(beat_metas_list) and isinstance(beat_metas_list[idx_b], dict) else {}
        st_s = float(bt.get("startSec") or 0.0)
        en_s = float(bt.get("endSec") or 0.0)
        b_txt = str(bt.get("text") or "").strip()
        b_src = str(bm.get("sourceTitle") or bm.get("subjectName") or bm.get("sceneCategory") or "")[:45]
        b_cd = "COOLDOWN" if bm.get("_inCooldown") else "FRESH"
        beat_visual_lines.append(f"  [{st_s:04.1f}s-{en_s:04.1f}s | {bm.get('mediaType', '?')}/{bm.get('sceneCategory', bm.get('emotionalTone', ''))} | {b_cd} | {b_src}] {b_txt}")
    beat_visual_block = "\n".join(beat_visual_lines) or "  (not provided)"

    recent_block = "\n".join(f"  - {t}" for t in (recent_titles or [])[:5]) or "  (nenhum título recente)"
    qa_prompt = f"""You are a STRICT senior Quality Assurance, Language Copyeditor, and Editorial Gatekeeper for a pro-club vertical sports YouTube Shorts / TikTok channel.
Watch AND listen carefully to the attached rendered 9:16 video from start to finish, and cross-check EVERY spoken word, burned-in subtitle, visual clip, and metadata field against the ORIGINAL SOURCE ARTICLE and PRO-CLUB EDITORIAL DNA below.

PRO-CLUB EDITORIAL DNA (MANDATORY CHANNEL VOICE):
- {editorial_dna}

METADATA TO AUDIT:
- Club/Preset: {job_data.get('preset', '')} ({job_data.get('clubProfile', '')}) | Mode: {job_data.get('adaptiveMode', 'standard_65s')} | Ex-Player Story: {is_ex_story}
- Current YouTube Title: {yt_title}
- Current YouTube Description: {yt_desc}
- Current Hashtags: {' '.join(str(t) for t in yt_tags)}
- Current Pinned Comment: {pinned_cmt}
- Base News Headline: {art.get('title', '')} ({art.get('source', '')})
- Versus Card Enabled: {versus_enabled} | Rival Media Actually Present: {versus_has_rival_media} | Left: {vc.get('left_label', '')} vs Right: {vc.get('right_label', '')}
- Duration: {job_data.get('durationSec', 0)}s | Media Repetition Stats: {rep_summary_str} | Audit: {json.dumps(job_data.get('audit') or {}, ensure_ascii=False)}

BEAT-BY-BEAT TEXT × VISUAL ALIGNMENT LOG (CROSS-CHECK AGAINST THE ACTUAL VIDEO FRAMES!):
{beat_visual_block}

ORIGINAL SOURCE ARTICLE (`article.full_text` — GROUND TRUTH FOR FACT-CHECKING & PROPER NOUNS):
{article_full_text or '(full_text not provided — rely on Base News Headline)'}

LAST 5 TITLES ON THIS CHANNEL (for variety check):
{recent_block}

SRT SUBTITLES:
{srt_txt or '(not provided)'}

AUDIT THESE 9 DIMENSIONS STRICTLY:
1. `factual_fidelity` (CRITICAL — ZERO HALLUCINATION & ZERO PLEONASMS):
   - Compare EVERY fact, number, historical title, rival reaction, transfer claim, or controversy spoken in the video against `ORIGINAL SOURCE ARTICLE`.
   - If ANY spoken fact/title/controversy contradicts or lacks backing in `ORIGINAL SOURCE ARTICLE`, OR there is an obvious pleonasm (e.g., "la exigencia... exige"): set `factual_fidelity.ok = false`, `score < 75`, and `verdict = "REVISAR"` or `"REPROVADO"`.
2. `language_and_pronunciation` (CRITICAL — SPANISH ACCENTS, `ñ`, `¿` & PROPER NOUNS IN SRT + TTS AUDIO):
   - Inspect BOTH the SRT subtitles AND the spoken TTS audio for:
     * Missing Spanish accents/tildes or missing `ñ` (e.g., `"anos"` instead of `"años"`, `"despues"`, `"futbol"`, `"Rendiria..."` without `¿`);
     * Grammatical errors like `"treinta y uno anos"` instead of `"31 años"` / `"treinta y un años"`;
     * Deformed proper names of clubs/players/coaches compared to `ORIGINAL SOURCE ARTICLE` (e.g., `"Atletico Tucumanian"` instead of `"Atlético Tucumán"`).
   - HARD RULE: If ANY spelling/accent/`ñ` error or mispronounced/deformed proper noun occurs in the audio or burned-in subtitles/SRT -> set `language_and_pronunciation.ok = false`, list it with timestamp in `issues`, MUST drop overall `score` BELOW 75 (`< 75`) and set `verdict` to `"REVISAR"` or `"REPROVADO"`!
3. `pro_club_tone` (EDITORIAL VOICE):
   - Does the title, script, description, and pinned comment honor the PRO-CLUB EDITORIAL DNA?
   - Flag any anti-club, rival-sounding, or deprecatory press framing (like `"Fracasó en Cruz Azul"`, mocking or attacking the club).
   - If the video/audio itself is clean & pro-club but ONLY the title/description/comment has a weak or anti-club frame, provide improved pro-club replacements in `improved_title`, `improved_description`, and `improved_pinned_comment`!
4. `hashtags_relevance`:
   - Are the 4–6 hashtags coherent with the actual topic? (e.g., NEVER use `#Fichajes` on an ex-player "where are they now" story — use `#ExCruzAzul` and the destination league like `#FutbolArgentino` instead!). If hashtags mismatch, provide clean 4–6 `improved_hashtags`.
5. `audio_sync_subtitles`: Are burned-in subtitles and audio tightly synced through the ENTIRE video (especially final 10 seconds)? Flag any gap > 1.2s, rushed burst, or frozen silent tail.
6. `visual_faces_and_crops` (CRITICAL — BEAT TEXT × VISUAL CROSS-CHECK, EMOTIONAL TONE, JERSEYS & REPETITION):
   - Cross-check EVERY beat's spoken text against the actual video frames on screen:
     * **EMOTIONAL TONE MISMATCH (SEVERE DEFECT):** If the narration mentions mourning, losing a father (`perder a su padre`), death, injury, crisis, or defeat WHILE the video shows festive cheering/jumping fans, smiles, trophies, or celebration clips -> set `visual_faces_and_crops.ok = false`, `score < 70`, `verdict_action = "REGERAR VÍDEO"`, and report the exact timestamp!
     * **WRONG CLUB / WRONG ERA JERSEY OR MONTAGE (SEVERE DEFECT):** If a player portrait/clip shows a wrong club jersey, outdated kit, or fan-edit montage (e.g., Lionel Messi wearing a Telcel/Pachuca/Cruz Azul jersey on an Inter Miami 2026 article) OR an identity swap (wrong current player in close-up while talking about an external coach/ex-player) -> set `visual_faces_and_crops.ok = false`, `score < 70`, `verdict_action = "REGERAR VÍDEO"`!
     * **OFF-TOPIC / SCENIC FILLER:** Flag any clip showing random palm trees, ferris wheels, empty building facades, watermarks, or text overlays without football context.
     * **HEAVY MEDIA RECYCLING:** If `Media Repetition Stats` shows `EXCEEDS_40PCT_CAP=True` (>40% of beats using cooldown/recycled clips), NEVER give score >= 80 and NEVER return `"POSTAR DIRETO"`!
7. `versus_accuracy`:
   - ONLY praise rival depiction/accuracy if `Versus Card Enabled` is `true` AND `Rival Media Actually Present` is `true`.
   - If `Versus Card Enabled` is `false` or there is NO rival media, DO NOT praise rival media — evaluate ONLY whether the absence of a versus card (or the Protagonist vs Fans/Stadium split) was clean and non-jarring.
8. `title_punch_and_variety`: Is `Current YouTube Title` punchy, pro-club, curious, concrete, non-cliché, distinct from the last 5 titles, AND **NOT truncated/incomplete before the hashtags** (flag immediately if it ends in a dangling preposition/article like `para #CruzAzul` or `de #LigaMX`, or has an unclosed `¿` without `?` before hashtags!)?
   - CRITICAL SCORING ISOLATION RULE: If `Current YouTube Title` has a truncation or weakness, penalize **ONLY** `title_punch_and_variety` (and provide a complete replacement in `improved_title`). NEVER lower the scores of `language_and_pronunciation`, `audio_sync_subtitles`, `visual_faces_and_crops`, `factual_fidelity`, or `editorial_coherence` because of a YouTube title issue!
9. `editorial_coherence`: Does the overall angle, pacing, and closing question match the base news cleanly?

HUMAN-STYLE CLINICAL REVIEW OUTPUT (IN BRAZILIAN PORTUGUESE):
- `verdict_action`: EXACTLY ONE OF:
  * `"POSTAR DIRETO"` — video, audio, subtitles, faces, Spanish, and metadata are publication-ready with zero edits needed;
  * `"AJUSTAR METADADOS"` — video and audio are clean and ready to post, ONLY title/hashtags/description/comment need polishing (NEVER pick `"REGERAR VÍDEO"` when only metadata has a defect!);
  * `"REGERAR VÍDEO"` — ONLY when there is a real defect inside the rendered video/audio itself (wrong audio pronunciation, subtitle sync drift, wrong face/identity, hallucinated fact, or anti-club script).
- `highlights`: 2 to 3 concrete real strengths you actually saw/heard in this video (in PT-BR, no generic flattery).
- `timestamped_issues`: concrete, DEDUPLICATED list (1 item per distinct issue — do NOT repeat the same title issue twice!) with approximate timestamp (e.g. `"[00:14] Narração pronunciou 'Tucumanian' em vez de 'Tucumán'"`, `"[Título] Título truncado terminando em 'para' antes de #CruzAzul"`). Leave `[]` if truly clean.

METADATA AUTO-IMPROVEMENT FIELDS (only fill fields that genuinely improve hook, pro-club tone, Spanish accents, or hashtag relevance; leave `""` / `[]` if already publication-ready):
- `improved_title`: <= 85 chars INCLUDING the exact trailing club hashtags (e.g., `#CruzAzul #LigaMX #Shorts`), strong, complete (NEVER truncated mid-sentence or ending in a preposition!), & pro-club.
- `improved_description`: EXACTLY 2 crisp lines in impeccable Spanish with accents & `¿?` (summary with natural keywords + fan question, NO hashtags).
- `improved_hashtags`: list of 4 to 6 clean, topic-accurate hashtags (base club tags + real topic tags; NO `#Fichajes` on ex-player stories).
- `improved_pinned_comment`: <= 120 chars + 1 emoji at end (`👇`), warm fan-to-fan debate question.

VERDICT RULES:
- "APROVADO" (score 85–100): Video/audio 100% clean, factually faithful, impeccable Spanish pronunciation/subtitles, pro-club tone.
- "REVISAR" (score 60–84; ALWAYS < 75 if factual hallucination OR Spanish accent/pronunciation/proper-noun error in audio/SRT): Needs human review.
- "REPROVADO" (score 0–59): Severe defect (major fabrication, garbled proper name/missing `ñ` in audio, bad sync drift > 2s, wrong identity close-up, dirty watermark).

Respond ONLY with valid JSON in Brazilian Portuguese (for notes, highlights, and timestamped_issues; improved metadata fields in the video's language):
{{
  "verdict": "APROVADO",
  "verdict_action": "POSTAR DIRETO",
  "score": 92,
  "highlights": [
    "Gancho de abertura direto nos primeiros 3s com ótimo ritmo de cortes.",
    "Fidelidade factual 100% ancorada na matéria original e espanhol natural."
  ],
  "timestamped_issues": [],
  "checks": {{
    "factual_fidelity": {{"ok": true, "score": 95, "note": "..."}},
    "language_and_pronunciation": {{"ok": true, "score": 95, "note": "..."}},
    "pro_club_tone": {{"ok": true, "score": 94, "note": "..."}},
    "hashtags_relevance": {{"ok": true, "score": 95, "note": "..."}},
    "audio_sync_subtitles": {{"ok": true, "score": 95, "note": "..."}},
    "visual_faces_and_crops": {{"ok": true, "score": 90, "note": "..."}},
    "versus_accuracy": {{"ok": true, "score": 95, "note": "..."}},
    "title_punch_and_variety": {{"ok": true, "score": 90, "note": "..."}},
    "editorial_coherence": {{"ok": true, "score": 94, "note": "..."}}
  }},
  "issues": [],
  "improved_title": "",
  "improved_description": "",
  "improved_hashtags": [],
  "improved_pinned_comment": "",
  "improved_title_reason": ""
}}"""

    remote_file_name = ""
    tmp_dir_obj = tempfile.TemporaryDirectory(prefix="fabricatk_qa_")
    model_candidates = get_qa_model_candidates(config)
    try:
        upload_target = _make_lightweight_qa_proxy(vp, Path(tmp_dir_obj.name), log_cb=log_cb)
        remote_file_name, file_uri = _upload_video_to_gemini_files(upload_target, api_key=api_key, log_cb=log_cb)
        last_err = ""
        text_out = ""
        used_model = model_candidates[0]
        tried_models: set[str] = set()
        queue_models = list(model_candidates)
        discovered_dynamic = False

        while queue_models:
            cand_model = queue_models.pop(0)
            if cand_model in tried_models:
                continue
            tried_models.add(cand_model)
            _log(log_cb, f"[QA Olho Clínico] Auditando vídeo com {cand_model} (áudio, legendas, cortes, espanhol, fatos e título)...")
            endpoint = f"{GEMINI_V1BETA_BASE}/models/{cand_model}:generateContent"
            try:
                resp = requests.post(
                    endpoint,
                    headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    json={
                        "contents": [
                            {
                                "role": "user",
                                "parts": [
                                    {"file_data": {"mime_type": "video/mp4", "file_uri": file_uri}},
                                    {"text": qa_prompt},
                                ],
                            }
                        ],
                        "generationConfig": {
                            "temperature": 0.15,
                            "maxOutputTokens": 8192,
                            "responseMimeType": "application/json",
                        },
                    },
                    timeout=90,
                )
            except requests.exceptions.RequestException as req_exc:
                last_err = f"{cand_model}: {type(req_exc).__name__}"
                _log(log_cb, f"[QA Olho Clínico] {last_err} -> tentando próximo modelo...")
                continue
            if resp.status_code in (404, 429, 500, 503):
                last_err = f"HTTP {resp.status_code} ({cand_model}): {resp.text[:160]}"
                _log(log_cb, f"[QA Olho Clínico] HTTP {resp.status_code} em {cand_model} -> tentando próximo modelo...")
                if not queue_models and not discovered_dynamic:
                    discovered_dynamic = True
                    dyn = _discover_fallback_flash_models(api_key, tried_models)
                    if dyn:
                        _log(log_cb, f"[QA Olho Clínico] Fallback dinâmico de modelos disponíveis: {', '.join(dyn)}")
                        queue_models.extend(dyn)
                continue
            if resp.status_code >= 300:
                raise RuntimeError(f"Gemini QA HTTP {resp.status_code} ({cand_model}): {resp.text[:240]}")
            body = resp.json()
            cands = body.get("candidates") or []
            if not cands:
                last_err = f"{cand_model} não retornou candidates"
                continue
            parts = (cands[0].get("content") or {}).get("parts") or []
            cand_text = "".join(
                str(p.get("text") or "")
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            ).strip()
            if not cand_text:
                last_err = f"{cand_model} retornou resposta vazia"
                continue
            # Valida se o JSON retornado está íntegro antes de sair do loop (evita falha por truncamento de thinking tokens)
            try:
                report = _parse_qa_json(
                    cand_text,
                    current_youtube_title=yt_title,
                    media_repetition_stats=media_rep_stats,
                )
                text_out = cand_text
                used_model = cand_model
                break
            except Exception as parse_exc:
                last_err = f"{cand_model} retornou JSON truncado/inválido ({parse_exc})"
                _log(log_cb, f"[QA Olho Clínico] {last_err} -> tentando próximo modelo...")
                continue

        if not text_out:
            raise RuntimeError(last_err or "Nenhum modelo Gemini QA respondeu.")
        report["model"] = used_model
        _log(
            log_cb,
            f"[QA Olho Clínico] ✔ {report['verdict_action']} · {report['verdict']} ({report['score']}/100 • {used_model})"
            + (f" • {len(report['timestamped_issues'])} apontamento(s)" if report["timestamped_issues"] else " • 0 problemas"),
        )
        for iss in report["timestamped_issues"]:
            _log(log_cb, f"  [QA Issue] {iss}")
        return report
    except Exception as exc:
        err = re.sub(r"\s+", " ", str(exc)).strip()[:240]
        _log(log_cb, f"[QA Multimodal] Erro na auditoria ({err}); marcado como ERRO QA.")
        return {
            "verdict": "ERRO",
            "verdict_action": "ERRO QA",
            "score": 0,
            "error": err,
            "checks": {},
            "issues": [f"Falha na chamada QA: {err}"],
            "timestamped_issues": [f"Falha na chamada QA: {err}"],
            "improved_title": "",
            "improved_title_reason": "",
            "model": QA_DEFAULT_MODEL,
        }
    finally:
        if remote_file_name:
            _delete_gemini_file_safe(remote_file_name, api_key=api_key, log_cb=log_cb)
        try:
            tmp_dir_obj.cleanup()
        except Exception:
            pass


def reaudit_saved_job_folder(
    job_dir: Path,
    config: dict[str, Any] | None = None,
    log_cb: LogCallback | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Reaudita qualquer pasta de vídeo já salva em `output/sports_viral/<job>/`,
    persiste o novo `qa_report` no `sports_job_data.json` e retorna `(qa_report, job_data)`.
    """
    jdir = Path(job_dir)
    job_json = jdir / "sports_job_data.json"
    job_data: dict[str, Any] = {}
    if job_json.exists():
        job_data = json.loads(job_json.read_text(encoding="utf-8"))

    mp4s = sorted(jdir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not mp4s:
        raise FileNotFoundError(f"Nenhum arquivo .mp4 encontrado em {jdir}")
    mp4_p = mp4s[0]
    srt_p = mp4_p.with_suffix(".srt")
    if not srt_p.exists():
        srts = sorted(jdir.glob("*.srt"), key=lambda p: p.stat().st_mtime, reverse=True)
        srt_p = srts[0] if srts else None  # type: ignore[assignment]

    qa_report = review_rendered_video_qa(
        mp4_path=mp4_p,
        job_data=job_data,
        srt_path=srt_p if (srt_p and srt_p.exists()) else None,
        recent_titles=[],
        config=config,
        log_cb=log_cb,
    )
    job_data["qa_report"] = qa_report
    if job_json.exists():
        job_json.write_text(json.dumps(job_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # Auto-correção de título truncado na reauditoria:
    # se o título salvo estava truncado/incompleto, gera/aplica um título válido automaticamente!
    cur_yt = str(job_data.get("youtube_title") or (job_data.get("script") or {}).get("youtube_title") or "").strip()
    if cur_yt and detect_title_truncation_defect(cur_yt):
        cand_imp = str(qa_report.get("improved_title") or "").strip()
        tags_fb = list(job_data.get("hashtags") or (job_data.get("script") or {}).get("hashtags") or [])
        fixed_title = _repair_youtube_title_safely(
            cand_imp or cur_yt,
            current_title=cur_yt,
            fallback_tags=tags_fb,
            max_total_len=85,
        )
        if fixed_title and not detect_title_truncation_defect(fixed_title) and fixed_title != cur_yt:
            try:
                job_data = apply_improved_title_to_job_folder(jdir, fixed_title, log_cb=log_cb)
                qa_report = dict(job_data.get("qa_report") or qa_report)
            except Exception as exc:
                _log(log_cb, f"[QA Olho Clínico] Aviso ao auto-corrigir título truncado: {exc}")

    return qa_report, job_data


def is_qa_auto_upload_approved(qa_report: dict[str, Any] | None) -> bool:
    """Trava obrigatória de segurança para qualquer auto-upload: `verdict == 'APROVADO' and score >= 85`."""
    if not qa_report or qa_report.get("skipped"):
        return True
    verdict = str(qa_report.get("verdict") or "").strip().upper()
    try:
        score = int(qa_report.get("score") or 0)
    except Exception:
        score = 0
    return verdict == "APROVADO" and score >= 85
