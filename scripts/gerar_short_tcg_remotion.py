"""Gera um Short 1080x1920@60fps de Abertura de Pack TCG (Magic ou Pokémon) no Remotion Studio
com cartas oficiais HD, preços reais de mercado, brilho holográfico 3D, placar ao vivo, SFX e voz expressiva!

Uso:
  .venv\\Scripts\\python.exe scripts\\gerar_short_tcg_remotion.py --jogo magic
  .venv\\Scripts\\python.exe scripts\\gerar_short_tcg_remotion.py --jogo pokemon
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src import build_runtime_config, load_config
from src.remotion_bridge import (
    REMOTION_PUBLIC_JOBS,
    render_remotion_composition,
    stage_asset_for_remotion,
    stage_sfx_for_job,
)
from src.tcg_fetcher import fetch_magic_booster_pack, fetch_pokemon_booster_pack
from src.video_engine import _generate_cinematic_bed
from src.voice_studio import synthesize_pro_voice


def main() -> None:
    parser = argparse.ArgumentParser(description="Gerador de Short 60fps TCG Pack Opening via Remotion")
    parser.add_argument("--jogo", choices=["magic", "pokemon"], default="magic")
    parser.add_argument("--cartas", type=int, default=5)
    parser.add_argument("--voz", choices=["auto", "gemini_tts", "omnivoice", "edge_tts"], default="auto")
    args = parser.parse_args()

    cfg = build_runtime_config(load_config(), "gta_vi")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    job_id = f"tcg_{args.jogo}_{stamp}"
    job_public = REMOTION_PUBLIC_JOBS / job_id
    tmp_work = BASE_DIR / "temp" / job_id
    tmp_work.mkdir(parents=True, exist_ok=True)

    print(f"[1/4] Buscando booster pack real ({args.jogo.upper()}) via API oficial gratuita...", flush=True)
    if args.jogo == "pokemon":
        pack_title, pack_cost, raw_cards = fetch_pokemon_booster_pack(tmp_work / "cards", num_cards=args.cartas)
    else:
        pack_title, pack_cost, raw_cards = fetch_magic_booster_pack(tmp_work / "cards", num_cards=args.cartas)

    print(f"      Pack montado: {pack_title} ({len(raw_cards)} cartas)!", flush=True)

    staged_cards = []
    total_brl = 0.0
    for idx, c in enumerate(raw_cards):
        rel_img = stage_asset_for_remotion(Path(c["imagePath"]), job_public, target_name=f"card_{idx:02d}{Path(c['imagePath']).suffix}")
        total_brl += float(c["priceBrl"])
        staged_cards.append(
            {
                "name": c["name"],
                "setName": c["setName"],
                "rarity": c["rarity"],
                "imageSrc": rel_img,
                "priceUsd": c["priceUsd"],
                "priceBrl": c["priceBrl"],
                "isChase": c["isChase"],
            }
        )

    best_card = staged_cards[-1]
    profit = total_brl - pack_cost
    narration_text = (
        f"Será que vale a pena abrir esse pacote de {int(pack_cost)} reais ou deixar lacrado? "
        f"Bora conferir carta por carta! Começamos tranquilo, somando uns trocados no saldo... "
        f"mas segura até a última carta porque o final vai surpreender! "
        f"Olha essa última carta: {best_card['name']}, valendo {int(round(best_card['priceBrl']))} reais! "
        + (
            f"Deu um lucro absurdo de {int(round(profit))} reais! Você abriria ou vendia lacrado? Comenta aí!"
            if profit > 0
            else "Infelizmente dessa vez o pacote deu prejuízo! Você arriscaria abrir? Comenta aí!"
        )
    )

    print(f"[2/4] Gerando voz realista ({args.voz}) + trilha + SFX...", flush=True)
    voice_path, voice_dur, _ = synthesize_pro_voice(
        text=narration_text,
        work_dir=tmp_work,
        config=cfg,
        provider=args.voz,
        voice_style="masculino_energetico",
        log_cb=lambda m: print(m, flush=True),
    )
    rel_voice = stage_asset_for_remotion(voice_path, job_public, target_name=f"narration{voice_path.suffix}")
    bed_path = _generate_cinematic_bed(tmp_work, niche_id="gta_vi")
    rel_music = stage_asset_for_remotion(bed_path, job_public, target_name="music.wav")
    sfx = stage_sfx_for_job(job_public)

    logo_path = BASE_DIR / "nichos" / "gta_vi" / "assets" / "branding" / "logo_gta_vi.png"
    rel_logo = stage_asset_for_remotion(logo_path, job_public, target_name="logo.png") if logo_path.exists() else ""
    avatar_path = BASE_DIR / "assets" / "avatars" / "nerd_girl_avatar.png"
    rel_avatar = stage_asset_for_remotion(avatar_path, job_public, target_name="avatar.png") if avatar_path.exists() else ""

    sec_per_card = max(3.2, (voice_dur - 2.4) / max(1, len(staged_cards)))
    props = {
        "channelName": "Vice Radar",
        "channelHandle": "@viceradar",
        "logoSrc": rel_logo,
        "accentColor": "#F59E0B" if args.jogo == "magic" else "#FF2ED1",
        "packTitle": pack_title,
        "packCost": pack_cost,
        "currencySymbol": "R$",
        "cards": staged_cards,
        "secondsPerCard": round(sec_per_card, 2),
        "musicAudioSrc": rel_music,
        "sfxDingSrc": sfx["ding"],
        "sfxJackpotSrc": sfx["jackpot"],
        "narrationAudioSrc": rel_voice,
        "avatarSrc": rel_avatar,
        "ctaText": "COMENTA: ABRIRIA OU DEIXAVA LACRADO? 👇",
    }

    out_dir = BASE_DIR / "nichos" / "gta_vi" / "output"
    out_mp4 = out_dir / f"{stamp}_remotion_60fps_tcg_{args.jogo}.mp4"
    print(f"[3/4] Renderizando vídeo 1080x1920@60fps no Remotion Studio...", flush=True)
    render_remotion_composition(
        composition_id="TcgPackOpening",
        props=props,
        output_mp4=out_mp4,
        job_id=job_id,
        cleanup_job=True,
        log_cb=lambda m: print(m, flush=True),
    )
    print(f"[4/4] PRONTO! Arquivo salvo em: {out_mp4}", flush=True)


if __name__ == "__main__":
    main()
