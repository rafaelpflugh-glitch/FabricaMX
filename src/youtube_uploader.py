"""Upload e Agendamento Opcional no YouTube Studio via Playwright + Chrome Real.

Regras:
- Usa `launch_persistent_context` com `channel="chrome"` (Chrome real instalado no Windows),
  `headless=False` por padrão, perfil isolado por canal em `assets/profiles/yt_<club>/`
  e `--disable-blink-features=AutomationControlled`.
- Ação `connect_youtube_account` abre apenas o Chrome dedicado em `https://studio.youtube.com`
  para login manual único do usuário.
- Suporta seletores em Português-BR (padrão do Studio) com fallback em Inglês.
- Upload da legenda `.srt` em Elementos do vídeo -> Legendas é best-effort (loga aviso e segue se falhar).
- Em qualquer erro ou timeout de seletor, salva `upload_error.png` na pasta do vídeo e retorna
  erro limpo para o item ir para `erro_manual` sem travar a fila.
"""

from __future__ import annotations

import importlib.util
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src import BASE_DIR, slugify

LogCallback = Callable[[str], None]

PROFILES_ROOT = BASE_DIR / "assets" / "profiles"
YT_STUDIO_URL = "https://studio.youtube.com"

CHROME_CANDIDATE_PATHS = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe",
)

PT_BR_MONTHS = (
    "",
    "jan.",
    "fev.",
    "mar.",
    "abr.",
    "mai.",
    "jun.",
    "jul.",
    "ago.",
    "set.",
    "out.",
    "nov.",
    "dez.",
)


def _log(log_cb: LogCallback | None, msg: str) -> None:
    if log_cb:
        log_cb(msg)


def get_club_profile_dir(club_slug: str) -> Path:
    safe = slugify(club_slug or "default", 28) or "default"
    p = PROFILES_ROOT / f"yt_{safe}"
    p.mkdir(parents=True, exist_ok=True)
    return p


def check_playwright_ready() -> tuple[bool, str]:
    """Verifica de forma limpa se `playwright` e o Google Chrome real estão disponíveis."""
    if importlib.util.find_spec("playwright") is None:
        return (
            False,
            "Pacote 'playwright' não instalado no ambiente Python (.venv). Execute: .\\.venv\\Scripts\\pip.exe install playwright",
        )
    chrome_exe = next((p for p in CHROME_CANDIDATE_PATHS if p.exists()), None)
    if chrome_exe is None:
        return (
            False,
            "Google Chrome não encontrado nos caminhos padrão do Windows (necessário para channel='chrome').",
        )
    return True, f"Playwright pronto (Chrome: {chrome_exe})"


def _launch_persistent_chrome(pw: Any, profile_dir: Path, headless: bool = False) -> Any:
    """Abre contexto persistente no Chrome real com flags anti-detecção leves."""
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        channel="chrome",
        headless=headless,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--start-maximized",
        ],
        no_viewport=True,
        locale="pt-BR",
    )


