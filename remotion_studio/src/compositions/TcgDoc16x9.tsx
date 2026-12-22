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
  if (val >= 1_000_000) return `$${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 10_000) return `$${Math.round(val / 1000)}K`;
  if (val >= 1_000) return `$${val.toLocaleString("en-US", { maximumFractionDigits: 0 })}`;
  return `$${val.toFixed(0)}`;
};

/** Subtle animated dark architectural grid + warm documentary spotlight background */
const DocumentaryBackdrop: React.FC<{ frame: number; accent?: string }> = ({ frame, accent = GOLD }) => {
  const driftX = (frame * 0.25) % 80;
  const driftY = (frame * 0.15) % 80;
  return (
    <AbsoluteFill
      style={{
        background: `radial-gradient(circle at 28% 24%, ${accent}18 0%, #0C111E 48%, #06080E 100%)`,
      }}
    >
      <div
        style={{
          position: "absolute",
          inset: -80,
          backgroundImage:
            "linear-gradient(rgba(148,163,184,0.055) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,0.055) 1px, transparent 1px)",
          backgroundSize: "80px 80px",
          transform: `translate(${driftX}px, ${driftY}px)`,
        }}
      />
      {/* Cinema Vignette */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          background: "radial-gradient(ellipse at center, transparent 52%, rgba(0,0,0,0.72) 100%)",
        }}
      />
    </AbsoluteFill>
  );
};

/** 1. VEO CLIP SCENE (Full-screen Veo 3 video + vignette + impact text, OR luxury dark card fallback) */
const VeoClipScene: React.FC<{ scene: DocSceneItem; durationFrames: number }> = ({ scene, durationFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 16, stiffness: 120 } });
  const zoom = interpolate(frame, [0, Math.max(1, durationFrames)], [1.0, 1.06], { extrapolateRight: "clamp" });

  if (scene.veoSrc) {
    return (
      <AbsoluteFill style={{ backgroundColor: "#06080E" }}>
        <OffthreadVideo
          src={resolveSrc(scene.veoSrc)}
          muted
          style={{
            width: "100%",
            height: "100%",
            objectFit: "cover",
            transform: `scale(${zoom})`,
          }}
        />
        <AbsoluteFill
          style={{
            background:
              "linear-gradient(180deg, rgba(6,8,14,0.45) 0%, rgba(6,8,14,0.08) 42%, rgba(6,8,14,0.88) 100%)",
          }}
        />
        <div
          style={{
            position: "absolute",
            left: 110,
            right: 110,
            bottom: 115,
            transform: `translateY(${(1 - enter) * 32}px)`,
            opacity: enter,
          }}
        >
          <div style={{ width: 76, height: 4, background: GOLD, marginBottom: 18, borderRadius: 2 }} />
          <div
            style={{
              fontFamily: "'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
              fontSize: 64,
              fontWeight: 900,
              color: "#FFFFFF",
              letterSpacing: -0.5,
              lineHeight: 1.08,
              textShadow: "0 10px 34px rgba(0,0,0,0.85)",
              textTransform: "uppercase",
            }}
          >
            {scene.headline}
          </div>
          {scene.subtext && (
            <div
              style={{
                marginTop: 14,
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 28,
                fontWeight: 500,
                color: "#CBD5E1",
                maxWidth: 1180,
                lineHeight: 1.35,
              }}
            >
              {scene.subtext}
            </div>
          )}
        </div>
      </AbsoluteFill>
    );
  }

  // Graceful editorial fallback when user hasn't dropped hook_N.mp4 yet
  const cardFloat = Math.sin(frame / 22) * 10;
  const rotY = Math.sin(frame / 36) * 10;
  return (
    <AbsoluteFill>
      <DocumentaryBackdrop frame={frame} accent={GOLD} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "110px 130px",
          gap: 72,
        }}
      >
        <div
          style={{
            flex: 1.25,
            transform: `translateY(${(1 - enter) * 36}px)`,
            opacity: enter,
          }}
        >
          <div
            style={{
              display: "inline-block",
              padding: "8px 18px",
              borderRadius: 6,
              background: `${GOLD}22`,
              border: `1.5px solid ${GOLD}`,
              color: GOLD,
              fontFamily: "'Consolas', monospace",
              fontSize: 20,
              fontWeight: 700,
              letterSpacing: 2,
              marginBottom: 24,
            }}
          >
            INVESTIGATION • MARKET CASE FILE
          </div>
          <div
            style={{
              fontFamily: "'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
              fontSize: 74,
              fontWeight: 900,
              color: "#F8FAFC",
              lineHeight: 1.06,
              letterSpacing: -1,
              textTransform: "uppercase",
            }}
          >
            {scene.headline}
          </div>
          {scene.subtext && (
            <div
              style={{
                marginTop: 24,
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 30,
                color: "#94A3B8",
                lineHeight: 1.4,
              }}
            >
              {scene.subtext}
            </div>
          )}
        </div>

        {scene.cardSrc && (
          <div
            style={{
              flex: 0.75,
              display: "flex",
              justifyContent: "center",
              perspective: 1100,
              opacity: enter,
            }}
          >
            <div
              style={{
                width: 410,
                borderRadius: 22,
                overflow: "hidden",
                transform: `translateY(${cardFloat}px) rotateY(${rotY}deg) scale(${0.92 + 0.08 * enter})`,
                boxShadow: `0 32px 80px rgba(0,0,0,0.85), 0 0 48px ${GOLD}28`,
                border: `2px solid ${GOLD}55`,
              }}
            >
              <Img src={resolveSrc(scene.cardSrc)} style={{ width: "100%", display: "block" }} />
            </div>
          </div>
        )}
      </div>
    </AbsoluteFill>
  );
};

