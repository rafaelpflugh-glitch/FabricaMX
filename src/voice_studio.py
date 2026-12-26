"""Estúdio Unificado de Voz Realista + Efeitos Sonoros (SFX) da Fábrica TK.

Suporta 4 motores de narração com fallback automático:
1. Gemini Flash TTS (`gemini-3.8-flash-lite-tts` / `gemini-2.5-flash-preview-tts`) — GRÁTIS na chave Gemini API,
   voz humana expressiva com respiração e emoção (zero necessidade de GPU NVIDIA!).
2. OmniVoice Local (`k2-fsa/OmniVoice`) — open-source com clonagem de voz zero-shot (usado se instalado localmente).
3. ElevenLabs API — suporte opcional se `elevenlabs_api_key` estiver em `secrets.json`.
4. Edge-TTS — fallback instantâneo gratuito com WordBoundary exato.

Também sintetiza SFX limpos (whoosh, ding, jackpot) sem direitos autorais para transições e reveals no Remotion!
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import shutil
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any, Callable

import requests

from src import BASE_DIR
from src.llm_client import SECRETS_PATH, load_gemini_api_key
from src.tts_subtitles import WordTiming, _synthesize_edge_tts, normalize_text_for_tts, probe_audio_duration

LogCallback = Callable[[str], None]

GEMINI_TTS_MODELS = [
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
    "gemini-2.5-flash-preview-tts",
]

# Vozes expressivas nativas do Gemini TTS (funcionam perfeitamente em PT-BR, EN-US e ES-MX)
GEMINI_VOICES = {
    "doc_charon": "Charon",
    "doc_puck": "Puck",
    "sports_puck": "Puck",
    "sports_charon": "Charon",
    "pack_leda": "Leda",
    "pack_puck": "Puck",
    "masculino_energetico": "Puck",
    "masculino_grave": "Charon",
    "masculino_calmo": "Orus",
    "feminino_energetico": "Aoede",
    "feminino_criadora_br": "Leda",
    "feminino_calmo": "Kore",
}

# Direção curta de atuação (curta para o Gemini TTS nunca ler a instrução em voz alta!)
GEMINI_STYLE_PROMPTS = {
    "doc_charon": "Read calmly and authoritatively like a premium Netflix finance and collectibles documentary narrator in American English:",
    "doc_puck": "Read sharply and engagingly like a top YouTube investigative documentary host in American English:",
    "feminino_criadora_br": "Say warmly and naturally like a 24-year-old Brazilian creator talking casually to her phone:",
    "feminino_energetico": "Say energetically and naturally in casual Brazilian Portuguese:",
    "masculino_energetico": "Say dynamically and naturally in Brazilian Portuguese:",
}


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def _load_secret(field: str) -> str:
    if SECRETS_PATH.exists():
        try:
            data = json.loads(SECRETS_PATH.read_text(encoding="utf-8"))
            return str(data.get(field) or "").strip()
        except Exception:
            return ""
    return ""


def generate_sfx_pack(out_dir: Path) -> dict[str, Path]:
    """Sintetiza 3 efeitos sonoros limpos em WAV (whoosh de transição, ding de carta, jackpot de hit raro)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sr = 24000
    two_pi = 2.0 * math.pi
    result: dict[str, Path] = {}

    # 1) Whoosh (0.32s)
    whoosh_p = out_dir / "sfx_whoosh.wav"
    if not whoosh_p.exists():
        n_samp = int(sr * 0.32)
        buf = bytearray(n_samp * 2)
        seed = 1337
        lp = 0.0
        for i in range(n_samp):
            t = i / sr
            frac = i / max(1, n_samp - 1)
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = ((seed / 0x7FFFFFFF) * 2.0 - 1.0)
            # Filtro passa-baixa com varredura rápida
            alpha = 0.04 + 0.32 * math.sin(math.pi * frac)
            lp = lp + alpha * (noise - lp)
            env = math.sin(math.pi * frac) ** 1.4
            tone = 0.25 * math.sin(two_pi * (140 + 480 * frac) * t) * env
            val = max(-0.9, min(0.9, (lp * 0.85 + tone) * env * 0.85))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(whoosh_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["whoosh"] = whoosh_p

    # 2) Ding (0.42s — moeda / carta comum)
    ding_p = out_dir / "sfx_ding.wav"
    if not ding_p.exists():
        n_samp = int(sr * 0.42)
        buf = bytearray(n_samp * 2)
        for i in range(n_samp):
            t = i / sr
            env = math.exp(-t * 9.5) * min(1.0, t * 180.0)
            f1 = 1046.5 if t < 0.09 else 1567.98  # C6 -> G6
            val = (0.55 * math.sin(two_pi * f1 * t) + 0.22 * math.sin(two_pi * f1 * 2.0 * t)) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.9, min(0.9, val)) * 32767))
        with wave.open(str(ding_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["ding"] = ding_p

    # 3) Jackpot (1.05s — acorde brilhante ascendente para carta rara / revelação)
    jack_p = out_dir / "sfx_jackpot.wav"
    if not jack_p.exists():
        n_samp = int(sr * 1.05)
        buf = bytearray(n_samp * 2)
        notes = [523.25, 659.25, 783.99, 1046.5, 1318.5]  # C5 E5 G5 C6 E6
        for i in range(n_samp):
            t = i / sr
            val = 0.0
            for ni, freq in enumerate(notes):
                nt = t - ni * 0.075
                if nt >= 0:
                    env = math.exp(-nt * 4.2) * min(1.0, nt * 140.0)
                    val += (0.24 * math.sin(two_pi * freq * nt) + 0.09 * math.sin(two_pi * freq * 2.0 * nt)) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.92, min(0.92, val)) * 32767))
        with wave.open(str(jack_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["jackpot"] = jack_p

    return result


def _estimate_word_timings(text: str, duration: float) -> list[WordTiming]:
    """Estima marcas de palavra proporcionais ao tamanho silábico quando o motor TTS não retorna WordBoundary."""
    tokens = [t for t in re.findall(r"[^\s]+", text) if t.strip()]
    if not tokens:
        return []
    weights = [max(2.0, float(len(re.sub(r"[^\w]", "", tok)))) + (2.5 if re.search(r"[.!?,;:]$", tok) else 0.0) for tok in tokens]
    total_w = sum(weights) or 1.0
    usable = max(0.5, duration - 0.08)
    out: list[WordTiming] = []
    cur = 0.04
    for tok, w in zip(tokens, weights):
        seg = usable * (w / total_w)
        out.append(WordTiming(text=tok, start=round(cur, 3), end=round(cur + seg, 3)))
        cur += seg
    return out


def synthesize_gemini_tts(
    text: str,
    out_wav: Path,
    voice_name: str = "Charon",
    style_hint: str = "",
    api_key: str = "",
    log_cb: LogCallback | None = None,
) -> tuple[Path, float]:
    """Sintetiza narração expressiva usando a Gemini Flash TTS API enviando APENAS o texto puro falado (sem prompt vazando no áudio!)."""
    key = (api_key or "").strip() or load_gemini_api_key()
    if not key:
        raise RuntimeError("Chave Gemini API não configurada para Gemini TTS.")

    clean_spoken = re.sub(r"\s+", " ", (text or "").strip())
    if not clean_spoken:
        raise RuntimeError("Texto vazio enviado para Gemini TTS.")

    # IMPORTANTE: Envia SOMENTE o texto limpo da narração em `contents` para o modelo NUNCA ler instruções de direção em voz alta!
    payload = {
        "contents": [{"role": "user", "parts": [{"text": clean_spoken}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice_name},
                }
            },
        },
    }
    headers = {"Content-Type": "application/json", "x-goog-api-key": key}

    last_err = ""
    for model in GEMINI_TTS_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=110)
        except Exception as exc:
            last_err = str(exc)
            continue

        if resp.status_code in (404, 429, 503):
            last_err = f"HTTP {resp.status_code} ({model}): {resp.text[:180]}"
            continue
        if resp.status_code != 200:
            last_err = f"HTTP {resp.status_code} ({model}): {resp.text[:220]}"
            continue

        body = resp.json()
        parts = (((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
        audio_b64 = ""
        mime = "audio/L16;codec=pcm;rate=24000"
        for p in parts:
            inline = p.get("inlineData") or p.get("inline_data")
            if inline and inline.get("data"):
                audio_b64 = str(inline["data"])
                mime = str(inline.get("mimeType") or inline.get("mime_type") or mime)
                break
        if not audio_b64:
            last_err = f"Resposta sem áudio em {model}"
            continue

        raw_bytes = base64.b64decode(audio_b64)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        if "wav" in mime.lower():
            out_wav.write_bytes(raw_bytes)
        else:
            # PCM L16 mono 24kHz padrão da Gemini TTS API
            rate_m = re.search(r"rate=(\d+)", mime)
            sr = int(rate_m.group(1)) if rate_m else 24000
            with wave.open(str(out_wav), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(raw_bytes)

        dur = probe_audio_duration(out_wav)
        wc = len(clean_spoken.split())
        wpm = int(round((wc / max(0.5, dur)) * 60))
        _log(
            log_cb,
            f"[VoiceStudio] Gemini TTS ({model} / {voice_name}) OK: {wc} palavras em {dur:.1f}s ({wpm} WPM — áudio 100% limpo).",
        )
        return out_wav, dur

    raise RuntimeError(f"Gemini TTS indisponível: {last_err}")


def synthesize_omnivoice_local(
    text: str,
    out_wav: Path,
    ref_audio_path: Path | None = None,
    ref_text: str = "",
    log_cb: LogCallback | None = None,
) -> tuple[Path, float]:
    """Sintetiza áudio localmente via k2-fsa/OmniVoice se o pacote estiver instalado no ambiente."""
    try:
        from omnivoice import OmniVoice  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "Pacote 'omnivoice' não instalado neste Python. Instale com 'pip install torch torchaudio omnivoice' "
            "ou use Gemini TTS (grátis e sem GPU!)."
        ) from exc

    _log(log_cb, "[VoiceStudio] Gerando narração via OmniVoice local...")
    model = OmniVoice.from_pretrained("k2-fsa/OmniVoice")
    kwargs: dict[str, Any] = {"text": text}
    if ref_audio_path and ref_audio_path.exists():
        kwargs["ref_audio"] = str(ref_audio_path)
        if ref_text:
            kwargs["ref_text"] = ref_text
    audio = model.generate(**kwargs)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(audio, "save"):
        audio.save(str(out_wav))
    else:
        import soundfile as sf  # type: ignore
        sf.write(str(out_wav), audio, 24000)
    dur = probe_audio_duration(out_wav)
    return out_wav, dur


def synthesize_elevenlabs_tts(
    text: str,
    out_mp3: Path,
    voice_id: str = "pNInz6obpgDQGcFmaJgB",
    api_key: str = "",
    log_cb: LogCallback | None = None,
) -> tuple[Path, float]:
    """Sintetiza narração cinematográfica via ElevenLabs API (`eleven_multilingual_v2`) usando `elevenlabs_api_key` em secrets.json."""
    key = (api_key or "").strip() or _load_secret("elevenlabs_api_key")
    if not key:
        raise RuntimeError(
            "Chave 'elevenlabs_api_key' não encontrada em secrets.json. "
            "Adicione sua chave ou use Gemini Flash TTS (grátis!)."
        )
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    headers = {
        "xi-api-key": key,
        "Content-Type": "application/json",
        "Accept": "audio/mpeg",
    }
    payload = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.34,
            "similarity_boost": 0.82,
            "style": 0.48,
            "use_speaker_boost": True,
        },
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=75)
    if resp.status_code in (401, 403):
        raise RuntimeError("Chave ElevenLabs inválida ou sem saldo.")
    if resp.status_code != 200:
        raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:220]}")
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    out_mp3.write_bytes(resp.content)
    dur = probe_audio_duration(out_mp3)
    _log(log_cb, f"[VoiceStudio] ElevenLabs gerado com sucesso ({dur:.1f}s)!")
    return out_mp3, dur


