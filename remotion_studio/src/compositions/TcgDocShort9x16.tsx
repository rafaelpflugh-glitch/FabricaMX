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
import { ChartDataPoint, DocSceneItem, TcgDocProps } from "../types";

const GOLD = "#F5C451";
const EMERALD = "#22C55E";
const CRIMSON = "#EF4444";

const resolveSrc = (src?: string): string => {
  if (!src) return "";
  if (src.startsWith("http://") || src.startsWith("https://") || src.startsWith("data:")) return src;
  return staticFile(src.replace(/^\/+/, ""));
};

const formatUsd = (val: number): string => {
  if (Math.abs(val) >= 1_000_000) return `$${(val / 1_000_000).toFixed(2).replace(/\.00$/, "")}M`;
  if (Math.abs(val) >= 10_000) return `$${Math.round(val / 1_000)}K`;
  return `$${Math.round(val).toLocaleString("en-US")}`;
};

const renderMarkedText = (text: string, phrase?: string, highlightBg = "rgba(245, 196, 81, 0.28)") => {
  const cleanPhrase = (phrase || "").trim();
  if (!cleanPhrase) return <span>{text}</span>;
  const idx = text.toLowerCase().indexOf(cleanPhrase.toLowerCase());
  if (idx === -1) return <span>{text}</span>;
  const before = text.slice(0, idx);
  const match = text.slice(idx, idx + cleanPhrase.length);
  const after = text.slice(idx + cleanPhrase.length);
  return (
    <>
      <span>{before}</span>
      <span
        style={{
          background: highlightBg,
          color: "#FEF08A",
          padding: "2px 10px",
          borderRadius: 8,
          borderBottom: `3px solid ${GOLD}`,
        }}
      >
        {match}
      </span>
      <span>{after}</span>
    </>
  );
};