/** 2. CARD SHOWCASE SCENE (HD official card with smooth 3D rotation, subtle holo sweep & animated USD price seal) */
const CardShowcaseScene: React.FC<{ scene: DocSceneItem }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 120 } });
  const pricePop = spring({ frame: Math.max(0, frame - 14), fps, config: { damping: 12, stiffness: 170 } });

  const rotY = Math.sin(frame / 30) * 12;
  const floatY = Math.sin(frame / 20) * 8;
  const sheenX = interpolate((frame * 1.4) % 140, [0, 140], [-140, 260]);

  return (
    <AbsoluteFill>
      <DocumentaryBackdrop frame={frame} accent={GOLD} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          padding: "110px 130px",
          gap: 96,
        }}
      >
        {/* Left: Official HD Card in 3D */}
        <div
          style={{
            flex: 0.9,
            display: "flex",
            justifyContent: "center",
            alignItems: "center",
            perspective: 1200,
          }}
        >
          <div
            style={{
              position: "relative",
              width: 470,
              borderRadius: 24,
              overflow: "hidden",
              transform: `translateY(${floatY + (1 - enter) * 40}px) rotateY(${rotY}deg) scale(${0.86 + 0.14 * enter})`,
              boxShadow: `0 36px 90px rgba(0,0,0,0.9), 0 0 60px ${GOLD}26`,
              border: `2px solid ${GOLD}66`,
              opacity: enter,
            }}
          >
            {scene.cardSrc && <Img src={resolveSrc(scene.cardSrc)} style={{ width: "100%", display: "block" }} />}
            {/* Subtle holographic sheen sweep */}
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

        {/* Right: Editorial Card Dossier */}
        <div
          style={{
            flex: 1.1,
            display: "flex",
            flexDirection: "column",
            gap: 20,
            transform: `translateX(${(1 - enter) * 45}px)`,
            opacity: enter,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
            <span
              style={{
                padding: "7px 16px",
                borderRadius: 6,
                background: "rgba(245, 196, 81, 0.14)",
                border: `1.5px solid ${GOLD}88`,
                color: GOLD,
                fontFamily: "'Consolas', monospace",
                fontSize: 20,
                fontWeight: 700,
                letterSpacing: 1.4,
              }}
            >
              {(scene.cardSet || "COLLECTIBLE ARCHIVE").toUpperCase()}
            </span>
            {scene.cardRarity && (
              <span
                style={{
                  fontFamily: "'Consolas', monospace",
                  fontSize: 19,
                  color: "#94A3B8",
                  letterSpacing: 1,
                }}
              >
                • {scene.cardRarity}
              </span>
            )}
          </div>

          <div
            style={{
              fontFamily: "'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
              fontSize: 66,
              fontWeight: 900,
              color: "#F8FAFC",
              lineHeight: 1.06,
              letterSpacing: -0.8,
            }}
          >
            {scene.cardName || scene.headline}
          </div>

          {scene.headline && scene.cardName && scene.headline.toLowerCase() !== scene.cardName.toLowerCase() && (
            <div
              style={{
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 30,
                fontWeight: 700,
                color: GOLD,
                textTransform: "uppercase",
                letterSpacing: 0.8,
              }}
            >
              {scene.headline}
            </div>
          )}

          {scene.priceBadge && (
            <div
              style={{
                marginTop: 8,
                alignSelf: "flex-start",
                transform: `scale(${0.65 + 0.35 * pricePop})`,
                opacity: pricePop,
                padding: "18px 34px",
                borderRadius: 14,
                background: "linear-gradient(135deg, rgba(34,197,94,0.18) 0%, rgba(16,185,129,0.08) 100%)",
                border: `2.5px solid ${EMERALD}`,
                boxShadow: "0 16px 40px rgba(0,0,0,0.6), 0 0 28px rgba(34,197,94,0.22)",
              }}
            >
              <div
                style={{
                  fontFamily: "'Consolas', monospace",
                  fontSize: 16,
                  color: "#86EFAC",
                  letterSpacing: 2,
                  marginBottom: 4,
                }}
              >
                ESTIMATED MARKET VALUE
              </div>
              <div
                style={{
                  fontFamily: "'Segoe UI', Impact, sans-serif",
                  fontSize: 60,
                  fontWeight: 900,
                  color: "#FFFFFF",
                  lineHeight: 1.0,
                }}
              >
                {scene.priceBadge}
              </div>
            </div>
          )}

          {scene.subtext && (
            <div
              style={{
                marginTop: 6,
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 27,
                color: "#CBD5E1",
                lineHeight: 1.45,
                maxWidth: 740,
              }}
            >
              {scene.subtext}
            </div>
          )}
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 3. PRICE CHART SCENE (Smooth animated financial SVG line chart in USD with % delta badge) */
const PriceChartScene: React.FC<{ scene: DocSceneItem; durationFrames: number }> = ({
  scene,
  durationFrames,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 16, stiffness: 120 } });

  const pts: ChartDataPoint[] =
    scene.chartPoints && scene.chartPoints.length >= 2
      ? scene.chartPoints
      : [
          { label: "2018", value: 1200 },
          { label: "2020", value: 18500 },
          { label: "2021", value: 68000 },
          { label: "2022", value: 42000 },
          { label: "2025", value: 54000 },
        ];

  const firstVal = pts[0].value || 1;
  const lastVal = pts[pts.length - 1].value;
  const isUp = lastVal >= firstVal;
  const lineCol = isUp ? EMERALD : CRIMSON;
  const pctChange = ((lastVal - firstVal) / Math.max(1, Math.abs(firstVal))) * 100;
  const pctText = `${pctChange >= 0 ? "+" : ""}${Math.round(pctChange).toLocaleString("en-US")}%`;

  const values = pts.map((p) => p.value);
  const minV = Math.min(...values) * 0.82;
  const maxV = Math.max(...values) * 1.12 || 100;

  const svgW = 1480;
  const svgH = 540;
  const padL = 135;
  const padR = 145;
  const padT = 66;
  const padB = 74;
  const plotW = svgW - padL - padR;
  const plotH = svgH - padT - padB;

  const coords = pts.map((p, i) => {
    const x = padL + (plotW * i) / Math.max(1, pts.length - 1);
    const norm = (p.value - minV) / Math.max(1, maxV - minV);
    const y = padT + plotH * (1 - norm);
    return { x, y, ...p };
  });

  // Animate chart drawing from left to right cleanly across first 65% of scene
  const drawProg = interpolate(frame, [6, Math.max(24, Math.round(durationFrames * 0.65))], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const linePath = coords.map((c, i) => `${i === 0 ? "M" : "L"} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(" ");
  const areaPath =
    `${linePath} L ${coords[coords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} ` +
    `L ${coords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;

  return (
    <AbsoluteFill>
      <DocumentaryBackdrop frame={frame} accent={lineCol} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          padding: "110px 120px 84px 120px",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          opacity: enter,
        }}
      >
        {/* Header Row */}
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
          <div>
            <div
              style={{
                fontFamily: "'Consolas', monospace",
                fontSize: 20,
                color: GOLD,
                letterSpacing: 2,
                marginBottom: 8,
              }}
            >
              MARKET PERFORMANCE • USD
            </div>
            <div
              style={{
                fontFamily: "'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
                fontSize: 54,
                fontWeight: 900,
                color: "#F8FAFC",
                letterSpacing: -0.6,
              }}
            >
              {scene.chartTitle || scene.headline}
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: 22 }}>
            <div
              style={{
                padding: "12px 26px",
                borderRadius: 12,
                background: `${lineCol}22`,
                border: `2px solid ${lineCol}`,
                textAlign: "right",
              }}
            >
              <div style={{ fontFamily: "'Consolas', monospace", fontSize: 16, color: "#CBD5E1" }}>
                NET CHANGE
              </div>
              <div style={{ fontFamily: "'Segoe UI', Impact, sans-serif", fontSize: 42, fontWeight: 900, color: lineCol }}>
                {pctText}
              </div>
            </div>

            {scene.cardSrc && (
              <div
                style={{
                  width: 96,
                  borderRadius: 10,
                  overflow: "hidden",
                  border: `2px solid ${GOLD}66`,
                  boxShadow: "0 10px 26px rgba(0,0,0,0.7)",
                }}
              >
                <Img src={resolveSrc(scene.cardSrc)} style={{ width: "100%", display: "block" }} />
              </div>
            )}
          </div>
        </div>

        {/* Chart Terminal Panel */}
        <div
          style={{
            background: "rgba(10, 15, 28, 0.84)",
            border: "1.5px solid rgba(148,163,184,0.22)",
            borderRadius: 20,
            padding: "24px 30px",
            boxShadow: "0 24px 60px rgba(0,0,0,0.7)",
          }}
        >
          <svg width={svgW} height={svgH} viewBox={`0 0 ${svgW} ${svgH}`} style={{ width: "100%", height: "auto" }}>
            <defs>
              <linearGradient id="docAreaGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor={lineCol} stopOpacity="0.34" />
                <stop offset="100%" stopColor={lineCol} stopOpacity="0.0" />
              </linearGradient>
              <clipPath id="docRevealClip">
                <rect x={0} y={0} width={padL + plotW * drawProg + 4} height={svgH} />
              </clipPath>
            </defs>

            {/* Horizontal Gridlines & USD Y-Axis Labels */}
            {[0, 0.25, 0.5, 0.75, 1].map((g, gi) => {
              const gy = padT + plotH * (1 - g);
              const valAt = minV + (maxV - minV) * g;
              return (
                <g key={gi}>
                  <line
                    x1={padL}
                    y1={gy}
                    x2={padL + plotW}
                    y2={gy}
                    stroke="rgba(148,163,184,0.16)"
                    strokeDasharray="6 6"
                  />
                  <text
                    x={padL - 18}
                    y={gy + 7}
                    textAnchor="end"
                    fill="#94A3B8"
                    fontFamily="Consolas, monospace"
                    fontSize="22"
                    fontWeight="700"
                  >
                    {formatUsd(valAt)}
                  </text>
                </g>
              );
            })}

            {/* Animated Line + Gradient Fill */}
            <g clipPath="url(#docRevealClip)">
              <path d={areaPath} fill="url(#docAreaGrad)" />
              <path
                d={linePath}
                fill="none"
                stroke={lineCol}
                strokeWidth="7"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </g>

            {/* Point Markers + USD Labels OUTSIDE clipPath so rightmost label NEVER clips */}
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
                  <circle cx={c.x} cy={c.y} r="10" fill="#0B1120" stroke={lineCol} strokeWidth="5" />
                  <text
                    x={c.x}
                    y={c.y - 22}
                    textAnchor="middle"
                    fill="#F8FAFC"
                    fontFamily="Segoe UI, sans-serif"
                    fontSize="24"
                    fontWeight="800"
                  >
                    {formatUsd(c.value)}
                  </text>
                </g>
              );
            })}

            {/* X-Axis Year Labels */}
            {coords.map((c, idx) => (
              <text
                key={idx}
                x={c.x}
                y={svgH - 20}
                textAnchor="middle"
                fill="#CBD5E1"
                fontFamily="Consolas, monospace"
                fontSize="24"
                fontWeight="700"
              >
                {c.label}
              </text>
            ))}
          </svg>
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 4. TIMELINE EVENT SCENE (Clean editorial year milestone + animated highlighter sweep) */
const TimelineEventScene: React.FC<{ scene: DocSceneItem }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 15, stiffness: 120 } });
  const highlightWidth = interpolate(frame, [10, 34], [0, 100], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  return (
    <AbsoluteFill>
      <DocumentaryBackdrop frame={frame} accent={GOLD} />
      {/* Subtle massive editorial year watermark */}
      {scene.year && (
        <div
          style={{
            position: "absolute",
            right: 90,
            top: 120,
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 320,
            color: "rgba(245, 196, 81, 0.065)",
            letterSpacing: -6,
            userSelect: "none",
          }}
        >
          {scene.year}
        </div>
      )}

      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          padding: "110px 150px",
        }}
      >
        {/* Left Vertical Gold Timeline Rail */}
        <div
          style={{
            width: 8,
            height: 520 * enter,
            background: `linear-gradient(180deg, ${GOLD} 0%, rgba(245,196,81,0.12) 100%)`,
            borderRadius: 4,
            marginRight: 58,
            flexShrink: 0,
          }}
        />

        <div style={{ flex: 1, opacity: enter, transform: `translateX(${(1 - enter) * 36}px)` }}>
          {scene.year && (
            <div
              style={{
                display: "inline-block",
                padding: "10px 26px",
                borderRadius: 8,
                background: GOLD,
                color: "#090D14",
                fontFamily: "Impact, 'Arial Black', sans-serif",
                fontSize: 42,
                letterSpacing: 2,
                marginBottom: 28,
              }}
            >
              {scene.year}
            </div>
          )}

          <div
            style={{
              fontFamily: "'Segoe UI', 'Helvetica Neue', Arial, sans-serif",
              fontSize: 66,
              fontWeight: 900,
              color: "#F8FAFC",
              lineHeight: 1.12,
              maxWidth: 1320,
            }}
          >
            {scene.headline}
          </div>

          {scene.highlightPhrase && (
            <div style={{ marginTop: 34, position: "relative", display: "inline-block" }}>
              <div
                style={{
                  position: "absolute",
                  left: -10,
                  top: 4,
                  bottom: 4,
                  width: `${highlightWidth}%`,
                  background: "rgba(245, 196, 81, 0.28)",
                  borderLeft: `6px solid ${GOLD}`,
                  borderRadius: 6,
                }}
              />
              <span
                style={{
                  position: "relative",
                  padding: "8px 18px",
                  fontFamily: "'Segoe UI', Arial, sans-serif",
                  fontSize: 38,
                  fontWeight: 800,
                  color: "#FEF08A",
                }}
              >
                {scene.highlightPhrase}
              </span>
            </div>
          )}

          {scene.subtext && (
            <div
              style={{
                marginTop: 26,
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 28,
                color: "#94A3B8",
                lineHeight: 1.45,
                maxWidth: 1180,
              }}
            >
              {scene.subtext}
            </div>
          )}
        </div>
      </div>
    </AbsoluteFill>
  );
};