def synthesize_pro_voice(
    text: str,
    work_dir: Path,
    config: dict[str, Any],
    provider: str = "auto",
    voice_style: str = "masculino_energetico",
    log_cb: LogCallback | None = None,
) -> tuple[Path, float, list[WordTiming]]:
    """
    Orquestrador unificado de voz de alta qualidade:
    - 'auto' / 'gemini_tts': tenta Gemini Flash TTS (voz humana realista grátis!) e cai para Edge-TTS se offline/429.
    - 'elevenlabs': usa ElevenLabs API (`elevenlabs_api_key` em secrets.json), com fallback para Gemini TTS -> Edge-TTS.
    - 'omnivoice': usa OmniVoice local se instalado, com fallback para Gemini TTS -> Edge-TTS.
    - 'edge_tts': usa Edge-TTS direto com WordBoundary exato.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    idioma = str(config.get("idioma", "pt-BR"))
    spoken = normalize_text_for_tts(text, idioma=idioma)
    prov = (provider or str(config.get("provedor_voz") or "auto")).strip().lower()

    if prov == "elevenlabs":
        try:
            mp3_el = work_dir / "narration_elevenlabs.mp3"
            default_el_voice = (
                _load_secret("elevenlabs_voice_id_feminino") or "EXAVITQu4vr4xnSDxMaL"
                if voice_style.startswith("feminino")
                else (_load_secret("elevenlabs_voice_id") or "pNInz6obpgDQGcFmaJgB")
            )
            v_id = str(config.get("elevenlabs_voice_id") or default_el_voice)
            out_p, dur = synthesize_elevenlabs_tts(spoken, mp3_el, voice_id=v_id, log_cb=log_cb)
            return out_p, dur, _estimate_word_timings(spoken, dur)
        except Exception as exc:
            _log(log_cb, f"[VoiceStudio] ElevenLabs indisponível ({exc}); alternando para Gemini TTS...")
            prov = "gemini_tts"

    if prov == "omnivoice":
        try:
            wav_p = work_dir / "narration_omnivoice.wav"
            ref_wav = BASE_DIR / "assets" / "avatars" / "voz_referencia.wav"
            out_p, dur = synthesize_omnivoice_local(
                spoken,
                wav_p,
                ref_audio_path=ref_wav if ref_wav.exists() else None,
                log_cb=log_cb,
            )
            return out_p, dur, _estimate_word_timings(spoken, dur)
        except Exception as exc:
            _log(log_cb, f"[VoiceStudio] OmniVoice indisponível ({exc}); alternando para Gemini TTS...")
            prov = "gemini_tts"

    if prov in ("auto", "gemini_tts"):
        try:
            wav_p = work_dir / "narration_gemini.wav"
            v_name = GEMINI_VOICES.get(voice_style, "Charon")
            if voice_style in GEMINI_STYLE_PROMPTS and voice_style.startswith("doc_"):
                style_hint = GEMINI_STYLE_PROMPTS[voice_style]
            elif idioma.lower().startswith("en"):
                style_hint = "Read clearly and engagingly as an American documentary narrator:"
            elif idioma.lower().startswith("es"):
                style_hint = "Habla en español mexicano súper natural y espontáneo:"
            else:
                style_hint = GEMINI_STYLE_PROMPTS.get(
                    voice_style,
                    GEMINI_STYLE_PROMPTS["masculino_energetico"],
                )
            out_p, dur = synthesize_gemini_tts(spoken, wav_p, voice_name=v_name, style_hint=style_hint, log_cb=log_cb)
            return out_p, dur, _estimate_word_timings(spoken, dur)
        except Exception as exc:
            _log(log_cb, f"[VoiceStudio] Gemini TTS falhou ({exc}); usando Edge-TTS como fallback.")

    # Fallback confiável: Edge-TTS com timestamps de palavra exatos
    mp3_p = work_dir / "narration_edge.mp3"
    edge_voice = str(config.get("tts_voz") or config.get("voz_padrao") or "pt-BR-AntonioNeural")
    rate = str(config.get("tts_velocidade") or "+8%")
    pitch = str(config.get("tts_pitch") or "-1Hz")
    wts = asyncio.run(
        _synthesize_edge_tts(text=spoken, voice=edge_voice, rate=rate, pitch=pitch, audio_path=mp3_p)
    )
    dur = probe_audio_duration(mp3_p)
    _log(log_cb, f"[VoiceStudio] Edge-TTS pronto ({edge_voice}, {dur:.1f}s, {len(wts)} palavras).")
    return mp3_p, dur, wts


def synthesize_beat_synced_audio(
    beats: list[str],
    work_dir: Path,
    config: dict[str, Any],
    provider: str = "auto",
    voice_style: str = "masculino_energetico",
    pause_sec: float = 0.14,
    log_cb: LogCallback | None = None,
) -> tuple[Path, float, list[tuple[float, float]], list[WordTiming]]:
    """
    TIMING 100% CRAVADO NO MILISSEGUNDO (CENA POR CENA / CARTA POR CARTA):
    Sintetiza cada frase/cena separadamente, remove silêncio morto nas pontas com FFmpeg,
    mede a duração REAL exata de cada bloco e costura tudo num WAV único sem drift!

    Retorna: (wav_final, duracao_total, [(start_s, end_s) por beat], word_timings_exatos).
    """
    beats_dir = work_dir / "beats_audio"
    beats_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"

    norm_wavs: list[Path] = []
    beat_spans: list[tuple[float, float]] = []
    all_words: list[WordTiming] = []
    cursor = 0.0

    # Gera arquivo de pausa limpa (silêncio 24kHz mono) para separar respirações entre cenas
    pause_wav = beats_dir / "_pause.wav"
    if pause_sec > 0.02:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=24000:cl=mono",
                "-t",
                f"{pause_sec:.3f}",
                "-c:a",
                "pcm_s16le",
                str(pause_wav),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    for idx, beat_text in enumerate(beats):
        clean_b = (beat_text or "").strip()
        if not clean_b:
            beat_spans.append((round(cursor, 3), round(cursor, 3)))
            continue
        sub_dir = beats_dir / f"beat_{idx:02d}"
        raw_audio, _, raw_words = synthesize_pro_voice(
            text=clean_b,
            work_dir=sub_dir,
            config=config,
            provider=provider,
            voice_style=voice_style,
            log_cb=None,
        )
        # Padroniza em 24kHz mono PCM e remove silêncio morto no início/fim para corte seco de estúdio!
        trimmed_wav = beats_dir / f"beat_{idx:02d}_trim.wav"
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-i",
                    str(raw_audio),
                    "-af",
                    "silenceremove=start_periods=1:start_duration=0.05:start_threshold=-42dB:stop_periods=-1:stop_duration=0.28:stop_threshold=-42dB",
                    "-ac",
                    "1",
                    "-ar",
                    "24000",
                    "-c:a",
                    "pcm_s16le",
                    str(trimmed_wav),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            b_dur = probe_audio_duration(trimmed_wav)
            if b_dur < 0.35:
                raise RuntimeError("Trim muito curto")
        except Exception:
            subprocess.run(
                [ffmpeg, "-y", "-i", str(raw_audio), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(trimmed_wav)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            b_dur = probe_audio_duration(trimmed_wav)

        beat_start = cursor
        beat_end = cursor + b_dur
        beat_spans.append((round(beat_start, 3), round(beat_end, 3)))

        # Recalibra timings das palavras DENTRO deste bloco curto (3-6s) -> drift zero!
        local_words = _estimate_word_timings(clean_b, b_dur)
        for w in local_words:
            all_words.append(
                WordTiming(
                    text=w.text,
                    start=round(beat_start + w.start, 3),
                    end=round(beat_start + w.end, 3),
                )
            )

        norm_wavs.append(trimmed_wav)
        cursor = beat_end
        if pause_sec > 0.02 and idx < len(beats) - 1:
            norm_wavs.append(pause_wav)
            cursor += pause_sec

    # Concatena todos os blocos num único WAV limpo
    concat_txt = beats_dir / "concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in norm_wavs),
        encoding="utf-8",
    )
    final_wav = work_dir / "narration_synced.wav"
    subprocess.run(
        [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c:a", "pcm_s16le", str(final_wav)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    total_dur = probe_audio_duration(final_wav)
    total_words = sum(len((b or "").split()) for b in beats)
    avg_wpm = int(round((total_words / max(0.5, total_dur)) * 60))
    _log(
        log_cb,
        f"[VoiceStudio] Áudio sincronizado em {len(beats)} blocos exatos ({total_words} palavras em {total_dur:.1f}s • {avg_wpm} WPM — zero drift)!",
    )
    return final_wav, total_dur, beat_spans, all_words


def generate_doc_sfx_pack(out_dir: Path) -> dict[str, Path]:
    """Sintetiza 3 SFX elegantes de documentário (`whoosh`, `pop`, `cash`) sem copyright."""
    base_sfx = generate_sfx_pack(out_dir)
    sr = 24000
    two_pi = 2.0 * math.pi

    # Pop editorial suave (0.18s — entrada de timeline / destaque marca-texto)
    pop_p = out_dir / "sfx_pop.wav"
    if not pop_p.exists():
        n_samp = int(sr * 0.18)
        buf = bytearray(n_samp * 2)
        for i in range(n_samp):
            t = i / sr
            freq = 360.0 + 420.0 * math.exp(-t * 28.0)
            env = math.exp(-t * 24.0) * min(1.0, t * 240.0)
            val = 0.72 * math.sin(two_pi * freq * t) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.9, min(0.9, val)) * 32767))
        with wave.open(str(pop_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)

    # Cash / Market chime limpo (0.58s — gráficos de preço / selos de dólar)
    cash_p = out_dir / "sfx_cash.wav"
    if not cash_p.exists():
        n_samp = int(sr * 0.58)
        buf = bytearray(n_samp * 2)
        for i in range(n_samp):
            t = i / sr
            val = 0.0
            for idx_n, freq in enumerate((1318.51, 1975.53, 2637.02)):  # E6 B6 E7
                nt = t - idx_n * 0.045
                if nt >= 0:
                    env = math.exp(-nt * 8.5) * min(1.0, nt * 220.0)
                    val += 0.28 * math.sin(two_pi * freq * nt) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.9, min(0.9, val)) * 32767))
        with wave.open(str(cash_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)

    return {
        "whoosh": base_sfx["whoosh"],
        "pop": pop_p,
        "cash": cash_p,
    }


def generate_doc_suspense_bed(out_wav: Path, duration_sec: float = 36.0) -> Path:
    """
    Gera uma trilha instrumental sutil de documentário investigativo/mercado (loopável, 100% original).
    Acorde menor cinematográfico (D minor 9) com sub-pulso suave — feita para rodar em ~10% de volume.
    """
    if out_wav.exists() and out_wav.stat().st_size > 100_000:
        return out_wav
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n_samp = int(sr * duration_sec)
    two_pi = 2.0 * math.pi
    buf = bytearray(n_samp * 2)

    # Progressão calma de 4 compassos (Dm -> Bbmaj7 -> F -> A7sus4) em loop perfeito de 36s (9s cada)
    chords = [
        (73.42, 146.83, 220.00, 261.63, 329.63),  # Dm9
        (58.27, 116.54, 174.61, 220.00, 293.66),  # Bbmaj7
        (87.31, 174.61, 220.00, 261.63, 349.23),  # Fmaj
        (55.00, 110.00, 164.81, 220.00, 293.66),  # Asus4
    ]
    bar_s = duration_sec / len(chords)

    for i in range(n_samp):
        t = i / sr
        bar_idx = min(len(chords) - 1, int(t / bar_s))
        local_t = t - bar_idx * bar_s
        # Crossfade suave entre acordes para loop contínuo sem clique
        fade_in = min(1.0, local_t / 1.2)
        fade_out = min(1.0, (bar_s - local_t) / 1.2)
        bar_env = fade_in * fade_out

        # Pulso sutil de relógio investigativo (100 BPM = 0.6s)
        pulse_t = t % 0.6
        pulse = 0.22 * math.exp(-pulse_t * 14.0) * math.sin(two_pi * 65.0 * pulse_t)

        freqs = chords[bar_idx]
        pad = 0.0
        for fi, f in enumerate(freqs):
            w = 0.24 if fi == 0 else (0.14 if fi < 3 else 0.07)
            detune = 1.0 + (0.0012 if fi % 2 else -0.0012)
            pad += w * math.sin(two_pi * f * detune * t)

        # Fade geral nas extremidades do loop
        loop_env = min(1.0, t / 0.8) * min(1.0, (duration_sec - t) / 0.8)
        sample = (pad * bar_env * 0.45 + pulse * 0.35) * loop_env
        struct.pack_into("<h", buf, i * 2, int(max(-0.88, min(0.88, sample)) * 32767))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf)
    return out_wav


def generate_sports_sfx_pack(out_dir: Path) -> dict[str, Path]:
    """
    Sintetiza 3 SFX esportivos de alto impacto (100% sem copyright) para cortes rápidos estilo @yaguilas1:
    - `whoosh`: whip-pan curto e agressivo (~0.24s)
    - `bass_impact`: sub-bass punch para zoom_punch e tela dividida versus (~0.42s)
    - `camera_shutter`: clique duplo seco de câmera DSLR para flash_cut (~0.19s)
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sr = 24000
    two_pi = 2.0 * math.pi
    result: dict[str, Path] = {}

    # 1) sfx_whip_whoosh.wav (0.24s — corte whip-pan rápido com sweep de ar)
    whoosh_p = out_dir / "sfx_whip_whoosh.wav"
    if not whoosh_p.exists():
        n_samp = int(sr * 0.24)
        buf = bytearray(n_samp * 2)
        seed = 5150
        lp1 = 0.0
        lp2 = 0.0
        for i in range(n_samp):
            t = i / sr
            frac = i / max(1, n_samp - 1)
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            # Bandpass sweep rápido: sobe de grave para agudo no pico e fecha seco
            alpha_hi = 0.08 + 0.52 * (math.sin(math.pi * frac) ** 1.1)
            alpha_lo = 0.02 + 0.14 * frac
            lp1 += alpha_hi * (noise - lp1)
            lp2 += alpha_lo * (noise - lp2)
            bp = lp1 - lp2
            env = (math.sin(math.pi * frac) ** 1.2)
            air_tone = 0.26 * math.sin(two_pi * (160.0 + 780.0 * (frac ** 1.4)) * t) * env
            val = max(-0.94, min(0.94, (bp * 1.65 + air_tone) * env * 0.92))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(whoosh_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["whoosh"] = whoosh_p

    # 2) sfx_bass_impact.wav (0.42s — golpe sub-grave + transiente seco de broadcast)
    bass_p = out_dir / "sfx_bass_impact.wav"
    if not bass_p.exists():
        n_samp = int(sr * 0.42)
        buf = bytearray(n_samp * 2)
        seed = 8080
        phase = 0.0
        for i in range(n_samp):
            t = i / sr
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            # Pitch drop agressivo de 150Hz para 44Hz
            freq = 44.0 + 112.0 * math.exp(-t * 22.0)
            phase += two_pi * freq / sr
            sub_env = math.exp(-t * 6.5) * min(1.0, t * 320.0)
            sub = math.tanh(1.6 * math.sin(phase)) * sub_env * 0.82
            punch_click = noise * math.exp(-t * 75.0) * 0.45
            val = max(-0.95, min(0.95, sub + punch_click))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(bass_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["bass_impact"] = bass_p

    # 3) sfx_camera_shutter.wav (0.19s — disparo mecânico DSLR de 2 estágios)
    shutter_p = out_dir / "sfx_camera_shutter.wav"
    if not shutter_p.exists():
        n_samp = int(sr * 0.19)
        buf = bytearray(n_samp * 2)
        seed = 3535
        prev = 0.0
        for i in range(n_samp):
            t = i / sr
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            hp = noise - 0.78 * prev
            prev = noise
            # Dois cliques secos (espelho sobe em t=0.00s, fecha em t=0.055s)
            c1 = math.exp(-t * 115.0) * (0.85 * hp + 0.35 * math.sin(two_pi * 1650.0 * t))
            c2 = 0.0
            if t >= 0.055:
                dt = t - 0.055
                c2 = math.exp(-dt * 95.0) * (0.72 * hp + 0.30 * math.sin(two_pi * 1240.0 * dt))
            val = max(-0.92, min(0.92, (c1 + c2) * 0.90))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(shutter_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["camera_shutter"] = shutter_p

    # 4) sfx_pointer_pop.wav (0.16s — pop nítido para setas vermelhas/amarelas e ??? animados)
    pop_p = out_dir / "sfx_pointer_pop.wav"
    if not pop_p.exists():
        n_samp = int(sr * 0.16)
        buf = bytearray(n_samp * 2)
        for i in range(n_samp):
            t = i / sr
            freq = 440.0 + 620.0 * (1.0 - math.exp(-t * 34.0))
            env = math.exp(-t * 24.0) * min(1.0, t * 280.0)
            val = (0.76 * math.sin(two_pi * freq * t) + 0.18 * math.sin(two_pi * freq * 2.0 * t)) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.92, min(0.92, val)) * 32767))
        with wave.open(str(pop_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["pop"] = pop_p

    return result


def generate_sports_tension_bed(out_wav: Path, duration_sec: float = 30.0) -> Path:
    """
    Gera uma batida esportiva/tensa de plantão viral (128 BPM, loopável em 30s, 100% original).
    Sub-bass pulsante em Lá menor + kick firme + hi-hat de ritmo rápido + pulso de tensão.
    Feita para rodar a ~12% de volume sob a narração acelerada sem abafar a voz.
    """
    if out_wav.exists() and out_wav.stat().st_size > 100_000:
        return out_wav
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n_samp = int(sr * duration_sec)
    two_pi = 2.0 * math.pi
    buf = bytearray(n_samp * 2)

    bpm = 128.0
    beat_s = 60.0 / bpm  # 0.46875s
    sixteenth_s = beat_s / 4.0
    # Progressão tensa de 4 compassos (Am -> F -> Dm -> E)
    bass_roots = (55.00, 43.65, 36.71, 41.20)  # A1, F1, D1, E1
    stab_notes = (
        (220.00, 261.63, 329.63),  # Am
        (174.61, 220.00, 261.63),  # F
        (146.83, 174.61, 220.00),  # Dm
        (164.81, 207.65, 246.94),  # E
    )
    bar_s = beat_s * 4.0
    seed = 2026
    prev_n = 0.0

    for i in range(n_samp):
        t = i / sr
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
        hp_noise = noise - 0.85 * prev_n
        prev_n = noise

        bar_idx = int(t / bar_s) % len(bass_roots)
        beat_in_bar = int(t / beat_s) % 4
        bt = t % beat_s
        step16 = int(t / sixteenth_s) % 16
        st16 = t % sixteenth_s

        # 1) Kick punchy em padrões de trap/esporte (tempos 0, 2.5, 3)
        kick = 0.0
        if step16 in (0, 6, 10, 12):
            kt = st16
            kf = 48.0 + 98.0 * math.exp(-kt * 28.0)
            kick = 0.42 * math.sin(two_pi * kf * kt) * math.exp(-kt * 16.0)

        # 2) Snare/clap seco nos tempos 2 e 4 (step16 == 4 ou 12 -> 4 e 12; deixemos 4 e 12 menos kick no 12)
        snare = 0.0
        if step16 in (4, 12):
            snare = 0.24 * hp_noise * math.exp(-st16 * 32.0)

        # 3) Hi-hat rápido (colcheias e semicolcheias de tensão)
        hh_amp = 0.10 if (step16 % 2 == 0) else (0.06 if step16 in (7, 15) else 0.0)
        hihat = hh_amp * hp_noise * math.exp(-st16 * 85.0)

        # 4) Baixo pulsante oitavado (mantém urgência de plantão esportivo)
        root = bass_roots[bar_idx]
        bass_env = 0.45 + 0.55 * math.exp(-bt * 6.5)
        bass = 0.26 * math.tanh(1.4 * math.sin(two_pi * root * t) + 0.4 * math.sin(two_pi * root * 2.0 * t)) * bass_env

        # 5) Pulso de cordas/synth tenso no tempo 1 e 3
        stab = 0.0
        if beat_in_bar in (0, 2):
            s_env = math.exp(-bt * 5.2) * min(1.0, bt * 90.0)
            for nf in stab_notes[bar_idx]:
                stab += 0.065 * math.sin(two_pi * nf * t) * s_env

        loop_env = min(1.0, t / 0.25) * min(1.0, (duration_sec - t) / 0.25)
        sample = (kick + snare + hihat + bass + stab) * loop_env
        struct.pack_into("<h", buf, i * 2, int(max(-0.90, min(0.90, sample)) * 32767))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf)
    return out_wav


def generate_pack_sfx_pack(out_dir: Path) -> dict[str, Path]:
    """
    Sintetiza os 5 efeitos sonoros exclusivos do Pack Opening 65s (100% sem copyright):
    - `pack_rip`: rasgo crocante de booster foil (~0.55s)
    - `card_flip`: flick rápido de carta virando em 3D (~0.24s)
    - `cash_chime`: sino metálico positivo de dólar para hits (~0.62s)
    - `sad_thud`: batida grave divertida para cartas baratas/bust (~0.42s)
    - `riser`: tensão crescente / drumroll antes da 5ª carta Chase (~1.9s)
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sr = 24000
    two_pi = 2.0 * math.pi
    result: dict[str, Path] = {}

    # 1) pack_rip.wav (0.55s — foil crackle + tear sweep)
    rip_p = out_dir / "pack_rip.wav"
    if not rip_p.exists():
        n_samp = int(sr * 0.55)
        buf = bytearray(n_samp * 2)
        seed = 4242
        prev = 0.0
        for i in range(n_samp):
            t = i / sr
            frac = i / max(1, n_samp - 1)
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            # Filtro passa-alta simples para textura crocante de embalagem metalizada
            hp = noise - 0.72 * prev
            prev = noise
            crackle = 1.0 if ((i // 110) % 3 != 0) else 0.35
            env = (math.sin(math.pi * frac) ** 0.7) * (1.0 - 0.25 * frac)
            val = max(-0.92, min(0.92, hp * crackle * env * 0.75))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(rip_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["pack_rip"] = rip_p

    # 2) card_flip.wav (0.24s — snap rápido + ar)
    flip_p = out_dir / "card_flip.wav"
    if not flip_p.exists():
        n_samp = int(sr * 0.24)
        buf = bytearray(n_samp * 2)
        seed = 9091
        lp = 0.0
        for i in range(n_samp):
            t = i / sr
            frac = i / max(1, n_samp - 1)
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            lp = lp + 0.28 * (noise - lp)
            env = math.sin(math.pi * frac) ** 1.3
            snap = 0.38 * math.sin(two_pi * (280.0 + 720.0 * frac) * t) * math.exp(-t * 18.0)
            val = max(-0.9, min(0.9, (lp * 0.65 * env + snap) * 0.85))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(flip_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["card_flip"] = flip_p

    # 3) cash_chime.wav (0.64s — acorde alegre brilhante de dinheiro/hit)
    chime_p = out_dir / "cash_chime.wav"
    if not chime_p.exists():
        n_samp = int(sr * 0.64)
        buf = bytearray(n_samp * 2)
        notes = (1046.50, 1318.51, 1567.98, 2093.00)  # C6 E6 G6 C7
        for i in range(n_samp):
            t = i / sr
            val = 0.0
            for ni, freq in enumerate(notes):
                nt = t - ni * 0.045
                if nt >= 0.0:
                    env = math.exp(-nt * 7.2) * min(1.0, nt * 240.0)
                    val += 0.24 * (math.sin(two_pi * freq * nt) + 0.25 * math.sin(two_pi * freq * 2.0 * nt)) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.92, min(0.92, val)) * 32767))
        with wave.open(str(chime_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["cash_chime"] = chime_p

    # 4) sad_thud.wav (0.42s — queda curta engraçada para carta barata)
    thud_p = out_dir / "sad_thud.wav"
    if not thud_p.exists():
        n_samp = int(sr * 0.42)
        buf = bytearray(n_samp * 2)
        for i in range(n_samp):
            t = i / sr
            freq = 185.0 * math.exp(-t * 3.8) + 62.0
            env = math.exp(-t * 7.5) * min(1.0, t * 180.0)
            val = (0.72 * math.sin(two_pi * freq * t) + 0.18 * math.sin(two_pi * freq * 1.5 * t)) * env
            struct.pack_into("<h", buf, i * 2, int(max(-0.9, min(0.9, val)) * 32767))
        with wave.open(str(thud_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["sad_thud"] = thud_p

    # 5) riser.wav (1.90s — crescendo cinematográfico + batida acelerando antes da Carta 5!)
    riser_p = out_dir / "riser.wav"
    if not riser_p.exists():
        dur_r = 1.90
        n_samp = int(sr * dur_r)
        buf = bytearray(n_samp * 2)
        seed = 7777
        lp = 0.0
        for i in range(n_samp):
            t = i / sr
            frac = i / max(1, n_samp - 1)
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            noise = (seed / 0x7FFFFFFF) * 2.0 - 1.0
            alpha = 0.03 + 0.34 * (frac ** 1.6)
            lp = lp + alpha * (noise - lp)
            # Pulso acelerando tipo drumroll (de 4Hz até 14Hz)
            pulse_phase = two_pi * (4.0 * t + 5.0 * t * t / dur_r)
            pulse = 0.5 + 0.5 * math.sin(pulse_phase)
            sweep = 0.38 * math.sin(two_pi * (110.0 + 420.0 * (frac ** 1.8)) * t)
            tail_fade = min(1.0, (dur_r - t) / 0.08)
            env = (frac ** 1.35) * tail_fade
            val = max(-0.92, min(0.92, (lp * 0.65 + sweep) * (0.55 + 0.45 * pulse) * env * 0.95))
            struct.pack_into("<h", buf, i * 2, int(val * 32767))
        with wave.open(str(riser_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(buf)
    result["riser"] = riser_p

    return result


def generate_lofi_cozy_bed(out_wav: Path, duration_sec: float = 32.0) -> Path:
    """
    Gera uma trilha instrumental cozy lo-fi / upbeat quente (100% original, loopável em 32s).
    Progressão de piano elétrico suave (Fmaj7 -> Em7 -> Dm7 -> Cmaj7) com pulso leve a 90 BPM.
    Ideal para rodar em ~10% de volume sob narração de Pack Opening.
    """
    if out_wav.exists() and out_wav.stat().st_size > 100_000:
        return out_wav
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n_samp = int(sr * duration_sec)
    two_pi = 2.0 * math.pi
    buf = bytearray(n_samp * 2)

    chords = [
        (174.61, 220.00, 261.63, 329.63),  # Fmaj7
        (164.81, 196.00, 246.94, 293.66),  # Em7
        (146.83, 174.61, 220.00, 261.63),  # Dm7
        (130.81, 164.81, 196.00, 246.94),  # Cmaj7
    ]
    bar_s = duration_sec / len(chords)  # 8s per chord (3 bars of 90 BPM = 2s/bar x 4)
    beat_s = 60.0 / 90.0  # 0.6667s

    for i in range(n_samp):
        t = i / sr
        bar_idx = min(len(chords) - 1, int(t / bar_s))
        local_t = t - bar_idx * bar_s
        fade_in = min(1.0, local_t / 0.35)
        fade_out = min(1.0, (bar_s - local_t) / 0.45)
        bar_env = fade_in * fade_out

        # Acorde estilo Rhodes quente com leve tremolo cozy
        trem = 0.88 + 0.12 * math.sin(two_pi * 2.2 * t)
        chord = chords[bar_idx]
        keys = 0.0
        for fi, f in enumerate(chord):
            w = 0.26 if fi == 0 else 0.16
            keys += w * (math.sin(two_pi * f * t) + 0.14 * math.sin(two_pi * f * 2.0 * t)) * trem

        # Kick macio no beat 1 e 3, estalo leve tipo rimshot no beat 2 e 4
        beat_idx = int(t / beat_s) % 4
        bt = t % beat_s
        perc = 0.0
        if beat_idx in (0, 2):
            kick_f = 95.0 * math.exp(-bt * 24.0) + 48.0
            perc = 0.28 * math.sin(two_pi * kick_f * bt) * math.exp(-bt * 16.0)
        else:
            perc = 0.11 * math.sin(two_pi * 520.0 * bt) * math.exp(-bt * 38.0)

        # Arpejo doce bem sutil nas notas do acorde
        arp_step = int(t / (beat_s * 0.5)) % len(chord)
        at = t % (beat_s * 0.5)
        arp = 0.08 * math.sin(two_pi * (chord[arp_step] * 2.0) * at) * math.exp(-at * 9.0)

        loop_env = min(1.0, t / 0.5) * min(1.0, (duration_sec - t) / 0.5)
        sample = (keys * bar_env * 0.48 + perc + arp) * loop_env
        struct.pack_into("<h", buf, i * 2, int(max(-0.88, min(0.88, sample)) * 32767))

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf)
    return out_wav
