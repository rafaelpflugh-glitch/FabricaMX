import React from "react";
import {
  AbsoluteFill,
  Audio,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { ChannelHeader } from "../components/ChannelHeader";
import { TcgCardItem, TcgPackOpeningProps } from "../types";

const resolveSrc = (s: string) => (s.startsWith("http") ? s : staticFile(s));

const CardRevealScene: React.FC<{
  card: TcgCardItem;
  currency: string;
  accentColor: string;
  sfxDingSrc?: string;
  sfxJackpotSrc?: string;
}> = ({ card, currency, accentColor, sfxDingSrc, sfxJackpotSrc }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const flip = spring({
    frame,
    fps,
    config: { damping: 14, stiffness: 150, mass: 0.9 },
  });
  const rotateY = interpolate(flip, [0, 1], [85, 0]);
  const cardScale = interpolate(flip, [0, 1], [0.76, 1.0]);

  const pricePop = spring({
    frame: Math.max(0, frame - Math.round(fps * 0.45)),
    fps,
    config: { damping: 11, stiffness: 260 },
  });

  // Holographic rainbow sheen sweeping diagonally across rare/chase cards
  const sheenPos = interpolate(frame, [0, fps * 2.4], [-140, 220], { extrapolateRight: "clamp" });
  const shownPrice = card.priceBrl ?? card.priceUsd;
  const isHit = Boolean(card.isChase || card.priceUsd >= 15);
  const badgeBg = isHit ? "#FACC15" : "#22C55E";
  const badgeText = isHit ? "#090D18" : "#052E16";

  return (
    <AbsoluteFill
      style={{
        alignItems: "center",
        justifyContent: "center",
        paddingTop: 150,
        paddingBottom: 140,
      }}
    >
      {/* Golden radiant burst behind chase hits */}
      {isHit && (
        <div
          style={{
            position: "absolute",
            width: 860,
            height: 860,
            borderRadius: "50%",
            background: "radial-gradient(circle, rgba(250,204,21,0.55) 0%, rgba(250,204,21,0.0) 70%)",
            transform: `scale(${0.8 + 0.35 * pricePop})`,
            opacity: 0.9,
          }}
        />
      )}

      {/* 3D Card Container */}
      <div
        style={{
          position: "relative",
          width: 650,
          height: 910,
          borderRadius: 34,
          overflow: "hidden",
          transform: `perspective(1200px) rotateY(${rotateY}deg) scale(${cardScale})`,
          boxShadow: isHit
            ? "0 30px 90px rgba(250,204,21,0.55), 0 0 0 6px #FACC15"
            : `0 30px 70px rgba(0,0,0,0.75), 0 0 0 4px ${accentColor}88`,
          backgroundColor: "#111827",
        }}
      >
        <Img
          src={resolveSrc(card.imageSrc)}
          style={{ width: "100%", height: "100%", objectFit: "cover" }}
        />

        {/* Holographic shimmer sweep */}
        <div
          style={{
            position: "absolute",
            inset: 0,
            background:
              "linear-gradient(115deg, transparent 25%, rgba(255,255,255,0.45) 45%, rgba(255,46,209,0.28) 52%, rgba(34,211,238,0.28) 58%, transparent 75%)",
            transform: `translateX(${sheenPos}%)`,
            mixBlendMode: "screen",
            pointerEvents: "none",
          }}
        />
      </div>

      {/* Card Name + Rarity */}
      <div
        style={{
          marginTop: 28,
          textAlign: "center",
          padding: "0 44px",
        }}
      >
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 48,
            color: "#FFFFFF",
            textTransform: "uppercase",
            letterSpacing: 1,
            textShadow: "0 4px 16px rgba(0,0,0,0.9)",
          }}
        >
          {card.name}
        </div>
        <div
          style={{
            fontFamily: "'Segoe UI', Arial, sans-serif",
            fontSize: 26,
            fontWeight: 700,
            color: isHit ? "#FACC15" : "#94A3B8",
            marginTop: 4,
          }}
        >
          {card.setName} • {card.rarity}
        </div>
      </div>

      {/* Slamming Price Tag Stamp */}
      <div
        style={{
          position: "absolute",
          bottom: 220,
          right: 72,
          padding: "16px 34px",
          borderRadius: 24,
          background: badgeBg,
          color: badgeText,
          border: "4px solid #FFFFFF",
          boxShadow: "0 16px 40px rgba(0,0,0,0.7)",
          transform: `scale(${pricePop}) rotate(${isHit ? -6 : -3}deg)`,
          opacity: pricePop,
        }}
      >
        <span
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 64,
            fontWeight: 900,
          }}
        >
          +{currency} {shownPrice.toFixed(2)}
        </span>
      </div>

      {/* SFX */}
      {isHit && sfxJackpotSrc ? (
        <Sequence from={Math.round(fps * 0.42)}>
          <Audio src={resolveSrc(sfxJackpotSrc)} volume={0.75} />
        </Sequence>
      ) : sfxDingSrc ? (
        <Sequence from={Math.round(fps * 0.42)}>
          <Audio src={resolveSrc(sfxDingSrc)} volume={0.55} />
        </Sequence>
      ) : null}
    </AbsoluteFill>
  );
};