/** 5. HEADLINE / QUOTE SCENE (Investigative dark editorial card + yellow marker highlight) */
const HeadlineQuoteScene: React.FC<{ scene: DocSceneItem }> = ({ scene }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const enter = spring({ frame, fps, config: { damping: 15, stiffness: 115 } });
  const markerW = interpolate(frame, [10, 36], [0, 100], { extrapolateLeft: "clamp", extrapolateRight: "clamp" });

  return (
    <AbsoluteFill>
      <DocumentaryBackdrop frame={frame} accent={GOLD} />
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "110px 160px",
        }}
      >
        <div
          style={{
            width: "100%",
            maxWidth: 1460,
            background: "rgba(13, 19, 34, 0.92)",
            border: "1.5px solid rgba(245, 196, 81, 0.34)",
            borderRadius: 24,
            padding: "66px 76px",
            boxShadow: "0 36px 90px rgba(0,0,0,0.85)",
            transform: `scale(${0.92 + 0.08 * enter})`,
            opacity: enter,
          }}
        >
          <div
            style={{
              fontFamily: "Georgia, serif",
              fontSize: 120,
              color: GOLD,
              lineHeight: 0.55,
              marginBottom: 18,
              opacity: 0.75,
            }}
          >
            “
          </div>

          <div
            style={{
              fontFamily: "Georgia, 'Times New Roman', serif",
              fontSize: 56,
              fontWeight: 700,
              color: "#F8FAFC",
              lineHeight: 1.24,
            }}
          >
            {scene.headline}
          </div>

          {scene.highlightPhrase && (
            <div style={{ marginTop: 30, position: "relative", display: "inline-block" }}>
              <div
                style={{
                  position: "absolute",
                  inset: "2px -8px",
                  width: `calc(${markerW}% + 16px)`,
                  background: GOLD,
                  borderRadius: 6,
                }}
              />
              <span
                style={{
                  position: "relative",
                  padding: "4px 12px",
                  fontFamily: "'Segoe UI', Arial, sans-serif",
                  fontSize: 34,
                  fontWeight: 900,
                  color: "#090D14",
                }}
              >
                {scene.highlightPhrase}
              </span>
            </div>
          )}

          <div
            style={{
              marginTop: 38,
              paddingTop: 22,
              borderTop: "1px solid rgba(148,163,184,0.22)",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
            }}
          >
            <span
              style={{
                fontFamily: "'Consolas', monospace",
                fontSize: 22,
                color: GOLD,
                letterSpacing: 1.5,
              }}
            >
              — {(scene.quoteSource || "MARKET ARCHIVE REPORT").toUpperCase()}
            </span>
            {scene.year && (
              <span style={{ fontFamily: "'Consolas', monospace", fontSize: 22, color: "#64748B" }}>
                {scene.year}
              </span>
            )}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const TcgDoc16x9: React.FC<TcgDocProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const scenes = props.scenes || [];
  const timeSec = frame / fps;

  let activeScene = scenes[0];
  for (const sc of scenes) {
    if (timeSec >= sc.startSec && timeSec < sc.endSec) {
      activeScene = sc;
      break;
    }
  }
  const progressPct = Math.min(100, (frame / Math.max(1, durationInFrames - 1)) * 100);

  return (
    <AbsoluteFill style={{ backgroundColor: "#06080E" }}>
      {scenes.map((sc, idx) => {
        const fromF = Math.round(sc.startSec * fps);
        const durF = Math.max(15, Math.round((sc.endSec - sc.startSec) * fps));
        const sfxSrc =
          sc.sfx === "cash"
            ? props.sfxCashSrc
            : sc.sfx === "pop"
            ? props.sfxPopSrc
            : props.sfxWhooshSrc;

        return (
          <Sequence key={sc.id || idx} from={fromF} durationInFrames={durF}>
            {sc.visualType === "veo_clip" && <VeoClipScene scene={sc} durationFrames={durF} />}
            {sc.visualType === "card_showcase" && <CardShowcaseScene scene={sc} />}
            {sc.visualType === "price_chart" && <PriceChartScene scene={sc} durationFrames={durF} />}
            {sc.visualType === "timeline_event" && <TimelineEventScene scene={sc} />}
            {sc.visualType === "headline_quote" && <HeadlineQuoteScene scene={sc} />}

            {idx > 0 && sfxSrc && (
              <Audio src={resolveSrc(sfxSrc)} volume={sc.sfx === "cash" ? 0.28 : 0.22} />
            )}
          </Sequence>
        );
      })}

      {/* Minimalist Top Editorial Documentary Chrome */}
      <div
        style={{
          position: "absolute",
          top: 34,
          left: 56,
          right: 56,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          pointerEvents: "none",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <div style={{ width: 10, height: 10, borderRadius: "50%", background: GOLD }} />
          <span
            style={{
              fontFamily: "'Consolas', monospace",
              fontSize: 20,
              fontWeight: 700,
              color: "#CBD5E1",
              letterSpacing: 1.8,
              textShadow: "0 2px 10px rgba(0,0,0,0.9)",
            }}
          >
            {activeScene?.chapter || props.title.toUpperCase()}
          </span>
        </div>

        <span
          style={{
            fontFamily: "'Segoe UI', sans-serif",
            fontSize: 20,
            fontWeight: 700,
            color: "rgba(248, 250, 252, 0.55)",
            letterSpacing: 1.4,
            textShadow: "0 2px 10px rgba(0,0,0,0.9)",
          }}
        >
          {props.channelName.toUpperCase()}
        </span>
      </div>

      {/* Subtle Bottom Progress Hairline */}
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          bottom: 0,
          height: 5,
          background: "rgba(255,255,255,0.08)",
        }}
      >
        <div style={{ width: `${progressPct}%`, height: "100%", background: GOLD }} />
      </div>

      {/* Master Narration + Subtle Documentary Suspense Bed (~10%) */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.1} loop />
      )}
    </AbsoluteFill>
  );
};
