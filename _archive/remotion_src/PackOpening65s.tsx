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
import { KineticCaptions } from "../components/KineticCaptions";
import { PackCardItem, PackHostAsset, PackOpening65sProps, PackSegment } from "../types";

const GOLD = "#F5C451";
const EMERALD = "#22C55E";
const NEON_GREEN = "#4ADE80";
const CRIMSON = "#EF4444";
const CYAN = "#38BDF8";

const resolveSrc = (src?: string): string => {
  if (!src) return "";
  if (src.startsWith("http://") || src.startsWith("https://") || src.startsWith("data:")) return src;
  return staticFile(src.replace(/^\/+/, ""));
};

const fmtSignedUsd = (val: number): string => {
  const sign = val >= 0 ? "+" : "-";
  return `${sign}$${Math.abs(val).toFixed(2)}`;
};

/** Renders either a Google Flow MP4 video clip or a smooth Ken-Burns animated portrait fallback */
const HostMediaView: React.FC<{
  asset?: PackHostAsset;
  durationFrames: number;
  style?: React.CSSProperties;
}> = ({ asset, durationFrames, style }) => {
  const frame = useCurrentFrame();
  if (!asset || !asset.src) {
    return (
      <div
        style={{
          width: "100%",
          height: "100%",
          background: "radial-gradient(circle at 50% 35%, #1E293B 0%, #090D18 100%)",
          ...style,
        }}
      />
    );
  }
  const src = resolveSrc(asset.src);
  if (asset.isVideo) {
    return (
      <OffthreadVideo
        src={src}
        muted
        style={{ width: "100%", height: "100%", objectFit: "cover", ...style }}
      />
    );
  }
  // Smooth organic breathing + subtle pan when using photorealistic portrait fallback
  const zoom = interpolate(frame, [0, Math.max(1, durationFrames)], [1.02, 1.11], { extrapolateRight: "clamp" });
  const swayX = Math.sin(frame / 28) * 6;
  const swayY = Math.cos(frame / 22) * 4;
  return (
    <Img
      src={src}
      style={{
        width: "100%",
        height: "100%",
        objectFit: "cover",
        objectPosition: "50% 22%",
        transform: `scale(${zoom}) translate(${swayX}px, ${swayY}px)`,
        ...style,
      }}
    />
  );
};

/** Fixed Top LIVE P&L Scoreboard updating live as each card is revealed */
const LivePnlHeader: React.FC<{
  setName: string;
  packCostUsd: number;
  revealedCount: number;
  livePnlUsd: number;
}> = ({ setName, packCostUsd, revealedCount, livePnlUsd }) => {
  const isProfit = livePnlUsd >= 0;
  const pnlColor = isProfit ? NEON_GREEN : CRIMSON;

  return (
    <div
      style={{
        position: "absolute",
        top: 56,
        left: 36,
        right: 36,
        zIndex: 40,
        display: "flex",
        flexDirection: "column",
        gap: 12,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "14px 22px",
          borderRadius: 20,
          background: "rgba(8, 12, 22, 0.88)",
          border: `2px solid ${isProfit ? EMERALD : "rgba(148,163,184,0.32)"}`,
          boxShadow: isProfit
            ? "0 14px 40px rgba(0,0,0,0.75), 0 0 28px rgba(34,197,94,0.35)"
            : "0 14px 40px rgba(0,0,0,0.75)",
        }}
      >
        {/* Left: Pack Cost */}
        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          <span
            style={{
              fontFamily: "'Consolas', monospace",
              fontSize: 16,
              fontWeight: 700,
              color: "#94A3B8",
              letterSpacing: 1.4,
            }}
          >
            PACK COST
          </span>
          <span
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 34,
              color: "#F8FAFC",
              letterSpacing: 0.6,
            }}
          >
            -${packCostUsd.toFixed(2)}
          </span>
        </div>

        {/* Center: Set label + 5 Card Progress Pips */}
        <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 8 }}>
          <div
            style={{
              fontFamily: "'Consolas', monospace",
              fontSize: 16,
              fontWeight: 800,
              color: GOLD,
              letterSpacing: 1.5,
              textTransform: "uppercase",
              maxWidth: 340,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {setName}
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            {[0, 1, 2, 3, 4].map((i) => {
              const done = i < revealedCount;
              const isChasePip = i === 4;
              return (
                <div
                  key={i}
                  style={{
                    width: isChasePip ? 34 : 24,
                    height: 10,
                    borderRadius: 99,
                    background: done
                      ? isChasePip
                        ? GOLD
                        : EMERALD
                      : "rgba(148,163,184,0.24)",
                    border: isChasePip ? `1.5px solid ${GOLD}` : "none",
                  }}
                />
              );
            })}
          </div>
        </div>

        {/* Right: LIVE P&L */}
        <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 2 }}>
          <span
            style={{
              fontFamily: "'Consolas', monospace",
              fontSize: 16,
              fontWeight: 700,
              color: isProfit ? "#86EFAC" : "#FCA5A5",
              letterSpacing: 1.4,
            }}
          >
            LIVE P&amp;L
          </span>
          <span
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 40,
              color: pnlColor,
              letterSpacing: 0.6,
              textShadow: `0 0 18px ${pnlColor}66`,
            }}
          >
            {fmtSignedUsd(livePnlUsd)}
          </span>
        </div>
      </div>
    </div>
  );
};