/** Mini vertical animated SVG financial chart tailored for 9:16 Shorts */
const ShortPriceChartCard: React.FC<{ scene: DocSceneItem; durationFrames: number }> = ({
  scene,
  durationFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 130 } });

  const pts: ChartDataPoint[] =
    scene.chartPoints && scene.chartPoints.length >= 2
      ? scene.chartPoints
      : [
          { label: "2018", value: 10000 },
          { label: "2019", value: 22000 },
          { label: "2020", value: 58000 },
          { label: "2021", value: 120000 },
          { label: "2022", value: 52000 },
        ];

  const firstVal = pts[0].value || 1;
  const lastVal = pts[pts.length - 1].value;
  const isUp = lastVal >= firstVal;
  const lineCol = isUp ? EMERALD : CRIMSON;
  const pctChange = ((lastVal - firstVal) / Math.max(1, Math.abs(firstVal))) * 100;
  const pctText = `${pctChange >= 0 ? "+" : ""}${Math.round(pctChange).toLocaleString("en-US")}%`;

  const values = pts.map((p) => p.value);
  const minV = Math.min(...values) * 0.82;
  const maxV = Math.max(...values) * 1.15 || 100;

  const svgW = 860;
  const svgH = 490;
  const padL = 104;
  const padR = 92;
  const padT = 62;
  const padB = 64;
  const plotW = svgW - padL - padR;
  const plotH = svgH - padT - padB;

  const coords = pts.map((p, i) => {
    const x = padL + (plotW * i) / Math.max(1, pts.length - 1);
    const norm = (p.value - minV) / Math.max(1, maxV - minV);
    const y = padT + plotH * (1 - norm);
    return { x, y, ...p };
  });

  const drawProg = interpolate(frame, [4, Math.max(20, Math.round(durationFrames * 0.62))], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const linePath = coords.map((c, i) => `${i === 0 ? "M" : "L"} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(" ");
  const areaPath =
    `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} ` +
    `L ${coords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;

  const clipId = `shortRevealClip_${scene.id}`;
  const gradId = `shortAreaGrad_${scene.id}`;

  return (
    <div
      style={{
        width: "100%",
        background: "rgba(10, 15, 28, 0.90)",
        border: `2px solid ${lineCol}66`,
        borderRadius: 26,
        padding: "30px 26px 24px 26px",
        boxShadow: `0 28px 70px rgba(0,0,0,0.82), 0 0 42px ${lineCol}22`,
        transform: `translateY(${(1 - enter) * 32}px) scale(${0.94 + 0.06 * enter})`,
        opacity: enter,
      }}
    >
      {/* Header inside panel */}
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 18,
          gap: 16,
        }}
      >
        <div style={{ flex: 1 }}>
          <div
            style={{
              fontFamily: "'Consolas', monospace",
              fontSize: 18,
              color: GOLD,
              letterSpacing: 2,
              marginBottom: 4,
            }}
          >
            MARKET INDEX • USD
          </div>
          <div
            style={{
              fontFamily: "'Segoe UI', Arial, sans-serif",
              fontSize: 32,
              fontWeight: 900,
              color: "#F8FAFC",
              lineHeight: 1.15,
            }}
          >
            {scene.chartTitle || scene.headline}
          </div>
        </div>

        <div
          style={{
            padding: "10px 20px",
            borderRadius: 14,
            background: `${lineCol}24`,
            border: `2px solid ${lineCol}`,
            textAlign: "right",
            flexShrink: 0,
          }}
        >
          <div style={{ fontFamily: "'Consolas', monospace", fontSize: 14, color: "#CBD5E1", letterSpacing: 1.2 }}>
            NET CHANGE
          </div>
          <div style={{ fontFamily: "Impact, 'Arial Black', sans-serif", fontSize: 38, color: lineCol, lineHeight: 1.05 }}>
            {pctText}
          </div>
        </div>
      </div>

      {/* SVG Line Chart */}
      <svg width={svgW} height={svgH} viewBox={`0 0 ${svgW} ${svgH}`} style={{ width: "100%", height: "auto" }}>
        <defs>
          <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={lineCol} stopOpacity="0.36" />
            <stop offset="100%" stopColor={lineCol} stopOpacity="0.0" />
          </linearGradient>
          <clipPath id={clipId}>
            <rect x={0} y={0} width={padL + plotW * drawProg + 4} height={svgH} />
          </clipPath>
        </defs>

        {[0, 0.33, 0.66, 1].map((g, gi) => {
          const gy = padT + plotH * (1 - g);
          const valAt = minV + (maxV - minV) * g;
          return (
            <g key={gi}>
              <line
                x1={padL}
                y1={gy}
                x2={padL + plotW}
                y2={gy}
                stroke="rgba(148,163,184,0.18)"
                strokeDasharray="6 6"
              />
              <text
                x={padL - 14}
                y={gy + 6}
                textAnchor="end"
                fill="#94A3B8"
                fontFamily="Consolas, monospace"
                fontSize="20"
                fontWeight="700"
              >
                {formatUsd(valAt)}
              </text>
            </g>
          );
        })}

        <g clipPath={`url(#${clipId})`}>
          <path d={areaPath} fill={`url(#${gradId})`} />
          <path
            d={linePath}
            fill="none"
            stroke={lineCol}
            strokeWidth="7"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </g>

        {/* Point Markers & USD Values OUTSIDE clipPath so nothing clips */}
        {coords.map((c, idx) => {
          const threshold = idx / Math.max(1, coords.length - 1);
          const startAt = Math.max(0, threshold - 0.06);
          const endAt = Math.min(1, Math.max(startAt + 0.04, threshold));
          const ptAlpha = interpolate(drawProg, [startAt, endAt], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
          });
          return (
            <g key={idx} opacity={ptAlpha}>
              <circle cx={c.x} cy={c.y} r="9" fill="#0B1120" stroke={lineCol} strokeWidth="5" />
              <text
                x={c.x}
                y={c.y - 20}
                textAnchor="middle"
                fill="#F8FAFC"
                fontFamily="Segoe UI, sans-serif"
                fontSize="23"
                fontWeight="800"
              >
                {formatUsd(c.value)}
              </text>
            </g>
          );
        })}

        {coords.map((c, idx) => (
          <text
            key={idx}
            x={c.x}
            y={svgH - 16}
            textAnchor="middle"
            fill="#CBD5E1"
            fontFamily="Consolas, monospace"
            fontSize="22"
            fontWeight="700"
          >
            {c.label}
          </text>
        ))}
      </svg>
    </div>
  );
};