export const TcgPackOpening: React.FC<TcgPackOpeningProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const secPerCard = props.secondsPerCard ?? 3.4;
  const talkingIntroSrc =
    props.avatarVideoSrc ||
    (props.avatarSrc && /\.(mp4|webm|mov)$/i.test(props.avatarSrc) ? props.avatarSrc : "");
  const isVideoAvatar = Boolean(talkingIntroSrc);
  const introSec = props.introDurationSec ?? (isVideoAvatar ? 3.8 : 2.4);
  const introFrames = Math.round(introSec * fps);
  const defaultCardFrames = Math.round(secPerCard * fps);

  // Calcula tempos exatos por carta (sincronizado ao milissegundo com a narração!)
  const cards = props.cards || [];
  const cardSchedule = cards.map((c, idx) => {
    const startF = c.startSec !== undefined ? Math.round(c.startSec * fps) : introFrames + idx * defaultCardFrames;
    const durF = c.durationSec !== undefined ? Math.max(30, Math.round(c.durationSec * fps)) : defaultCardFrames;
    return { card: c, startF, durF };
  });

  // Calculate live running balance up to current frame!
  let runningTotal = -Math.abs(props.packCost);
  for (const item of cardSchedule) {
    const revealFrame = item.startF + Math.round(fps * 0.45);
    if (frame >= revealFrame) {
      runningTotal += item.card.priceBrl ?? item.card.priceUsd;
    }
  }
  const isProfit = runningTotal >= 0;

  return (
    <AbsoluteFill
      style={{
        background: "radial-gradient(circle at 50% 28%, #1E1B4B 0%, #090D18 72%)",
      }}
    >
      {/* Top Channel Pill (sem hookTitle aqui para nunca sobrepor o placar de saldo) */}
      <ChannelHeader
        channelName={props.channelName}
        channelHandle={props.channelHandle}
        logoSrc={props.logoSrc}
        accentColor={props.accentColor}
      />

      {/* Live Profit/Loss Scoreboard Bar (ShortPocketMonster style!) */}
      <div
        style={{
          position: "absolute",
          top: 215,
          left: 60,
          right: 60,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          padding: "16px 32px",
          borderRadius: 24,
          background: "rgba(15, 23, 42, 0.92)",
          border: `3px solid ${isProfit ? "#22C55E" : "#EF4444"}`,
          boxShadow: "0 14px 36px rgba(0,0,0,0.65)",
        }}
      >
        <div style={{ display: "flex", flexDirection: "column" }}>
          <span style={{ fontFamily: "'Segoe UI', sans-serif", fontSize: 22, fontWeight: 700, color: "#94A3B8" }}>
            CUSTO DO PACK
          </span>
          <span style={{ fontFamily: "Impact, sans-serif", fontSize: 40, color: "#FFFFFF" }}>
            {props.currencySymbol} {props.packCost.toFixed(2)}
          </span>
        </div>

        <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end" }}>
          <span style={{ fontFamily: "'Segoe UI', sans-serif", fontSize: 22, fontWeight: 700, color: "#94A3B8" }}>
            {isProfit ? "LUCRO TOTAL 🔥" : "SALDO ATUAL"}
          </span>
          <span
            style={{
              fontFamily: "Impact, sans-serif",
              fontSize: 54,
              color: isProfit ? "#4ADE80" : "#F87171",
              textShadow: isProfit ? "0 0 24px rgba(74,222,128,0.55)" : "none",
            }}
          >
            {runningTotal >= 0 ? "+" : "-"}
            {props.currencySymbol} {Math.abs(runningTotal).toFixed(2)}
          </span>
        </div>
      </div>

      {/* Intro: Full-screen talking avatar (se animado via Kling/OmniHuman/.mp4) ou cartela estilizada */}
      <Sequence from={0} durationInFrames={introFrames}>
        {isVideoAvatar ? (
          <AbsoluteFill>
            <OffthreadVideo
              src={resolveSrc(talkingIntroSrc)}
              muted
              style={{ width: "100%", height: "100%", objectFit: "cover" }}
            />
            <AbsoluteFill
              style={{
                background: "linear-gradient(180deg, rgba(0,0,0,0.28) 0%, rgba(0,0,0,0.0) 45%, rgba(0,0,0,0.82) 100%)",
                justifyContent: "flex-end",
                alignItems: "center",
                padding: "0 48px 180px 48px",
                gap: 18,
              }}
            >
              <div
                style={{
                  padding: "10px 24px",
                  borderRadius: 16,
                  background: "rgba(9, 13, 24, 0.85)",
                  border: `3px solid ${props.accentColor}`,
                  fontFamily: "Impact, sans-serif",
                  fontSize: 34,
                  color: "#FFFFFF",
                  textTransform: "uppercase",
                  letterSpacing: 1.1,
                }}
              >
                {props.packTitle}
              </div>
              <div
                style={{
                  fontFamily: "Impact, sans-serif",
                  fontSize: 66,
                  color: "#FFFFFF",
                  textAlign: "center",
                  textTransform: "uppercase",
                  lineHeight: 1.12,
                  WebkitTextStroke: "3px #000000",
                  paintOrder: "stroke fill",
                  textShadow: `0 10px 30px ${props.accentColor}88`,
                }}
              >
                VALE A PENA ABRIR
                <br />
                <span style={{ color: "#FACC15" }}>OU DEIXAR LACRADO?</span>
              </div>
            </AbsoluteFill>
          </AbsoluteFill>
        ) : (
          <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", padding: 60, gap: 28 }}>
            <div
              style={{
                padding: "12px 28px",
                borderRadius: 18,
                background: `${props.accentColor}26`,
                border: `3px solid ${props.accentColor}`,
                fontFamily: "Impact, sans-serif",
                fontSize: 40,
                color: "#FFFFFF",
                textTransform: "uppercase",
                letterSpacing: 1.2,
              }}
            >
              {props.packTitle}
            </div>
            <div
              style={{
                fontFamily: "Impact, sans-serif",
                fontSize: 78,
                color: "#FFFFFF",
                textAlign: "center",
                textTransform: "uppercase",
                lineHeight: 1.15,
                WebkitTextStroke: "3px #000000",
                paintOrder: "stroke fill",
                textShadow: `0 10px 34px ${props.accentColor}88`,
              }}
            >
              VALE A PENA ABRIR
              <br />
              <span style={{ color: "#FACC15" }}>OU DEIXAR LACRADO?</span>
            </div>
          </AbsoluteFill>
        )}
      </Sequence>

      {/* Card-by-card flip sequence (exatamente sincronizado no milissegundo com a narração!) */}
      {cardSchedule.map(({ card, startF, durF }, idx) => (
        <Sequence
          key={`${card.name}-${idx}`}
          from={startF}
          durationInFrames={durF}
        >
          <CardRevealScene
            card={card}
            currency={props.currencySymbol}
            accentColor={props.accentColor}
            sfxDingSrc={props.sfxDingSrc}
            sfxJackpotSrc={props.sfxJackpotSrc}
          />
        </Sequence>
      ))}

      {/* Corner Nerd Girl Virtual Presenter Avatar (não duplica durante a intro em tela cheia!) */}
      {props.avatarSrc && (!isVideoAvatar || frame >= introFrames) && (
        <div
          style={{
            position: "absolute",
            left: 52,
            bottom: 175,
            width: 245,
            height: 245,
            borderRadius: "50%",
            overflow: "hidden",
            border: `6px solid ${isProfit ? "#FACC15" : props.accentColor}`,
            boxShadow: isProfit
              ? "0 14px 44px rgba(250,204,21,0.65)"
              : `0 14px 36px rgba(0,0,0,0.75), 0 0 22px ${props.accentColor}55`,
            transform: `scale(${isProfit ? 1.06 : 1.0})`,
          }}
        >
          {/\.(mp4|webm|mov)$/i.test(props.avatarSrc) ? (
            <OffthreadVideo
              src={resolveSrc(props.avatarSrc)}
              muted
              style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 20%" }}
            />
          ) : (
            <Img
              src={resolveSrc(props.avatarSrc)}
              style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 20%" }}
            />
          )}
        </div>
      )}

      {/* Bottom CTA */}
      <div
        style={{
          position: "absolute",
          bottom: 70,
          left: 48,
          right: 48,
          textAlign: "center",
          fontFamily: "'Segoe UI', Arial, sans-serif",
          fontSize: 30,
          fontWeight: 800,
          color: "#E2E8F0",
          textShadow: "0 4px 12px rgba(0,0,0,0.9)",
        }}
      >
        {props.ctaText || "COMENTA: VOCÊ ABRIRIA ESSE PACK? 👇"}
      </div>

      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && <Audio src={resolveSrc(props.musicAudioSrc)} volume={0.18} loop />}
    </AbsoluteFill>
  );
};