def connect_youtube_account(
    club_slug: str,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Abre o Chrome no perfil isolado `assets/profiles/yt_<club>/` em `https://studio.youtube.com`
    para o usuário fazer login manual único. Aguarda até a janela ser fechada.
    """
    ok, detail = check_playwright_ready()
    if not ok:
        return {"ok": False, "error": detail}

    from playwright.sync_api import sync_playwright

    profile_dir = get_club_profile_dir(club_slug)
    _log(log_cb, f"[YT Conectar] Abrindo Chrome dedicado ({profile_dir.name}) em {YT_STUDIO_URL}...")
    try:
        with sync_playwright() as pw:
            ctx = _launch_persistent_chrome(pw, profile_dir=profile_dir, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(YT_STUDIO_URL, wait_until="domcontentloaded", timeout=45_000)
            _log(
                log_cb,
                "[YT Conectar] Faça login na conta Google/YouTube do canal nesta janela e feche o Chrome ao concluir.",
            )
            # Aguarda o usuário fechar a janela do Chrome dedicado
            while len(ctx.pages) > 0:
                try:
                    if page.is_closed():
                        break
                    page.wait_for_timeout(600)
                except Exception:
                    break
            try:
                ctx.close()
            except Exception:
                pass
        _log(log_cb, f"[YT Conectar] Sessão salva em {profile_dir}.")
        return {"ok": True, "profile_dir": str(profile_dir)}
    except Exception as exc:
        err = f"Falha ao abrir Chrome dedicado: {exc}"
        _log(log_cb, f"[YT Conectar] ERRO: {err}")
        return {"ok": False, "error": err}


def _click_first(page: Any, selectors: list[str], timeout_ms: int = 8000, label: str = "") -> bool:
    """Tenta clicar no primeiro seletor visível/habilitado da lista (suporte PT-BR + EN)."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=2500)
                    return True
            except Exception:
                continue
        page.wait_for_timeout(250)
    return False


def _fill_textbox(page: Any, selectors: list[str], text: str, timeout_ms: int = 10_000) -> bool:
    """Preenche campo contenteditable ou input do YouTube Studio limpando antes (Ctrl+A + Backspace)."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if loc.count() > 0 and loc.is_visible():
                    loc.click(timeout=2500)
                    page.keyboard.press("Control+A")
                    page.keyboard.press("Backspace")
                    page.wait_for_timeout(120)
                    # Usa insert_text para preservar quebras de linha, acentos e emojis sem perder caracteres
                    page.keyboard.insert_text(text)
                    page.wait_for_timeout(200)
                    return True
            except Exception:
                continue
        page.wait_for_timeout(250)
    return False


def _try_upload_srt_best_effort(page: Any, srt_path: Path | None, log_cb: LogCallback | None = None) -> bool:
    """
    Tenta enviar a legenda `.srt` em Elementos do vídeo -> Legendas de forma best-effort.
    Se qualquer seletor falhar, fecha submodais e retorna False sem abortar o upload do vídeo.
    """
    if not srt_path or not srt_path.exists():
        return False
    try:
        _log(log_cb, f"[YT Upload] Tentando anexar legenda .srt ({srt_path.name}) [best-effort]...")
        clicked_add = _click_first(
            page,
            [
                "#subtitles-button",
                "ytcp-button#subtitles-button",
                'button:has-text("Adicionar"):near(:text("Legendas"))',
                'ytcp-button:has-text("Adicionar"):near(:text("Legendas"))',
                'button:has-text("Add"):near(:text("Subtitles"))',
                'ytcp-button:has-text("Add"):near(:text("Subtitles"))',
            ],
            timeout_ms=5500,
        )
        if not clicked_add:
            _log(log_cb, "[YT Upload] Aviso: botão de Legendas não disponível neste momento (best-effort); seguindo...")
            return False

        page.wait_for_timeout(1200)
        clicked_up = _click_first(
            page,
            [
                'button:has-text("Enviar arquivo")',
                'ytcp-button:has-text("Enviar arquivo")',
                'div:has-text("Enviar arquivo")',
                'button:has-text("Upload file")',
                'ytcp-button:has-text("Upload file")',
            ],
            timeout_ms=6000,
        )
        if not clicked_up:
            page.keyboard.press("Escape")
            _log(log_cb, "[YT Upload] Aviso: opção 'Enviar arquivo' de legenda não encontrada; seguindo...")
            return False

        page.wait_for_timeout(600)
        # Seleciona "Com marcações de tempo" / "With timing" e clica Continuar / Continue
        _click_first(
            page,
            [
                'tp-yt-paper-radio-button:has-text("Com marcações de tempo")',
                'tp-yt-paper-radio-button:has-text("With timing")',
            ],
            timeout_ms=3000,
        )
        _click_first(
            page,
            [
                'ytcp-button:has-text("Continuar")',
                'button:has-text("Continuar")',
                'ytcp-button:has-text("Continue")',
                'button:has-text("Continue")',
            ],
            timeout_ms=4000,
        )
        page.wait_for_timeout(500)

        # Anexa o arquivo .srt ao input[type=file] do modal de legenda
        file_inputs = page.locator('input[type="file"]')
        cnt = file_inputs.count()
        attached = False
        for i in range(cnt - 1, -1, -1):
            try:
                fi = file_inputs.nth(i)
                acc = str(fi.get_attribute("accept") or "").lower()
                if "srt" in acc or "sbv" in acc or "vtt" in acc or i == cnt - 1:
                    fi.set_input_files(str(srt_path))
                    attached = True
                    break
            except Exception:
                continue

        if not attached:
            page.keyboard.press("Escape")
            _log(log_cb, "[YT Upload] Aviso: input de arquivo .srt não encontrado; seguindo...")
            return False

        page.wait_for_timeout(1800)
        _click_first(
            page,
            [
                "#publish-button",
                'ytcp-button:has-text("Concluído")',
                'button:has-text("Concluído")',
                'ytcp-button:has-text("Done")',
                'button:has-text("Done")',
            ],
            timeout_ms=6000,
        )
        page.wait_for_timeout(800)
        _log(log_cb, "[YT Upload] Legenda .srt anexada com sucesso!")
        return True
    except Exception as exc:
        _log(log_cb, f"[YT Upload] Aviso (best-effort .srt): {exc} — continuando upload normalmente.")
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
        except Exception:
            pass
        return False


def _format_studio_date_ptbr(dt: datetime) -> str:
    """Formata data compatível com o datepicker do YouTube Studio em PT-BR (ex.: `25 de dez. de 2026`)."""
    mon = PT_BR_MONTHS[dt.month]
    return f"{dt.day} de {mon} de {dt.year}"


def _fill_schedule_datetime(page: Any, scheduled_for_brt: str, log_cb: LogCallback | None = None) -> None:
    """Preenche data e hora exatas na etapa Visibilidade -> Programar do YouTube Studio."""
    dt = datetime.strptime(scheduled_for_brt.strip()[:16], "%Y-%m-%d %H:%M")
    date_pt = _format_studio_date_ptbr(dt)
    date_slash = dt.strftime("%d/%m/%Y")
    time_hm = dt.strftime("%H:%M")

    # Expande ou seleciona "Programar" / "Schedule"
    clicked_sched = _click_first(
        page,
        [
            "#second-container-expand-button",
            "#schedule-radio-button",
            'tp-yt-paper-radio-button[name="SCHEDULE"]',
            'tp-yt-paper-radio-button:has-text("Programar")',
            'tp-yt-paper-radio-button:has-text("Schedule")',
        ],
        timeout_ms=10_000,
    )
    if not clicked_sched:
        raise RuntimeError("Não foi possível selecionar a opção 'Programar / Schedule' na aba Visibilidade.")
    page.wait_for_timeout(800)

    # Abre o seletor de data e digita a data exata
    date_opened = _click_first(
        page,
        [
            "#datepicker-trigger",
            'ytcp-text-dropdown-trigger#datepicker-trigger',
            'ytcp-dropdown-trigger[aria-label*="data"]',
            'ytcp-dropdown-trigger[aria-label*="date"]',
        ],
        timeout_ms=8000,
    )
    if not date_opened:
        raise RuntimeError("Campo de data de agendamento (#datepicker-trigger) não encontrado.")
    page.wait_for_timeout(500)

    date_input_ok = False
    for candidate_date in (date_pt, date_slash):
        if _fill_textbox(
            page,
            [
                "ytcp-date-picker input",
                "tp-yt-paper-dialog ytcp-date-picker input",
                'input[aria-label*="data"]',
                'input[aria-label*="Date"]',
            ],
            candidate_date,
            timeout_ms=4500,
        ):
            page.keyboard.press("Enter")
            page.wait_for_timeout(500)
            date_input_ok = True
            break
    if not date_input_ok:
        raise RuntimeError("Não foi possível preencher o campo de data no datepicker do YouTube Studio.")

    # Preenche hora exata (HH:MM)
    time_ok = _fill_textbox(
        page,
        [
            "#time-of-day-container input",
            "ytcp-form-input-container#time-of-day-container input",
            'input[aria-label*="hora"]',
            'input[aria-label*="Horário"]',
            'input[aria-label*="Time"]',
        ],
        time_hm,
        timeout_ms=7000,
    )
    if not time_ok:
        raise RuntimeError("Campo de horário (#time-of-day-container input) não encontrado.")
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    _log(log_cb, f"[YT Upload] Data/hora preenchida: {date_slash} às {time_hm} (BRT).")


def upload_short_to_youtube_studio(
    *,
    club_slug: str,
    video_path: Path,
    youtube_title: str,
    youtube_description: str,
    scheduled_for_brt: str = "",
    srt_path: Path | None = None,
    mode: str = "schedule",
    headless: bool = False,
    log_cb: LogCallback | None = None,
) -> dict[str, Any]:
    """
    Sobe o Short `.mp4` no YouTube Studio via Playwright + Chrome real com perfil persistente.

    Args:
        mode: `"schedule"` (Programar na data/hora do slot) ou `"draft"` (Privado / Rascunho Seguro).
    Returns:
        dict com `ok`, `final_status` (`programado_yt` | `pronto` | `erro_manual`), `error`, `screenshot_path`.
    """
    vp = Path(video_path)
    if not vp.exists():
        return {"ok": False, "final_status": "erro_manual", "error": f"Vídeo não encontrado: {vp}"}

    ok, detail = check_playwright_ready()
    if not ok:
        return {"ok": False, "final_status": "erro_manual", "error": detail}

    from playwright.sync_api import sync_playwright

    profile_dir = get_club_profile_dir(club_slug)
    err_shot = vp.parent / "upload_error.png"
    is_draft = mode.lower().strip() in ("draft", "rascunho", "playwright rascunho")

    _log(
        log_cb,
        f"[YT Upload] Iniciando {'Rascunho Seguro (Privado)' if is_draft else f'Programação ({scheduled_for_brt} BRT)'} "
        f"no perfil '{profile_dir.name}'...",
    )

    page = None
    ctx = None
    try:
        with sync_playwright() as pw:
            ctx = _launch_persistent_chrome(pw, profile_dir=profile_dir, headless=headless)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(20_000)

            # 1) Abre YouTube Studio e valida sessão autenticada
            page.goto(YT_STUDIO_URL, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(3000)
            cur_url = (page.url or "").lower()
            if "accounts.google.com" in cur_url or "signin" in cur_url:
                raise RuntimeError(
                    "Sessão do YouTube Studio não autenticada. Clique em 'Conectar YT' na aba Agenda e faça login."
                )

            # 2) Clica em Criar -> Enviar vídeos
            clicked_create = _click_first(
                page,
                [
                    "#create-icon",
                    "ytcp-button#create-icon",
                    'ytcp-button:has-text("Criar")',
                    'button:has-text("Criar")',
                    'ytcp-button:has-text("Create")',
                    'button:has-text("Create")',
                ],
                timeout_ms=15_000,
            )
            if not clicked_create:
                raise RuntimeError("Botão 'Criar / Create' não encontrado no YouTube Studio (verifique se está logado).")
            page.wait_for_timeout(500)

            clicked_upload = _click_first(
                page,
                [
                    "#text-item-0",
                    'tp-yt-paper-item:has-text("Enviar vídeos")',
                    'tp-yt-paper-item:has-text("Upload videos")',
                    'yt-formatted-string:has-text("Enviar vídeos")',
                    'yt-formatted-string:has-text("Upload videos")',
                ],
                timeout_ms=8000,
            )
            if not clicked_upload:
                raise RuntimeError("Item 'Enviar vídeos / Upload videos' não encontrado no menu Criar.")
            page.wait_for_timeout(800)

            # 3) Envia o arquivo .mp4
            file_input = page.locator('input[type="file"]').first
            file_input.wait_for(state="attached", timeout=15_000)
            file_input.set_input_files(str(vp))
            _log(log_cb, f"[YT Upload] Arquivo enviado: {vp.name}. Aguardando tela de Detalhes...")

            # Aguarda os campos de Título/Descrição aparecerem
            page.locator("#title-textarea, ytcp-social-suggestions-textbox").first.wait_for(
                state="visible", timeout=35_000
            )
            page.wait_for_timeout(1200)

            # 4) Preenche Título e Descrição
            clean_title = (youtube_title or vp.stem).strip()[:100]
            clean_desc = (youtube_description or "").strip()[:4900]

            if not _fill_textbox(
                page,
                [
                    "#title-textarea #textbox",
                    'ytcp-social-suggestions-textbox[id="title-textarea"] #textbox',
                    'div[aria-label*="título" i][contenteditable="true"]',
                    'div[aria-label*="title" i][contenteditable="true"]',
                ],
                clean_title,
                timeout_ms=12_000,
            ):
                raise RuntimeError("Campo de Título não encontrado nos Detalhes do vídeo.")

            if clean_desc:
                _fill_textbox(
                    page,
                    [
                        "#description-textarea #textbox",
                        'ytcp-social-suggestions-textbox[id="description-textarea"] #textbox',
                        'div[aria-label*="descrição" i][contenteditable="true"]',
                        'div[aria-label*="description" i][contenteditable="true"]',
                    ],
                    clean_desc,
                    timeout_ms=10_000,
                )

            # 5) Marca "Não, não é conteúdo para crianças"
            kids_ok = _click_first(
                page,
                [
                    'tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]',
                    'tp-yt-paper-radio-button:has-text("Não, não é conteúdo para crianças")',
                    'tp-yt-paper-radio-button:has-text("No, it\'s not made for kids")',
                ],
                timeout_ms=10_000,
            )
            if not kids_ok:
                raise RuntimeError("Opção 'Não, não é conteúdo para crianças' não encontrada.")
            page.wait_for_timeout(400)

            # 6) Avançar -> Elementos do vídeo (best-effort .srt)
            next_selectors = [
                "#next-button",
                'ytcp-button#next-button',
                'ytcp-button:has-text("Avançar")',
                'button:has-text("Avançar")',
                'ytcp-button:has-text("Next")',
                'button:has-text("Next")',
            ]
            if not _click_first(page, next_selectors, timeout_ms=10_000):
                raise RuntimeError("Botão 'Avançar' (Detalhes -> Elementos) não encontrado.")
            page.wait_for_timeout(1200)

            _try_upload_srt_best_effort(page, Path(srt_path) if srt_path else None, log_cb=log_cb)

            # 7) Avançar (Elementos -> Verificações) e Avançar (Verificações -> Visibilidade)
            if not _click_first(page, next_selectors, timeout_ms=10_000):
                raise RuntimeError("Botão 'Avançar' (Elementos -> Verificações) não encontrado.")
            page.wait_for_timeout(1000)

            if not _click_first(page, next_selectors, timeout_ms=10_000):
                raise RuntimeError("Botão 'Avançar' (Verificações -> Visibilidade) não encontrado.")
            page.wait_for_timeout(1200)

            # 8) Visibilidade: Modo Rascunho Seguro (Privado) OU Modo Programar
            if is_draft or not scheduled_for_brt:
                priv_ok = _click_first(
                    page,
                    [
                        'tp-yt-paper-radio-button[name="PRIVATE"]',
                        'tp-yt-paper-radio-button:has-text("Privado")',
                        'tp-yt-paper-radio-button:has-text("Private")',
                    ],
                    timeout_ms=10_000,
                )
                if not priv_ok:
                    raise RuntimeError("Opção 'Privado / Private' não encontrada para Rascunho Seguro.")
                page.wait_for_timeout(500)
                done_ok = _click_first(
                    page,
                    [
                        "#done-button",
                        'ytcp-button#done-button',
                        'ytcp-button:has-text("Salvar")',
                        'button:has-text("Salvar")',
                        'ytcp-button:has-text("Save")',
                        'button:has-text("Save")',
                    ],
                    timeout_ms=10_000,
                )
                if not done_ok:
                    raise RuntimeError("Botão 'Salvar / Save' não encontrado.")
                final_status = "pronto"
                label_done = "Salvo como Privado (Rascunho Seguro)"
            else:
                _fill_schedule_datetime(page, scheduled_for_brt, log_cb=log_cb)
                done_ok = _click_first(
                    page,
                    [
                        "#done-button",
                        'ytcp-button#done-button',
                        'ytcp-button:has-text("Programar")',
                        'button:has-text("Programar")',
                        'ytcp-button:has-text("Schedule")',
                        'button:has-text("Schedule")',
                    ],
                    timeout_ms=10_000,
                )
                if not done_ok:
                    raise RuntimeError("Botão final 'Programar / Schedule' (#done-button) não encontrado.")
                final_status = "programado_yt"
                label_done = f"Programado no YouTube Studio para {scheduled_for_brt} BRT"

            # Aguarda confirmação de envio / conclusão do upload (até 90s para arquivos ~15-30MB)
            _log(log_cb, "[YT Upload] Aguardando confirmação final do YouTube Studio...")
            confirmed = False
            deadline_up = time.monotonic() + 90.0
            while time.monotonic() < deadline_up:
                try:
                    if page.locator(
                        'ytcp-video-share-dialog, #dialog-title:has-text("Vídeo programado"), '
                        '#dialog-title:has-text("Video scheduled"), #dialog-title:has-text("Vídeo salvo"), '
                        '#dialog-title:has-text("Video published")'
                    ).count() > 0:
                        confirmed = True
                        break
                    # Também considera concluído se o modal de upload fechou após clicar Salvar/Programar
                    if page.locator("ytcp-uploads-dialog").count() == 0:
                        confirmed = True
                        break
                except Exception:
                    pass
                page.wait_for_timeout(1200)

            page.wait_for_timeout(1500)
            try:
                ctx.close()
            except Exception:
                pass

            if not confirmed:
                _log(log_cb, "[YT Upload] Aviso: tempo de confirmação excedido após clique final; verifique no Studio.")
            _log(log_cb, f"[YT Upload] ✔ {label_done}!")
            return {
                "ok": True,
                "final_status": final_status,
                "mode": "draft" if is_draft else "schedule",
                "message": label_done,
                "screenshot_path": "",
            }

    except Exception as exc:
        err_msg = re.sub(r"\s+", " ", str(exc)).strip()[:340]
        shot_saved = ""
        if page is not None:
            try:
                page.screenshot(path=str(err_shot), full_page=True)
                shot_saved = str(err_shot)
                _log(log_cb, f"[YT Upload] Screenshot de erro salvo em: {err_shot}")
            except Exception:
                pass
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        _log(log_cb, f"[YT Upload] ERRO (erro_manual): {err_msg}")
        return {
            "ok": False,
            "final_status": "erro_manual",
            "error": err_msg,
            "screenshot_path": shot_saved,
        }