/** Vertical 9:16 Timeline Event Editorial Card (Year + Highlighted Key Fact) */
const ShortTimelineEventCard: React.FC<{ scene: DocSceneItem }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 130 } });
  const highlightReveal = spring({ frame: Math.max(0, frame - 8), fps, config: { damping: 16, stiffness: 120 } });

  const bodyText = scene.subtext || scene.headline;

  return (
    <div
      style={{
        width: "100%",
        background: "linear-gradient(155deg, rgba(16, 23, 40, 0.94) 0%, rgba(9, 13, 24, 0.96) 100%)",
        border: `2px solid ${GOLD}66`,
        borderLeft: `8px solid ${GOLD}`,
        borderRadius: 24,
        padding: "44px 40px",
        boxShadow: "0 28px 75px rgba(0,0,0,0.85), 0 0 44px rgba(245,196,81,0.16)",
        display: "flex",
        flexDirection: "column",
        gap: 24,
        transform: `translateY(${(1 - enter) * 36}px) scale(${0.94 + 0.06 * enter})`,
        opacity: enter,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 16 }}>
        <div
          style={{
            padding: "8px 18px",
            borderRadius: 8,
            background: "rgba(245, 196, 81, 0.16)",
            border: `1.5px solid ${GOLD}88`,
            fontFamily: "'Consolas', monospace",
            fontSize: 20,
            fontWeight: 700,
            color: GOLD,
            letterSpacing: 2,
          }}
        >
          CASE TIMELINE
        </div>
        {scene.year && (
          <div
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 82,
              color: GOLD,
              lineHeight: 0.9,
              textShadow: "0 6px 26px rgba(245,196,81,0.35)",
            }}
          >
            {scene.year}
          </div>
        )}
      </div>

      {scene.highlightPhrase && (
        <div
          style={{
            padding: "18px 24px",
            borderRadius: 14,
            background: "rgba(245, 196, 81, 0.22)",
            border: `2px solid ${GOLD}`,
            fontFamily: "'Segoe UI', Arial, sans-serif",
            fontSize: 38,
            fontWeight: 900,
            color: "#FEF9C3",
            lineHeight: 1.22,
            transform: `scale(${0.95 + 0.05 * highlightReveal})`,
          }}
        >
          “{scene.highlightPhrase}”
        </div>
      )}

      {bodyText && (
        <div
          style={{
            fontFamily: "'Segoe UI', Arial, sans-serif",
            fontSize: 32,
            fontWeight: 600,
            color: "#E2E8F0",
            lineHeight: 1.4,
          }}
        >
          {renderMarkedText(bodyText, scene.highlightPhrase)}
        </div>
      )}

      <div
        style={{
          marginTop: 4,
          paddingTop: 18,
          borderTop: "1px solid rgba(148,163,184,0.22)",
          fontFamily: "'Consolas', monospace",
          fontSize: 20,
          color: "#94A3B8",
          letterSpacing: 1.8,
          textTransform: "uppercase",
        }}
      >
        {scene.quoteSource || `VAULT LEDGER • ${scene.year || "ARCHIVE"}`}
      </div>
    </div>
  );
};

/** Vertical 9:16 Editorial Quote Card (Pull-quote + Source, zero stray price badge) */
const ShortHeadlineQuoteCard: React.FC<{ scene: DocSceneItem }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 130 } });

  const mainQuote = scene.highlightPhrase || scene.subtext || scene.headline;
  const secondaryLine =
    scene.subtext && scene.subtext.toLowerCase() !== mainQuote.toLowerCase() ? scene.subtext : "";

  return (
    <div
      style={{
        width: "100%",
        background: "linear-gradient(155deg, rgba(14, 20, 34, 0.95) 0%, rgba(8, 12, 22, 0.96) 100%)",
        border: `2px solid ${GOLD}55`,
        borderRadius: 26,
        padding: "46px 42px",
        boxShadow: "0 30px 80px rgba(0,0,0,0.88), 0 0 46px rgba(245,196,81,0.14)",
        display: "flex",
        flexDirection: "column",
        gap: 24,
        transform: `translateY(${(1 - enter) * 34}px) scale(${0.94 + 0.06 * enter})`,
        opacity: enter,
      }}
    >
      <div
        style={{
          fontFamily: "Georgia, serif",
          fontSize: 112,
          fontWeight: 900,
          color: GOLD,
          lineHeight: 0.65,
          marginBottom: -12,
          opacity: 0.85,
        }}
      >
        “
      </div>

      <div
        style={{
          fontFamily: "'Segoe UI', Arial, sans-serif",
          fontSize: 44,
          fontWeight: 900,
          color: "#F8FAFC",
          lineHeight: 1.24,
          letterSpacing: -0.4,
        }}
      >
        <span
          style={{
            background: "rgba(245, 196, 81, 0.22)",
            padding: "4px 12px",
            borderRadius: 8,
            borderBottom: `3.5px solid ${GOLD}`,
            boxDecorationBreak: "clone",
          }}
        >
          {mainQuote}
        </span>
      </div>

      {secondaryLine && (
        <div
          style={{
            fontFamily: "'Segoe UI', Arial, sans-serif",
            fontSize: 30,
            color: "#CBD5E1",
            lineHeight: 1.38,
          }}
        >
          {secondaryLine}
        </div>
      )}

      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 14,
          marginTop: 8,
          paddingTop: 20,
          borderTop: "1px solid rgba(148,163,184,0.22)",
        }}
      >
        <div style={{ width: 32, height: 3, background: GOLD, borderRadius: 2 }} />
        <div
          style={{
            fontFamily: "'Consolas', monospace",
            fontSize: 21,
            fontWeight: 700,
            color: GOLD,
            letterSpacing: 1.8,
            textTransform: "uppercase",
          }}
        >
          {scene.quoteSource || "VAULT LEDGER • ANALYSIS"}
        </div>
      </div>
    </div>
  );
};