/** 1. INTRO SCENE: Full-bleed host holding pack + animated PACK COST stamp */
const IntroScene: React.FC<{
  asset?: PackHostAsset;
  hookTitle: string;
  packCostUsd: number;
  setName: string;
  durationFrames: number;
}> = ({ asset, hookTitle, packCostUsd, setName, durationFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const badgePop = spring({ frame: Math.max(0, frame - 4), fps, config: { damping: 12, stiffness: 160 } });

  return (
    <AbsoluteFill>
      <HostMediaView asset={asset} durationFrames={durationFrames} />
      <AbsoluteFill
        style={{
          background:
            "linear-gradient(180deg, rgba(6,9,16,0.72) 0%, rgba(6,9,16,0.08) 38%, rgba(6,9,16,0.18) 62%, rgba(6,9,16,0.88) 100%)",
        }}
      />
      <div
        style={{
          position: "absolute",
          top: 215,
          left: 48,
          right: 48,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 14,
          transform: `scale(${0.86 + 0.14 * badgePop})`,
          opacity: badgePop,
        }}
      >
        <div
          style={{
            padding: "8px 22px",
            borderRadius: 999,
            background: "rgba(9,13,22,0.86)",
            border: `2px solid ${GOLD}`,
            fontFamily: "'Consolas', monospace",
            fontSize: 22,
            fontWeight: 800,
            color: GOLD,
            letterSpacing: 1.8,
            textTransform: "uppercase",
          }}
        >
          {setName} • LIVE PACK BATTLE
        </div>
        <div
          style={{
            padding: "12px 28px",
            borderRadius: 16,
            background: "rgba(239, 68, 68, 0.90)",
            border: "2.5px solid #FCA5A5",
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 50,
            color: "#FFFFFF",
            letterSpacing: 1.2,
            boxShadow: "0 14px 36px rgba(239,68,68,0.45)",
          }}
        >
          PACK COST: -${packCostUsd.toFixed(2)}
        </div>
        {hookTitle && (
          <div
            style={{
              padding: "8px 20px",
              borderRadius: 12,
              background: "rgba(7,10,18,0.78)",
              fontFamily: "'Segoe UI', Arial, sans-serif",
              fontSize: 26,
              fontWeight: 800,
              color: "#E2E8F0",
              textTransform: "uppercase",
              letterSpacing: 1,
            }}
          >
            {hookTitle}
          </div>
        )}
      </div>
    </AbsoluteFill>
  );
};

/** 2. OPENING CUT (~2s): Host tearing open the booster pack */
const OpeningCutScene: React.FC<{ asset?: PackHostAsset; durationFrames: number }> = ({
  asset,
  durationFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const pop = spring({ frame, fps, config: { damping: 12, stiffness: 190 } });
  const shakeX = Math.sin(frame * 1.9) * (frame < 16 ? 7 : 0);

  return (
    <AbsoluteFill style={{ transform: `translateX(${shakeX}px)` }}>
      <HostMediaView asset={asset} durationFrames={durationFrames} />
      <AbsoluteFill
        style={{
          background: "linear-gradient(180deg, rgba(6,9,16,0.65) 0%, rgba(6,9,16,0.12) 45%, rgba(6,9,16,0.82) 100%)",
        }}
      />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <div
          style={{
            padding: "16px 38px",
            borderRadius: 18,
            background: "rgba(7, 10, 18, 0.86)",
            border: `3px solid ${GOLD}`,
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 64,
            color: GOLD,
            letterSpacing: 2,
            transform: `scale(${0.8 + 0.2 * pop}) rotate(-2deg)`,
            boxShadow: "0 20px 50px rgba(0,0,0,0.85)",
          }}
        >
          RIPPING PACK...
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 3. CARD REVEAL SCENE (Cards 1–4): 3D Holographic Card Flip + Host Reaction PiP + Price Badge */
const CardRevealScene: React.FC<{
  card: PackCardItem;
  cardNumber: number;
  hostMedia: Record<string, PackHostAsset>;
  durationFrames: number;
}> = ({ card, cardNumber, hostMedia, durationFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const flipSpring = spring({ frame, fps, config: { damping: 14, stiffness: 120 } });
  const flipRotY = interpolate(flipSpring, [0, 1], [96, 0]);
  const idleRotY = Math.sin(frame / 24) * 9;
  const floatY = Math.sin(frame / 18) * 8;
  const sheenX = interpolate((frame * 2.1) % 150, [0, 150], [-140, 260]);
  const pricePop = spring({ frame: Math.max(0, frame - 10), fps, config: { damping: 11, stiffness: 175 } });

  const isHit = card.priceUsd >= 10.0;
  const isBust = card.priceUsd < 2.0;
  const accent = isHit ? EMERALD : isBust ? "#94A3B8" : CYAN;
  const reactionAsset = isHit
    ? hostMedia.host_hit
    : isBust
      ? hostMedia.host_bust
      : hostMedia.host_intro;

  return (
    <AbsoluteFill
      style={{
        background: `radial-gradient(circle at 50% 44%, ${isHit ? "rgba(34,197,94,0.20)" : "rgba(56,189,248,0.14)"} 0%, #0B1120 56%, #05070D 100%)`,
      }}
    >
      {/* Subtle studio grid */}
      <AbsoluteFill
        style={{
          backgroundImage:
            "linear-gradient(rgba(148,163,184,0.05) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,0.05) 1px, transparent 1px)",
          backgroundSize: "64px 64px",
        }}
      />

      {/* Top-Left Card Slot Label */}
      <div
        style={{
          position: "absolute",
          top: 214,
          left: 44,
          display: "flex",
          flexDirection: "column",
          gap: 8,
          maxWidth: 680,
        }}
      >
        <div
          style={{
            alignSelf: "flex-start",
            padding: "6px 16px",
            borderRadius: 999,
            background: "rgba(245,196,81,0.16)",
            border: `1.5px solid ${GOLD}`,
            fontFamily: "'Consolas', monospace",
            fontSize: 20,
            fontWeight: 800,
            color: GOLD,
            letterSpacing: 1.6,
          }}
        >
          CARD {cardNumber} OF 5 • {card.rarity}
        </div>
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 52,
            color: "#FFFFFF",
            lineHeight: 1.05,
            textTransform: "uppercase",
            textShadow: "0 6px 22px rgba(0,0,0,0.85)",
          }}
        >
          {card.name}
        </div>
      </div>

      {/* Top-Right Rounded Host Reaction PiP */}
      <div
        style={{
          position: "absolute",
          top: 206,
          right: 40,
          width: 224,
          height: 300,
          borderRadius: 26,
          overflow: "hidden",
          border: `3px solid ${isHit ? EMERALD : GOLD}`,
          boxShadow: `0 20px 48px rgba(0,0,0,0.85), 0 0 28px ${isHit ? EMERALD : GOLD}44`,
          zIndex: 20,
        }}
      >
        <HostMediaView asset={reactionAsset} durationFrames={durationFrames} />
        <div
          style={{
            position: "absolute",
            bottom: 10,
            left: 10,
            right: 10,
            padding: "4px 10px",
            borderRadius: 999,
            background: "rgba(6,9,16,0.82)",
            textAlign: "center",
            fontFamily: "'Consolas', monospace",
            fontSize: 14,
            fontWeight: 800,
            color: isHit ? NEON_GREEN : isBust ? "#FCA5A5" : GOLD,
            letterSpacing: 1.2,
          }}
        >
          {isHit ? "BIG PULL!" : isBust ? "BULK HIT" : "NICE PULL"}
        </div>
      </div>

      {/* Center Official HD Card with 3D Flip + Holo Sweep */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          paddingTop: 150,
          paddingBottom: 290,
          gap: 28,
        }}
      >
        <div style={{ perspective: 1200 }}>
          <div
            style={{
              position: "relative",
              width: 495,
              borderRadius: 26,
              overflow: "hidden",
              transform: `translateY(${floatY}px) rotateY(${flipRotY + idleRotY}deg) scale(${0.88 + 0.12 * flipSpring})`,
              boxShadow: `0 32px 84px rgba(0,0,0,0.9), 0 0 54px ${accent}38`,
              border: `3px solid ${accent}88`,
            }}
          >
            <Img src={resolveSrc(card.imageSrc)} style={{ width: "100%", display: "block" }} />
            <div
              style={{
                position: "absolute",
                inset: 0,
                background: `linear-gradient(115deg, transparent ${sheenX - 35}%, rgba(255,255,255,0.28) ${sheenX}%, rgba(245,196,81,0.18) ${sheenX + 18}%, transparent ${sheenX + 42}%)`,
                mixBlendMode: "screen",
                pointerEvents: "none",
              }}
            />
          </div>
        </div>

        {/* Animated USD Market Price Badge */}
        <div
          style={{
            padding: "14px 40px",
            borderRadius: 16,
            background: isHit ? "rgba(34,197,94,0.24)" : "rgba(15,23,42,0.92)",
            border: `3px solid ${isHit ? EMERALD : accent}`,
            boxShadow: `0 16px 40px rgba(0,0,0,0.75), 0 0 26px ${accent}33`,
            transform: `scale(${0.75 + 0.25 * pricePop})`,
            opacity: pricePop,
            display: "flex",
            alignItems: "center",
            gap: 14,
          }}
        >
          <span
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 64,
              color: isHit ? NEON_GREEN : "#FFFFFF",
              letterSpacing: 1,
            }}
          >
            +${card.priceUsd.toFixed(2)}
          </span>
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 4. CHASE SUSPENSE SCREEN (Before Card 5): High tension drumroll/riser */
const ChaseSuspenseScene: React.FC<{ setName: string; durationFrames: number }> = ({
  setName,
  durationFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 13, stiffness: 150 } });
  const pulse = 1.0 + 0.06 * Math.sin(frame * 0.45);
  const shake = Math.sin(frame * 1.4) * interpolate(frame, [0, durationFrames], [1, 8]);

  return (
    <AbsoluteFill
      style={{
        background: "radial-gradient(circle at 50% 46%, rgba(245,196,81,0.24) 0%, #090C16 58%, #04060B 100%)",
        alignItems: "center",
        justifyContent: "center",
        padding: "0 64px",
        gap: 28,
      }}
    >
      <div
        style={{
          padding: "10px 26px",
          borderRadius: 999,
          background: "rgba(245,196,81,0.18)",
          border: `2px solid ${GOLD}`,
          fontFamily: "'Consolas', monospace",
          fontSize: 26,
          fontWeight: 800,
          color: GOLD,
          letterSpacing: 2.5,
          opacity: enter,
        }}
      >
        CARD 5 OF 5 • {setName.toUpperCase()}
      </div>

      {/* Glowing mystery card silhouette shaking with tension */}
      <div
        style={{
          width: 340,
          height: 475,
          borderRadius: 26,
          background: "linear-gradient(145deg, #1E293B 0%, #0F172A 60%, #1E1B4B 100%)",
          border: `4px solid ${GOLD}`,
          boxShadow: `0 0 ${45 * pulse}px rgba(245,196,81,0.52), 0 30px 80px rgba(0,0,0,0.9)`,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          gap: 16,
          transform: `scale(${pulse}) translateX(${shake}px)`,
        }}
      >
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 130,
            color: GOLD,
            textShadow: "0 0 32px rgba(245,196,81,0.65)",
          }}
        >
          ?
        </div>
        <div
          style={{
            fontFamily: "'Consolas', monospace",
            fontSize: 22,
            fontWeight: 800,
            color: "#FEF08A",
            letterSpacing: 3,
          }}
        >
          CHASE SLOT
        </div>
      </div>

      <div
        style={{
          fontFamily: "Impact, 'Arial Black', sans-serif",
          fontSize: 78,
          color: "#FFFFFF",
          textAlign: "center",
          letterSpacing: 1.5,
          textShadow: "0 10px 30px rgba(0,0,0,0.9)",
          transform: `scale(${0.9 + 0.1 * enter})`,
        }}
      >
        LAST CARD • CHASE SLOT
      </div>
    </AbsoluteFill>
  );
};