const ShortSceneBody: React.FC<{ scene: DocSceneItem; durationFrames: number }> = ({
  scene,
  durationFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 140 } });
  const rotY = Math.sin(frame / 26) * 10;
  const floatY = Math.sin(frame / 18) * 10;
  const sheenX = interpolate((frame * 1.6) % 140, [0, 140], [-140, 260]);
  const zoom = interpolate(frame, [0, Math.max(1, durationFrames)], [1.0, 1.07], { extrapolateRight: "clamp" });

  if (scene.visualType === "veo_clip" && scene.veoSrc) {
    return (
      <AbsoluteFill>
        <OffthreadVideo
          src={resolveSrc(scene.veoSrc)}
          muted
          style={{ width: "100%", height: "100%", objectFit: "cover", transform: `scale(${zoom})` }}
        />
        <AbsoluteFill
          style={{
            background: "linear-gradient(180deg, rgba(6,8,14,0.65) 0%, rgba(6,8,14,0.12) 45%, rgba(6,8,14,0.88) 100%)",
          }}
        />
      </AbsoluteFill>
    );
  }

  const bgAccent =
    scene.visualType === "price_chart"
      ? "rgba(34,197,94,0.14)"
      : "rgba(245,196,81,0.16)";

  return (
    <AbsoluteFill
      style={{
        background: `radial-gradient(circle at 50% 36%, ${bgAccent} 0%, #0B101D 54%, #06080E 100%)`,
      }}
    >
      {/* Subtle architectural ledger grid */}
      <AbsoluteFill
        style={{
          backgroundImage:
            "linear-gradient(rgba(148,163,184,0.05) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,0.05) 1px, transparent 1px)",
          backgroundSize: "68px 68px",
        }}
      />

      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          padding: "250px 58px 430px 58px",
          gap: 28,
        }}
      >
        {scene.visualType === "price_chart" ? (
          <ShortPriceChartCard scene={scene} durationFrames={durationFrames} />
        ) : scene.visualType === "timeline_event" ? (
          <ShortTimelineEventCard scene={scene} />
        ) : scene.visualType === "headline_quote" ? (
          <ShortHeadlineQuoteCard scene={scene} />
        ) : (
          /* card_showcase OR veo_clip fallback when no Flow video is provided */
          <>
            {scene.cardSrc && (
              <div style={{ perspective: 1000, opacity: enter }}>
                <div
                  style={{
                    position: "relative",
                    width: 470,
                    borderRadius: 24,
                    overflow: "hidden",
                    transform: `translateY(${floatY}px) rotateY(${rotY}deg) scale(${0.9 + 0.1 * enter})`,
                    boxShadow: `0 28px 75px rgba(0,0,0,0.88), 0 0 46px ${GOLD}30`,
                    border: `2.5px solid ${GOLD}66`,
                  }}
                >
                  <Img src={resolveSrc(scene.cardSrc)} style={{ width: "100%", display: "block" }} />
                  <div
                    style={{
                      position: "absolute",
                      inset: 0,
                      background: `linear-gradient(115deg, transparent ${sheenX - 35}%, rgba(255,255,255,0.24) ${sheenX}%, rgba(245,196,81,0.16) ${sheenX + 18}%, transparent ${sheenX + 42}%)`,
                      mixBlendMode: "screen",
                      pointerEvents: "none",
                    }}
                  />
                </div>
              </div>
            )}

            {/* Show green USD price badge ONLY on card scenes that explicitly carry a price */}
            {scene.cardSrc && scene.priceBadge && (
              <div
                style={{
                  padding: "14px 36px",
                  borderRadius: 14,
                  background: "rgba(34, 197, 94, 0.18)",
                  border: `2.5px solid ${EMERALD}`,
                  fontFamily: "Impact, 'Arial Black', sans-serif",
                  fontSize: 58,
                  color: "#FFFFFF",
                  letterSpacing: 1.2,
                  opacity: enter,
                }}
              >
                {scene.priceBadge}
              </div>
            )}
          </>
        )}
      </div>
    </AbsoluteFill>
  );
};

export const TcgDocShort9x16: React.FC<TcgDocProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const scenes = props.scenes || [];
  const timeSec = frame / fps;
  const ctaStartSec = props.closingCtaStartSec;
  const inClosingCta = ctaStartSec !== undefined && timeSec >= ctaStartSec;

  let activeScene = scenes[0];
  for (const sc of scenes) {
    if (timeSec >= sc.startSec && timeSec < sc.endSec) {
      activeScene = sc;
      break;
    }
  }

  return (
    <AbsoluteFill style={{ backgroundColor: "#06080E" }}>
      {scenes.map((sc, idx) => {
        const fromF = Math.round(sc.startSec * fps);
        const durF = Math.max(15, Math.round((sc.endSec - sc.startSec) * fps));
        const sfxSrc =
          sc.sfx === "cash" ? props.sfxCashSrc : sc.sfx === "pop" ? props.sfxPopSrc : props.sfxWhooshSrc;
        return (
          <Sequence key={sc.id || idx} from={fromF} durationInFrames={durF}>
            <ShortSceneBody scene={sc} durationFrames={durF} />
            {idx > 0 && sfxSrc && <Audio src={resolveSrc(sfxSrc)} volume={0.24} />}
          </Sequence>
        );
      })}

      {/* Closing Editorial CTA Card (with generous audio breathing room!) */}
      {ctaStartSec !== undefined && (
        <Sequence
          from={Math.round(ctaStartSec * fps)}
          durationInFrames={Math.max(15, durationInFrames - Math.round(ctaStartSec * fps))}
        >
          <AbsoluteFill
            style={{
              background: "radial-gradient(circle at 50% 44%, rgba(245,196,81,0.22) 0%, #090D18 65%, #05070C 100%)",
              alignItems: "center",
              justifyContent: "center",
              padding: "0 76px",
              gap: 28,
            }}
          >
            <div
              style={{
                padding: "10px 26px",
                borderRadius: 999,
                border: `2px solid ${GOLD}`,
                background: "rgba(245,196,81,0.14)",
                fontFamily: "'Consolas', monospace",
                fontSize: 24,
                fontWeight: 700,
                color: GOLD,
                letterSpacing: 2.2,
              }}
            >
              {props.channelName.toUpperCase()}
            </div>
            <div
              style={{
                fontFamily: "Impact, 'Arial Black', sans-serif",
                fontSize: 74,
                color: "#FFFFFF",
                textAlign: "center",
                lineHeight: 1.12,
                textTransform: "uppercase",
                textShadow: "0 10px 30px rgba(0,0,0,0.9)",
              }}
            >
              {props.closingCtaText || "WATCH THE FULL INVESTIGATION ON OUR CHANNEL"}
            </div>
            <div
              style={{
                padding: "14px 36px",
                borderRadius: 14,
                background: GOLD,
                color: "#07090F",
                fontFamily: "'Segoe UI', sans-serif",
                fontSize: 30,
                fontWeight: 900,
                letterSpacing: 1,
              }}
            >
              FULL 16:9 DOC AVAILABLE NOW ↗
            </div>
          </AbsoluteFill>
        </Sequence>
      )}

      {/* Top Bold Documentary Hook Banner */}
      {!inClosingCta && (
        <div
          style={{
            position: "absolute",
            top: 90,
            left: 52,
            right: 52,
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            gap: 14,
            pointerEvents: "none",
          }}
        >
          <div
            style={{
              padding: "8px 22px",
              borderRadius: 999,
              background: "rgba(6,8,14,0.82)",
              border: `1.5px solid ${GOLD}88`,
              fontFamily: "'Consolas', monospace",
              fontSize: 22,
              fontWeight: 700,
              color: GOLD,
              letterSpacing: 2,
            }}
          >
            {props.channelName.toUpperCase()} • FULL DOC ON CHANNEL
          </div>

          {activeScene?.headline && (
            <div
              style={{
                padding: "12px 26px",
                borderRadius: 14,
                background: "rgba(9,13,22,0.86)",
                border: `2px solid ${GOLD}`,
                fontFamily: "Impact, 'Arial Black', sans-serif",
                fontSize: 46,
                color: "#FFFFFF",
                textAlign: "center",
                textTransform: "uppercase",
                letterSpacing: 1,
              }}
            >
              {activeScene.headline}
            </div>
          )}
        </div>
      )}

      {/* Kinetic Word-by-Word Captions */}
      {!inClosingCta && <KineticCaptions words={props.words || []} accentColor={GOLD} yPercent={77} />}

      {/* Audio */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.11} loop />
      )}
    </AbsoluteFill>
  );
};