/** 5. CARD 5 CLIMAX REVEAL: Dramatic 3D Flip + Split Host Hit/Bust Reaction + Sparkles/Stamp */
const CardChaseClimaxScene: React.FC<{
  card: PackCardItem;
  isProfit: boolean;
  hostMedia: Record<string, PackHostAsset>;
  durationFrames: number;
}> = ({ card, isProfit, hostMedia, durationFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const isWin = isProfit || card.priceUsd >= 15.0;
  const accent = isWin ? GOLD : CRIMSON;
  const reactionAsset = isWin ? hostMedia.host_hit : hostMedia.host_bust;

  const flipSpring = spring({ frame, fps, config: { damping: 13, stiffness: 105 } });
  const flipRotY = interpolate(flipSpring, [0, 1], [115, 0]);
  const idleRotY = Math.sin(frame / 22) * 10;
  const sheenX = interpolate((frame * 2.5) % 140, [0, 140], [-140, 260]);
  const stampPop = spring({ frame: Math.max(0, frame - 12), fps, config: { damping: 10, stiffness: 185 } });

  return (
    <AbsoluteFill
      style={{
        background: isWin
          ? "radial-gradient(circle at 50% 42%, rgba(245,196,81,0.28) 0%, rgba(16,185,129,0.14) 36%, #070B14 78%)"
          : "radial-gradient(circle at 50% 42%, rgba(239,68,68,0.26) 0%, #10080C 52%, #05070C 100%)",
      }}
    >
      {/* Subtle golden confetti sparkles on BIG HIT */}
      {isWin &&
        Array.from({ length: 18 }).map((_, idx) => {
          const xPct = (idx * 37 + 9) % 94;
          const speed = 1.6 + (idx % 4) * 0.55;
          const yPos = ((frame * speed * 6 + idx * 110) % 1700) - 100;
          const size = 10 + (idx % 3) * 6;
          return (
            <div
              key={idx}
              style={{
                position: "absolute",
                left: `${xPct}%`,
                top: yPos,
                width: size,
                height: size,
                borderRadius: idx % 2 === 0 ? 99 : 3,
                background: idx % 3 === 0 ? EMERALD : GOLD,
                opacity: 0.72,
                transform: `rotate(${frame * 4 + idx * 30}deg)`,
                pointerEvents: "none",
              }}
            />
          );
        })}

      {/* Split Layout: Host Reaction Frame (Top) + Chase Card Showcase (Center) */}
      <div
        style={{
          position: "absolute",
          top: 204,
          left: 44,
          right: 44,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 24,
        }}
      >
        {/* Left: Chase Card 3D Flip */}
        <div style={{ perspective: 1300, flex: 1, display: "flex", justifyContent: "center" }}>
          <div
            style={{
              position: "relative",
              width: 470,
              borderRadius: 26,
              overflow: "hidden",
              transform: `rotateY(${flipRotY + idleRotY}deg) scale(${0.88 + 0.12 * flipSpring})`,
              boxShadow: `0 34px 90px rgba(0,0,0,0.92), 0 0 65px ${accent}55`,
              border: `4px solid ${accent}`,
            }}
          >
            <Img src={resolveSrc(card.imageSrc)} style={{ width: "100%", display: "block" }} />
            <div
              style={{
                position: "absolute",
                inset: 0,
                background: `linear-gradient(115deg, transparent ${sheenX - 35}%, rgba(255,255,255,0.34) ${sheenX}%, rgba(245,196,81,0.28) ${sheenX + 18}%, transparent ${sheenX + 42}%)`,
                mixBlendMode: "screen",
                pointerEvents: "none",
              }}
            />
          </div>
        </div>

        {/* Right: Host Reaction Split Card + Verdict Stamp */}
        <div
          style={{
            width: 390,
            display: "flex",
            flexDirection: "column",
            gap: 18,
            alignItems: "center",
          }}
        >
          <div
            style={{
              width: 375,
              height: 490,
              borderRadius: 28,
              overflow: "hidden",
              border: `4px solid ${accent}`,
              boxShadow: `0 24px 60px rgba(0,0,0,0.88), 0 0 38px ${accent}44`,
            }}
          >
            <HostMediaView asset={reactionAsset} durationFrames={durationFrames} />
          </div>

          <div
            style={{
              padding: "10px 28px",
              borderRadius: 14,
              background: isWin ? EMERALD : CRIMSON,
              color: isWin ? "#052E16" : "#FFFFFF",
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 44,
              letterSpacing: 1.5,
              transform: `scale(${0.7 + 0.3 * stampPop}) rotate(${isWin ? -2 : 2}deg)`,
              boxShadow: `0 14px 36px ${accent}55`,
            }}
          >
            {isWin ? "MASSIVE HIT!" : "BRUTAL BUST!"}
          </div>
        </div>
      </div>

      {/* Bottom Chase Card Name + Giant USD Price Bar (above captions) */}
      <div
        style={{
          position: "absolute",
          top: 905,
          left: 48,
          right: 48,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 14,
          transform: `scale(${0.86 + 0.14 * stampPop})`,
          opacity: stampPop,
        }}
      >
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 54,
            color: "#FFFFFF",
            textAlign: "center",
            textTransform: "uppercase",
            textShadow: "0 8px 24px rgba(0,0,0,0.9)",
          }}
        >
          {card.name}
        </div>
        <div
          style={{
            padding: "14px 44px",
            borderRadius: 18,
            background: isWin ? "rgba(34,197,94,0.24)" : "rgba(239,68,68,0.22)",
            border: `3.5px solid ${isWin ? NEON_GREEN : CRIMSON}`,
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 72,
            color: isWin ? NEON_GREEN : "#FCA5A5",
            letterSpacing: 1,
            boxShadow: "0 16px 40px rgba(0,0,0,0.8)",
          }}
        >
          +${card.priceUsd.toFixed(2)}
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 6. OUTRO SCENE: Host Outro + 5-Card Recap Strip + Final NET P&L Verdict */
const OutroSummaryScene: React.FC<{
  asset?: PackHostAsset;
  cards: PackCardItem[];
  packCostUsd: number;
  totalPulledUsd: number;
  netPnlUsd: number;
  durationFrames: number;
}> = ({ asset, cards, packCostUsd, totalPulledUsd, netPnlUsd, durationFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 130 } });
  const isProfit = netPnlUsd >= 0;
  const verdictColor = isProfit ? NEON_GREEN : CRIMSON;

  return (
    <AbsoluteFill
      style={{
        background: isProfit
          ? "radial-gradient(circle at 50% 35%, rgba(34,197,94,0.20) 0%, #090E1A 60%, #05070C 100%)"
          : "radial-gradient(circle at 50% 35%, rgba(239,68,68,0.20) 0%, #0D0912 60%, #05070C 100%)",
      }}
    >
      <div
        style={{
          position: "absolute",
          top: 205,
          left: 44,
          right: 44,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 24,
          opacity: enter,
          transform: `translateY(${(1 - enter) * 28}px)`,
        }}
      >
        {/* Host Outro Rounded Window */}
        <div
          style={{
            width: 460,
            height: 460,
            borderRadius: 32,
            overflow: "hidden",
            border: `3.5px solid ${GOLD}`,
            boxShadow: "0 24px 60px rgba(0,0,0,0.85)",
          }}
        >
          <HostMediaView asset={asset} durationFrames={durationFrames} />
        </div>

        {/* 5-Card Recap Strip */}
        <div
          style={{
            width: "100%",
            display: "flex",
            justifyContent: "space-between",
            gap: 12,
            padding: "16px 18px",
            borderRadius: 22,
            background: "rgba(10, 15, 28, 0.90)",
            border: "1.5px solid rgba(148,163,184,0.26)",
          }}
        >
          {cards.slice(0, 5).map((c, idx) => (
            <div
              key={idx}
              style={{
                flex: 1,
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                gap: 8,
              }}
            >
              <div
                style={{
                  width: "100%",
                  borderRadius: 10,
                  overflow: "hidden",
                  border: idx === 4 ? `2.5px solid ${GOLD}` : "1.5px solid rgba(148,163,184,0.35)",
                }}
              >
                <Img src={resolveSrc(c.imageSrc)} style={{ width: "100%", display: "block" }} />
              </div>
              <div
                style={{
                  fontFamily: "'Consolas', monospace",
                  fontSize: 20,
                  fontWeight: 900,
                  color: c.priceUsd >= 10 ? NEON_GREEN : "#E2E8F0",
                }}
              >
                ${c.priceUsd.toFixed(2)}
              </div>
            </div>
          ))}
        </div>

        {/* Final Verdict Panel */}
        <div
          style={{
            width: "100%",
            padding: "20px 28px",
            borderRadius: 22,
            background: isProfit ? "rgba(34,197,94,0.18)" : "rgba(239,68,68,0.18)",
            border: `3px solid ${verdictColor}`,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            boxShadow: `0 18px 46px rgba(0,0,0,0.8), 0 0 32px ${verdictColor}33`,
          }}
        >
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span
              style={{
                fontFamily: "'Consolas', monospace",
                fontSize: 20,
                fontWeight: 700,
                color: "#CBD5E1",
              }}
            >
              COST ${packCostUsd.toFixed(2)} → PULLED ${totalPulledUsd.toFixed(2)}
            </span>
            <span
              style={{
                fontFamily: "Impact, 'Arial Black', sans-serif",
                fontSize: 36,
                color: "#FFFFFF",
                letterSpacing: 1,
              }}
            >
              {isProfit ? "PACK WINNER!" : "COOKED ON THIS ONE"}
            </span>
          </div>
          <div
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 64,
              color: verdictColor,
              letterSpacing: 1,
            }}
          >
            NET: {fmtSignedUsd(netPnlUsd)}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const PackOpening65s: React.FC<PackOpening65sProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const timeSec = frame / fps;
  const segments = props.segments || [];
  const cards = props.cards || [];
  const sfx = props.sfx || {};

  // Compute live revealed card count and LIVE P&L dynamically at current timestamp!
  let revealedCount = 0;
  let revealedValue = 0;
  for (const seg of segments) {
    if ((seg.kind === "card" || seg.kind === "card_chase") && seg.cardIndex >= 0 && seg.cardIndex < cards.length) {
      // Credit card value right after the flip completes (~0.35s into its scene)
      if (timeSec >= seg.startSec + 0.35) {
        revealedCount = Math.max(revealedCount, seg.cardIndex + 1);
        revealedValue += cards[seg.cardIndex].priceUsd;
      }
    }
  }
  const livePnlUsd = Number((revealedValue - props.packCostUsd).toFixed(2));

  // Hide captions during silent visual transitions (`opening_cut` and `chase_suspense`)
  let activeKind: PackSegment["kind"] = "intro";
  for (const seg of segments) {
    if (timeSec >= seg.startSec && timeSec < seg.endSec) {
      activeKind = seg.kind;
      break;
    }
  }
  const showCaptions = activeKind !== "opening_cut" && activeKind !== "chase_suspense";

  return (
    <AbsoluteFill style={{ backgroundColor: "#06080E" }}>
      {segments.map((seg, idx) => {
        const fromF = Math.round(seg.startSec * fps);
        const durF = Math.max(12, Math.round((seg.endSec - seg.startSec) * fps));
        const card = seg.cardIndex >= 0 && seg.cardIndex < cards.length ? cards[seg.cardIndex] : undefined;

        return (
          <Sequence key={`${seg.kind}_${idx}`} from={fromF} durationInFrames={durF}>
            {seg.kind === "intro" && (
              <IntroScene
                asset={props.hostMedia?.host_intro}
                hookTitle={props.hookTitle}
                packCostUsd={props.packCostUsd}
                setName={props.setName}
                durationFrames={durF}
              />
            )}

            {seg.kind === "opening_cut" && (
              <>
                <OpeningCutScene asset={props.hostMedia?.host_opening} durationFrames={durF} />
                {sfx.pack_rip && <Audio src={resolveSrc(sfx.pack_rip)} volume={0.48} />}
              </>
            )}

            {seg.kind === "card" && card && (
              <>
                <CardRevealScene
                  card={card}
                  cardNumber={seg.cardIndex + 1}
                  hostMedia={props.hostMedia || {}}
                  durationFrames={durF}
                />
                {sfx.card_flip && <Audio src={resolveSrc(sfx.card_flip)} volume={0.36} />}
                {card.priceUsd >= 8.0 && sfx.cash_chime && (
                  <Sequence from={11} durationInFrames={30}>
                    <Audio src={resolveSrc(sfx.cash_chime)} volume={0.42} />
                  </Sequence>
                )}
                {card.priceUsd < 2.0 && sfx.sad_thud && (
                  <Sequence from={11} durationInFrames={24}>
                    <Audio src={resolveSrc(sfx.sad_thud)} volume={0.36} />
                  </Sequence>
                )}
              </>
            )}

            {seg.kind === "chase_suspense" && (
              <>
                <ChaseSuspenseScene setName={props.setName} durationFrames={durF} />
                {sfx.riser && <Audio src={resolveSrc(sfx.riser)} volume={0.44} />}
              </>
            )}

            {seg.kind === "card_chase" && card && (
              <>
                <CardChaseClimaxScene
                  card={card}
                  isProfit={props.netPnlUsd >= 0}
                  hostMedia={props.hostMedia || {}}
                  durationFrames={durF}
                />
                {sfx.card_flip && <Audio src={resolveSrc(sfx.card_flip)} volume={0.40} />}
                {(props.netPnlUsd >= 0 || card.priceUsd >= 15.0) && sfx.cash_chime && (
                  <Sequence from={12} durationInFrames={36}>
                    <Audio src={resolveSrc(sfx.cash_chime)} volume={0.52} />
                  </Sequence>
                )}
                {props.netPnlUsd < 0 && card.priceUsd < 15.0 && sfx.sad_thud && (
                  <Sequence from={12} durationInFrames={28}>
                    <Audio src={resolveSrc(sfx.sad_thud)} volume={0.46} />
                  </Sequence>
                )}
              </>
            )}

            {seg.kind === "outro" && (
              <OutroSummaryScene
                asset={props.hostMedia?.host_outro}
                cards={cards}
                packCostUsd={props.packCostUsd}
                totalPulledUsd={props.totalPulledUsd}
                netPnlUsd={props.netPnlUsd}
                durationFrames={durF}
              />
            )}
          </Sequence>
        );
      })}

      {/* Fixed Top LIVE P&L Scoreboard */}
      <LivePnlHeader
        setName={props.setName}
        packCostUsd={props.packCostUsd}
        revealedCount={revealedCount}
        livePnlUsd={livePnlUsd}
      />

      {/* Crisp Spaced Kinetic Captions */}
      {showCaptions && <KineticCaptions words={props.words || []} accentColor={GOLD} yPercent={80} />}

      {/* Voiceover + Cozy Lo-Fi Bed */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.10} loop />
      )}
    </AbsoluteFill>
  );
};
