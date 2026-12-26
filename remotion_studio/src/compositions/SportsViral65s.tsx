import React from "react";
import {
  AbsoluteFill,
  Audio,
  Easing,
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
import {
  SportsBeatItem,
  SportsOpeningSplit,
  SportsPointerOverlay,
  SportsTransitionType,
  SportsVersusCard,
  SportsViral65sProps,
  SportsVisualCallout,
} from "../types";

const TRANSITION_FRAMES = 6; // Cortes secos e rápidos (6 frames @ 30fps = 200ms)

const resolveSrc = (src?: string): string => {
  if (!src) return "";
  if (src.startsWith("http://") || src.startsWith("https://")) return src;
  return staticFile(src);
};

/** Micro-shake sutil nos primeiros 5 frames de cortes de impacto */
const computeImpactShake = (
  localFrame: number,
  intensity: number,
): { sx: number; sy: number } => {
  if (localFrame < 0 || localFrame > 6 || intensity <= 0) {
    return { sx: 0, sy: 0 };
  }
  const decay = Math.exp(-localFrame * 0.48);
  return {
    sx: Math.sin(localFrame * 2.9) * intensity * decay,
    sy: Math.cos(localFrame * 3.7) * intensity * 0.65 * decay,
  };
};

/** Elemento de mídia reutilizável: prioriza <OffthreadVideo muted> em movimento real ou <Img> no fallback */
const MediaElement: React.FC<{
  src: string;
  mediaType?: "video" | "image";
  objectPosition?: string;
  style?: React.CSSProperties;
}> = ({ src, mediaType = "image", objectPosition = "50% 25%", style }) => {
  const resolved = resolveSrc(src);
  if (!resolved) return null;
  const baseStyle: React.CSSProperties = {
    width: "100%",
    height: "100%",
    objectFit: "cover",
    objectPosition,
    willChange: "transform",
    ...style,
  };
  if (mediaType === "video") {
    return <OffthreadVideo src={resolved} muted style={baseStyle} />;
  }
  return <Img src={resolved} style={baseStyle} />;
};

/**
 * Setas SVG vermelhas/amarelas e pontos de interrogação (???) animados com bounce/pulse.
 * Limpo, direto e sem poluir a tela com caixas pesadas.
 */
const PointerOverlayLayer: React.FC<{
  pointer: SportsPointerOverlay;
  focusX?: number;
  focusY?: number;
  localFrame: number;
  fps: number;
}> = ({ pointer, focusX = 50, focusY = 35, localFrame, fps }) => {
  const enter = spring({
    frame: Math.max(0, localFrame - 3),
    fps,
    config: { damping: 11, stiffness: 280, mass: 0.65 },
  });
  const bounce = Math.sin(localFrame * 0.36) * 12;
  const pulse = 1 + 0.055 * Math.sin(localFrame * 0.32);

  if (pointer.type === "question_marks") {
    const q2 = spring({
      frame: Math.max(0, localFrame - 6),
      fps,
      config: { damping: 10, stiffness: 260, mass: 0.6 },
    });
    const q3 = spring({
      frame: Math.max(0, localFrame - 9),
      fps,
      config: { damping: 10, stiffness: 260, mass: 0.6 },
    });

    return (
      <div
        style={{
          position: "absolute",
          top: 290,
          left: 0,
          right: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            gap: 24,
            transform: `translateY(${(bounce * 0.55).toFixed(1)}px)`,
          }}
        >
          {[
            { s: enter, rot: -16, color: "#FACC15", size: 126 },
            { s: q2, rot: 2, color: "#EF4444", size: 152 },
            { s: q3, rot: 16, color: "#FACC15", size: 126 },
          ].map((q, qi) => (
            <span
              key={qi}
              style={{
                fontFamily: "Impact, 'Arial Black', sans-serif",
                fontSize: q.size,
                fontWeight: 900,
                color: q.color,
                display: "inline-block",
                transform: `scale(${(q.s * pulse).toFixed(4)}) rotate(${q.rot}deg)`,
                WebkitTextStroke: "8px #000000",
                paintOrder: "stroke fill",
                textShadow: "0 12px 0 #000000, 0 18px 34px rgba(0,0,0,0.92)",
                lineHeight: 0.9,
              }}
            >
              ?
            </span>
          ))}
        </div>
        {pointer.label ? (
          <div
            style={{
              marginTop: 18,
              transform: `scale(${enter.toFixed(4)})`,
              backgroundColor: "#EF4444",
              color: "#FFFFFF",
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 40,
              fontWeight: 900,
              letterSpacing: 1.5,
              padding: "8px 26px",
              borderRadius: 12,
              border: "4px solid #000000",
              boxShadow: "0 8px 0 #000000, 0 14px 30px rgba(0,0,0,0.85)",
              textTransform: "uppercase",
            }}
          >
            {pointer.label}
          </div>
        ) : null}
      </div>
    );
  }

  // Seta SVG vermelha ou amarela apontando diretamente para o rosto detectado (focusX, focusY) sem tampá-lo!
  const isRed = pointer.type === "arrow_red";
  const fill = isRed ? "#EF4444" : "#FACC15";
  const side = pointer.target_side || "left";

  const targetX = Math.max(140, Math.min(940, Math.round((focusX / 100) * 1080)));
  const targetY = Math.max(460, Math.min(960, Math.round((focusY / 100) * 1920) + 120));

  let leftPx: number;
  let topPx: number;
  let angleDeg: number;

  if (side === "left") {
    // Aponta da direita para a esquerda diretamente para o rosto na metade esquerda do split-screen!
    leftPx = Math.max(360, Math.min(620, targetX + 150));
    topPx = Math.max(520, Math.min(900, targetY + 20));
    angleDeg = 162;
  } else if (side === "right") {
    leftPx = Math.max(260, Math.min(540, targetX - 310));
    topPx = Math.max(520, Math.min(900, targetY + 20));
    angleDeg = 18;
  } else {
    leftPx = Math.max(120, Math.min(680, targetX - 180));
    topPx = Math.max(460, Math.min(880, targetY - 60));
    angleDeg = 35;
  }

  const rad = (angleDeg * Math.PI) / 180;
  const bx = Math.cos(rad) * bounce;
  const by = Math.sin(rad) * bounce;

  return (
    <div
      style={{
        position: "absolute",
        left: leftPx,
        top: topPx,
        transform: `translate3d(${bx.toFixed(1)}px, ${by.toFixed(1)}px, 0) scale(${(enter * pulse).toFixed(4)})`,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        pointerEvents: "none",
        filter: "drop-shadow(0 10px 18px rgba(0,0,0,0.88))",
      }}
    >
      {pointer.label ? (
        <div
          style={{
            marginBottom: 8,
            backgroundColor: fill,
            color: isRed ? "#FFFFFF" : "#05070C",
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 38,
            fontWeight: 900,
            letterSpacing: 1.4,
            padding: "6px 20px",
            borderRadius: 10,
            border: "4px solid #000000",
            boxShadow: "0 7px 0 #000000",
            textTransform: "uppercase",
            whiteSpace: "nowrap",
          }}
        >
          {pointer.label}
        </div>
      ) : null}
      <svg
        width="180"
        height="140"
        viewBox="0 0 180 140"
        style={{
          transform: `rotate(${angleDeg}deg)`,
          overflow: "visible",
        }}
      >
        <path
          d="M 10 54 L 106 54 L 106 24 L 174 70 L 106 116 L 106 86 L 10 86 Z"
          fill={fill}
          stroke="#000000"
          strokeWidth="12"
          strokeLinejoin="round"
        />
        <path
          d="M 10 54 L 106 54 L 106 24 L 174 70 L 106 116 L 106 86 L 10 86 Z"
          fill={fill}
        />
      </svg>
    </div>
  );
};

/**
 * Gráficos dinâmicos no terço superior que reagem ao roteiro (`stat_badge` e `list_marker`).
 * Estética limpa Dark/Celeste (azul Cruz Azul + branco), entrada rápida spring/fade e zona segura
 * longe do badge do topo, dos rostos, das legendas (76%) e da UI lateral do YouTube Shorts/TikTok.
 */
const VisualCalloutLayer: React.FC<{
  callout: SportsVisualCallout;
  localFrame: number;
  durFrames: number;
  fps: number;
}> = ({ callout, localFrame, durFrames, fps }) => {
  const enter = spring({
    frame: Math.max(0, localFrame - 2),
    fps,
    config: { damping: 14, stiffness: 320, mass: 0.65 },
  });
  const fadeIn = interpolate(localFrame, [0, 5], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const fadeOut = interpolate(
    localFrame,
    [Math.max(6, durFrames - 6), Math.max(10, durFrames)],
    [1, 0],
    {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
    },
  );
  const opacity = Math.min(fadeIn, fadeOut);
  const translateY = interpolate(enter, [0, 1], [-22, 0]);
  const scale = interpolate(enter, [0, 1], [0.92, 1.0]);

  const rawText = (callout.text || "").trim().toUpperCase();
  if (!rawText) return null;

  const celesteBlue = "#1D6FD8";
  const celesteBright = "#38BDF8";
  const darkSurface = "rgba(10, 16, 29, 0.90)";

  if (callout.type === "list_marker") {
    // Separa marcador numérico inicial (ex.: "01 · NÓMINA" ou "01 - BASE")
    const m = rawText.match(/^(\d{1,2})\s*[·\-:|.]\s*(.+)$/);
    const numPart = m ? m[1].padStart(2, "0") : "";
    const labelPart = m ? m[2].trim() : rawText;

    return (
      <div
        style={{
          position: "absolute",
          top: 178,
          left: 52,
          right: 128,
          display: "flex",
          justifyContent: "flex-start",
          pointerEvents: "none",
          opacity,
          transform: `translate3d(0, ${translateY.toFixed(1)}px, 0) scale(${scale.toFixed(4)})`,
        }}
      >
        <div
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 18,
            backgroundColor: darkSurface,
            border: `2px solid ${celesteBright}AA`,
            borderRadius: 16,
            padding: "12px 24px 12px 14px",
            boxShadow: "0 14px 36px rgba(0, 0, 0, 0.72), 0 0 24px rgba(29, 111, 216, 0.30)",
          }}
        >
          {numPart ? (
            <div
              style={{
                background: `linear-gradient(135deg, ${celesteBlue}, ${celesteBright})`,
                color: "#FFFFFF",
                fontFamily: "'Segoe UI', 'Arial Black', Impact, sans-serif",
                fontSize: 38,
                fontWeight: 900,
                letterSpacing: 1.2,
                padding: "6px 16px",
                borderRadius: 11,
                lineHeight: 1.0,
                boxShadow: "0 4px 14px rgba(29, 111, 216, 0.55)",
              }}
            >
              {numPart}
            </div>
          ) : null}
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            {callout.sublabel ? (
              <span
                style={{
                  fontFamily: "'Segoe UI', Arial, sans-serif",
                  fontSize: 18,
                  fontWeight: 800,
                  letterSpacing: 2.2,
                  color: celesteBright,
                  textTransform: "uppercase",
                  lineHeight: 1.05,
                }}
              >
                {callout.sublabel}
              </span>
            ) : null}
            <span
              style={{
                fontFamily: "'Segoe UI', 'Arial Black', Impact, sans-serif",
                fontSize: 40,
                fontWeight: 900,
                letterSpacing: 1.3,
                color: "#F8FAFC",
                textTransform: "uppercase",
                lineHeight: 1.05,
              }}
            >
              {labelPart}
            </span>
          </div>
        </div>
      </div>
    );
  }

  // `stat_badge`: cartela limpa Dark/Celeste no terço superior destacando número/dado real da matéria
  const numMatch = rawText.match(/^([+$€£]?\d+(?:[.,]\d+)?[MK%]?)\s+(.+)$/);
  const leadStat = numMatch ? numMatch[1] : "";
  const restLabel = numMatch ? numMatch[2].trim() : rawText;

  return (
    <div
      style={{
        position: "absolute",
        top: 178,
        left: 64,
        right: 64,
        display: "flex",
        justifyContent: "center",
        pointerEvents: "none",
        opacity,
        transform: `translate3d(0, ${translateY.toFixed(1)}px, 0) scale(${scale.toFixed(4)})`,
      }}
    >
      <div
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 18,
          backgroundColor: darkSurface,
          border: `2px solid ${celesteBlue}`,
          borderLeft: `8px solid ${celesteBright}`,
          borderRadius: 16,
          padding: "13px 28px",
          boxShadow: "0 16px 40px rgba(0, 0, 0, 0.76), 0 0 26px rgba(56, 189, 248, 0.24)",
        }}
      >
        {leadStat ? (
          <span
            style={{
              fontFamily: "Impact, 'Arial Black', 'Segoe UI', sans-serif",
              fontSize: 54,
              fontWeight: 900,
              letterSpacing: 1.0,
              color: celesteBright,
              lineHeight: 0.95,
              textShadow: "0 4px 16px rgba(56, 189, 248, 0.45)",
            }}
          >
            {leadStat}
          </span>
        ) : null}
        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
          {callout.sublabel ? (
            <span
              style={{
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontSize: 17,
                fontWeight: 800,
                letterSpacing: 2.2,
                color: celesteBright,
                textTransform: "uppercase",
                lineHeight: 1.05,
              }}
            >
              {callout.sublabel}
            </span>
          ) : null}
          <span
            style={{
              fontFamily: "'Segoe UI', 'Arial Black', Impact, sans-serif",
              fontSize: leadStat ? 38 : 42,
              fontWeight: 900,
              letterSpacing: 1.4,
              color: "#FFFFFF",
              textTransform: "uppercase",
              lineHeight: 1.05,
            }}
          >
            {restLabel}
          </span>
        </div>
      </div>
    </div>
  );
};

/** Beat #1 (0–3.5s): Gancho Split-Screen em Movimento + Manchete Grande Branca/Amarela Contornada */
const OpeningSplitHookLayer: React.FC<{
  split: SportsOpeningSplit;
  headlineBanner: string;
  primaryColor: string;
  secondaryColor: string;
  localFrame: number;
  durFrames: number;
  fps: number;
}> = ({
  split,
  headlineBanner,
  primaryColor,
  secondaryColor,
  localFrame,
  durFrames,
  fps,
}) => {
  const prog = Math.max(0, Math.min(1, localFrame / Math.max(1, durFrames)));
  const slam = spring({
    frame: localFrame,
    fps,
    config: { damping: 12, stiffness: 290, mass: 0.65 },
  });
  const leftScale = interpolate(prog, [0, 1], [1.03, 1.11]);
  const rightScale = interpolate(prog, [0, 1], [1.11, 1.03]);
  const { sx, sy } = computeImpactShake(localFrame, 8);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#05070C",
        transform: `translate3d(${sx.toFixed(1)}px, ${sy.toFixed(1)}px, 0)`,
      }}
    >
      {/* Metade Esquerda em Movimento (com recorte inferior extra de 12% em vídeos para zero tarja de TV) */}
      <div
        style={{
          position: "absolute",
          left: 0,
          top: 0,
          width: "50%",
          height: "100%",
          overflow: "hidden",
          borderRight: `5px solid ${primaryColor}`,
        }}
      >
        <div style={{ position: "absolute", left: 0, top: 0, width: "100%", height: split.leftMediaType === "video" ? "112%" : "100%" }}>
          <MediaElement
            src={split.leftSrc}
            mediaType={split.leftMediaType}
            objectPosition={`${split.leftFocusX.toFixed(1)}% ${split.leftFocusY.toFixed(1)}%`}
            style={{ transform: `scale(${leftScale.toFixed(4)})` }}
          />
        </div>
      </div>

      {/* Metade Direita em Movimento (com recorte inferior extra de 12% em vídeos para zero tarja de TV) */}
      <div
        style={{
          position: "absolute",
          right: 0,
          top: 0,
          width: "50%",
          height: "100%",
          overflow: "hidden",
          borderLeft: `5px solid ${secondaryColor}`,
        }}
      >
        <div style={{ position: "absolute", left: 0, top: 0, width: "100%", height: split.rightMediaType === "video" ? "112%" : "100%" }}>
          <MediaElement
            src={split.rightSrc}
            mediaType={split.rightMediaType}
            objectPosition={`${split.rightFocusX.toFixed(1)}% ${split.rightFocusY.toFixed(1)}%`}
            style={{ transform: `scale(${rightScale.toFixed(4)})` }}
          />
        </div>
      </div>

      {/* Divisória central limpa */}
      <div
        style={{
          position: "absolute",
          left: "50%",
          top: 0,
          bottom: 0,
          width: 8,
          transform: "translateX(-50%)",
          background: `linear-gradient(180deg, ${primaryColor}, #FFFFFF, ${secondaryColor})`,
          boxShadow: "0 0 24px rgba(0,0,0,0.95)",
        }}
      />

      {/* Manchete Grande Branca/Amarela com Borda Preta Grossa (sem caixa pesada poluindo) */}
      {headlineBanner ? (
        <div
          style={{
            position: "absolute",
            top: 196,
            left: 42,
            right: 42,
            textAlign: "center",
            transform: `scale(${interpolate(slam, [0, 1], [1.42, 1.0]).toFixed(4)}) rotate(-1.6deg)`,
            pointerEvents: "none",
          }}
        >
          <div
            style={{
              fontFamily: "Impact, 'Arial Black', 'Segoe UI', sans-serif",
              fontSize: 88,
              fontWeight: 900,
              lineHeight: 1.02,
              letterSpacing: 1.8,
              color: "#FACC15",
              textTransform: "uppercase",
              WebkitTextStroke: "7px #000000",
              paintOrder: "stroke fill",
              textShadow:
                "0 10px 0 #000000, 0 18px 36px rgba(0,0,0,0.95), 0 0 28px rgba(250,204,21,0.35)",
            }}
          >
            {headlineBanner}
          </div>
        </div>
      ) : null}
    </AbsoluteFill>
  );
};

/** Tela Dividida de Debate / Versus no meio do vídeo (suporta vídeo em movimento ou foto limpa) */
const VersusSplitLayer: React.FC<{
  versus: SportsVersusCard;
  primaryColor: string;
  secondaryColor: string;
  localFrame: number;
  durFrames: number;
  fps: number;
}> = ({ versus, primaryColor, secondaryColor, localFrame, durFrames, fps }) => {
  const prog = Math.max(0, Math.min(1, localFrame / Math.max(1, durFrames)));
  const slam = spring({
    frame: localFrame,
    fps,
    config: { damping: 12, stiffness: 280, mass: 0.7 },
  });
  const leftScale = interpolate(prog, [0, 1], [1.04, 1.12]);
  const rightScale = interpolate(prog, [0, 1], [1.12, 1.04]);
  const leftSlide = interpolate(slam, [0, 1], [-140, 0]);
  const rightSlide = interpolate(slam, [0, 1], [140, 0]);
  const titleScale = interpolate(slam, [0, 1], [1.5, 1.0]);
  const { sx, sy } = computeImpactShake(localFrame, 9);

  const lPos = `${(versus.leftFocusX ?? 50).toFixed(1)}% ${(versus.leftFocusY ?? 28).toFixed(1)}%`;
  const rPos = `${(versus.rightFocusX ?? 50).toFixed(1)}% ${(versus.rightFocusY ?? 28).toFixed(1)}%`;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#05070C",
        transform: `translate3d(${sx.toFixed(1)}px, ${sy.toFixed(1)}px, 0)`,
      }}
    >
      <div
        style={{
          position: "absolute",
          left: 0,
          top: 0,
          width: "50%",
          height: "100%",
          overflow: "hidden",
          transform: `translateX(${leftSlide.toFixed(1)}px)`,
          borderRight: `6px solid ${primaryColor}`,
        }}
      >
        <div style={{ position: "absolute", left: 0, top: 0, width: "100%", height: versus.leftMediaType === "video" ? "112%" : "100%" }}>
          <MediaElement
            src={versus.leftImageSrc}
            mediaType={versus.leftMediaType || "image"}
            objectPosition={lPos}
            style={{ transform: `scale(${leftScale.toFixed(4)})` }}
          />
        </div>
        <div
          style={{
            position: "absolute",
            inset: 0,
            background: `linear-gradient(180deg, rgba(4,7,14,0.68) 0%, ${primaryColor}33 18%, rgba(0,0,0,0.08) 45%, rgba(0,0,0,0.4) 80%, ${primaryColor}55 100%)`,
          }}
        />
        <div style={{ position: "absolute", top: 270, left: 16, right: 16, textAlign: "center" }}>
          <span
            style={{
              display: "inline-block",
              backgroundColor: primaryColor,
              color: "#05070C",
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 38,
              fontWeight: 900,
              letterSpacing: 1.4,
              padding: "8px 18px",
              borderRadius: 10,
              border: "4px solid #000000",
              boxShadow: "0 8px 24px rgba(0,0,0,0.75)",
              textTransform: "uppercase",
            }}
          >
            {versus.leftLabel}
          </span>
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          right: 0,
          top: 0,
          width: "50%",
          height: "100%",
          overflow: "hidden",
          transform: `translateX(${rightSlide.toFixed(1)}px)`,
          borderLeft: `6px solid ${secondaryColor}`,
        }}
      >
        <div style={{ position: "absolute", left: 0, top: 0, width: "100%", height: versus.rightMediaType === "video" ? "112%" : "100%" }}>
          <MediaElement
            src={versus.rightImageSrc}
            mediaType={versus.rightMediaType || "image"}
            objectPosition={rPos}
            style={{ transform: `scale(${rightScale.toFixed(4)})` }}
          />
        </div>
        <div
          style={{
            position: "absolute",
            inset: 0,
            background: `linear-gradient(180deg, rgba(4,7,14,0.68) 0%, ${secondaryColor}44 18%, rgba(0,0,0,0.08) 45%, rgba(0,0,0,0.4) 80%, ${secondaryColor}66 100%)`,
          }}
        />
        <div style={{ position: "absolute", top: 270, left: 16, right: 16, textAlign: "center" }}>
          <span
            style={{
              display: "inline-block",
              backgroundColor: secondaryColor,
              color: "#FFFFFF",
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 38,
              fontWeight: 900,
              letterSpacing: 1.4,
              padding: "8px 18px",
              borderRadius: 10,
              border: "4px solid #000000",
              boxShadow: "0 8px 24px rgba(0,0,0,0.75)",
              textTransform: "uppercase",
            }}
          >
            {versus.rightLabel}
          </span>
        </div>
      </div>

      <div
        style={{
          position: "absolute",
          left: "50%",
          top: 0,
          bottom: 0,
          width: 10,
          transform: "translateX(-50%)",
          background: `linear-gradient(180deg, ${primaryColor}, #FFFFFF, ${secondaryColor})`,
          boxShadow: "0 0 28px rgba(0,0,0,0.95)",
        }}
      />

      <div
        style={{
          position: "absolute",
          left: 36,
          right: 36,
          top: "47%",
          transform: `translateY(-50%) scale(${titleScale.toFixed(4)}) rotate(-2.4deg)`,
          textAlign: "center",
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', 'Segoe UI', sans-serif",
            fontSize: 104,
            fontWeight: 900,
            lineHeight: 1.0,
            letterSpacing: 2,
            color: "#FACC15",
            textTransform: "uppercase",
            WebkitTextStroke: "8px #000000",
            paintOrder: "stroke fill",
            textShadow: "0 12px 0 #000000, 0 18px 42px rgba(0,0,0,0.95)",
          }}
        >
          {versus.question}
        </div>
      </div>
    </AbsoluteFill>
  );
};

/**
 * Renderiza cada Beat isolado dentro da sua própria <Sequence> para que `<OffthreadVideo>`
 * toque desde o frame 0 com máxima velocidade, transições limpas de 6 frames e setas animadas!
 */
const BeatSequenceView: React.FC<{
  beat: SportsBeatItem;
  isFirst: boolean;
  openingSplit?: SportsOpeningSplit;
  versusCard?: SportsVersusCard;
  headlineBanner: string;
  primaryColor: string;
  secondaryColor: string;
  accentColor: string;
  durFrames: number;
  isLast: boolean;
}> = ({
  beat,
  isFirst,
  openingSplit,
  versusCard,
  headlineBanner,
  primaryColor,
  secondaryColor,
  accentColor,
  durFrames,
  isLast,
}) => {
  const localF = useCurrentFrame(); // Relativo ao início desta Sequence!
  const { fps } = useVideoConfig();

  const isEntering = !isFirst && localF < TRANSITION_FRAMES;
  const isExiting = !isLast && localF >= durFrames;
  const enterProg = isEntering ? Easing.out(Easing.cubic)(localF / TRANSITION_FRAMES) : 1;
  const exitProg = isExiting
    ? Easing.out(Easing.cubic)((localF - durFrames) / TRANSITION_FRAMES)
    : 0;
  const enterPeak = isEntering ? Math.sin((localF / TRANSITION_FRAMES) * Math.PI) : 0;

  const tr: SportsTransitionType = beat.transition || "zoom_punch";

  let wrapTransform = "none";
  let wrapOpacity = 1;
  let wrapFilter = "none";
  let flashOp = 0;

  if (isEntering) {
    if (tr === "whip_left") {
      wrapTransform = `translate3d(${interpolate(enterProg, [0, 1], [1080, 0]).toFixed(1)}px, 0, 0) scale(${(1 + 0.04 * enterPeak).toFixed(4)})`;
      wrapFilter = enterPeak > 0.25 ? "url(#sports-motion-blur-x)" : "none";
    } else if (tr === "whip_right") {
      wrapTransform = `translate3d(${interpolate(enterProg, [0, 1], [-1080, 0]).toFixed(1)}px, 0, 0) scale(${(1 + 0.04 * enterPeak).toFixed(4)})`;
      wrapFilter = enterPeak > 0.25 ? "url(#sports-motion-blur-x)" : "none";
    } else if (tr === "zoom_punch") {
      const { sx, sy } = computeImpactShake(localF, 8);
      wrapTransform = `translate3d(${sx.toFixed(1)}px, ${sy.toFixed(1)}px, 0) scale(${interpolate(enterProg, [0, 1], [1.2, 1.0]).toFixed(4)})`;
      wrapOpacity = interpolate(enterProg, [0, 0.35, 1], [0.3, 1, 1]);
      if (enterPeak > 0.2) {
        wrapFilter = `blur(${(8 * enterPeak).toFixed(1)}px)`;
      }
      flashOp = 0.16 * enterPeak;
    } else {
      // flash_cut
      const { sx, sy } = computeImpactShake(localF, 6);
      wrapTransform = `translate3d(${sx.toFixed(1)}px, ${sy.toFixed(1)}px, 0) scale(${interpolate(enterProg, [0, 1], [1.12, 1.0]).toFixed(4)})`;
      flashOp = interpolate(localF, [0, 1, 4], [0.68, 0.45, 0], {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
      });
    }
  } else if (isExiting) {
    // Mantém visível por baixo enquanto o próximo beat entra por cima
    wrapOpacity = interpolate(exitProg, [0, 1], [1, 0.2]);
  }

  const isOpeningSplit = isFirst && Boolean(openingSplit);
  const isVersus = !isFirst && Boolean(versusCard) && beat.index === versusCard?.beatIndex;
  const isVideo = beat.mediaType === "video" && Boolean(beat.videoSrc);
  const focusX = Number.isFinite(beat.focusX) ? beat.focusX : 50;
  const focusY = Number.isFinite(beat.focusY) ? beat.focusY : 30;
  const objPos = `${focusX.toFixed(1)}% ${focusY.toFixed(1)}%`;

  // Movimento sutil contínuo para manter energia mesmo em vídeos estáveis
  const prog = Math.max(0, Math.min(1, localF / Math.max(1, durFrames)));
  const vidScale =
    beat.motionMode % 2 === 0
      ? interpolate(prog, [0, 1], [1.02, 1.09])
      : interpolate(prog, [0, 1], [1.09, 1.02]);

  const renderContent = () => {
    if (isOpeningSplit && openingSplit) {
      return (
        <OpeningSplitHookLayer
          split={openingSplit}
          headlineBanner={headlineBanner}
          primaryColor={primaryColor}
          secondaryColor={secondaryColor}
          localFrame={localF}
          durFrames={durFrames}
          fps={fps}
        />
      );
    }

    if (isVersus && versusCard) {
      return (
        <VersusSplitLayer
          versus={versusCard}
          primaryColor={primaryColor}
          secondaryColor={secondaryColor}
          localFrame={localF}
          durFrames={durFrames}
          fps={fps}
        />
      );
    }

    // PRIORIDADE 1: VÍDEO REAL EM TELA CHEIA 9:16 (100% da tela com <OffthreadVideo muted>)
    if (isVideo && beat.videoSrc) {
      const startOffsetFrames = Math.max(
        0,
        Math.min(54, Math.round((beat.videoStartOffsetSec || 0) * fps))
      );
      return (
        <AbsoluteFill style={{ overflow: "hidden", backgroundColor: "#05070C" }}>
          <OffthreadVideo
            src={resolveSrc(beat.videoSrc)}
            muted
            startFrom={startOffsetFrames > 0 ? startOffsetFrames : undefined}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              objectPosition: "50% 25%",
              transform: `scale(${vidScale.toFixed(4)})`,
              willChange: "transform",
            }}
          />
        </AbsoluteFill>
      );
    }

    // FALLBACK HÍBRIDO: foto 16:9 em `framed_cinema` ou foto vertical/altíssima res em `fullscreen_face`
    const imgSrc = resolveSrc(beat.imageSrc);
    if (beat.layoutMode === "framed_cinema") {
      const ar = beat.aspectRatio || 1.5;
      const cardHeightPx = ar >= 1.68 ? 840 : ar >= 1.45 ? 920 : 1000;
      const cardTopPx = Math.round((1360 - cardHeightPx) / 2) + 80;
      return (
        <AbsoluteFill style={{ overflow: "hidden", backgroundColor: "#05070C" }}>
          {imgSrc ? (
            <Img
              src={imgSrc}
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                objectFit: "cover",
                objectPosition: objPos,
                filter: "blur(26px) brightness(0.45)",
                transform: "scale(1.16)",
              }}
            />
          ) : null}
          <div
            style={{
              position: "absolute",
              left: "4%",
              width: "92%",
              top: cardTopPx,
              height: cardHeightPx,
              borderRadius: 24,
              overflow: "hidden",
              border: `3px solid ${primaryColor}CC`,
              boxShadow: `0 28px 72px rgba(0,0,0,0.88), 0 0 32px ${primaryColor}33`,
              backgroundColor: "#090D16",
            }}
          >
            {imgSrc ? (
              <Img
                src={imgSrc}
                style={{
                  width: "100%",
                  height: "100%",
                  objectFit: "cover",
                  objectPosition: objPos,
                  transform: `scale(${vidScale.toFixed(4)})`,
                }}
              />
            ) : null}
          </div>
        </AbsoluteFill>
      );
    }

    return (
      <AbsoluteFill style={{ overflow: "hidden", backgroundColor: "#05070C" }}>
        {imgSrc ? (
          <Img
            src={imgSrc}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              objectPosition: objPos,
              transform: `scale(${vidScale.toFixed(4)})`,
            }}
          />
        ) : null}
      </AbsoluteFill>
    );
  };

  return (
    <AbsoluteFill
      style={{
        transform: wrapTransform,
        opacity: wrapOpacity,
        filter: wrapFilter,
      }}
    >
      {renderContent()}

      {/* Seta SVG vermelha/amarela ou ??? animados quando definidos neste beat */}
      {beat.pointerOverlay && !isExiting ? (
        <PointerOverlayLayer
          pointer={
            isFirst && openingSplit
              ? {
                  ...beat.pointerOverlay,
                  target_side:
                    openingSplit.leftMediaType === "image"
                      ? "left"
                      : openingSplit.rightMediaType === "image"
                        ? "right"
                        : beat.pointerOverlay.target_side,
                }
              : beat.pointerOverlay
          }
          focusX={
            isFirst && openingSplit
              ? openingSplit.leftMediaType === "image"
                ? Math.round((openingSplit.leftFocusX ?? 50) * 0.5)
                : openingSplit.rightMediaType === "image"
                  ? Math.round(50 + (openingSplit.rightFocusX ?? 50) * 0.5)
                  : focusX
              : focusX
          }
          focusY={
            isFirst && openingSplit
              ? openingSplit.leftMediaType === "image"
                ? openingSplit.leftFocusY ?? 30
                : openingSplit.rightMediaType === "image"
                  ? openingSplit.rightFocusY ?? 30
                  : focusY
              : focusY
          }
          localFrame={localF}
          fps={fps}
        />
      ) : null}

      {/* Gráfico dinâmico limpo Dark/Celeste (`stat_badge` / `list_marker`) no terço superior */}
      {beat.visualCallout && !isOpeningSplit && !isVersus && !beat.pointerOverlay && !isExiting ? (
        <VisualCalloutLayer
          callout={beat.visualCallout}
          localFrame={localF}
          durFrames={durFrames}
          fps={fps}
        />
      ) : null}

      {/* Flash sutil em flash_cut / zoom_punch */}
      {flashOp > 0.01 ? (
        <AbsoluteFill
          style={{
            backgroundColor: tr === "flash_cut" ? "#FFFFFF" : accentColor,
            opacity: flashOp,
            pointerEvents: "none",
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};

export const SportsViral65s: React.FC<SportsViral65sProps> = ({
  badgeText,
  headlineBanner,
  primaryColor = "#FACC15",
  secondaryColor = "#0A2463",
  accentColor = "#FACC15",
  beats = [],
  openingSplit,
  versusCard,
  words = [],
  narrationAudioSrc,
  musicAudioSrc,
  musicVolume = 0.1,
  sfx = {},
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const livePulse = 0.45 + 0.55 * (0.5 + 0.5 * Math.sin(frame * 0.28));
  const progressPct = Math.min(100, (frame / Math.max(1, durationInFrames)) * 100);

  return (
    <AbsoluteFill style={{ backgroundColor: "#05070C", overflow: "hidden" }}>
      {/* Filtro SVG de Motion Blur Direcional Horizontal para transições whip */}
      <svg width="0" height="0" style={{ position: "absolute" }}>
        <defs>
          <filter id="sports-motion-blur-x">
            <feGaussianBlur in="SourceGraphic" stdDeviation="24 0" />
          </filter>
        </defs>
      </svg>

      {/* Sequências de Beats em Vídeo Real Tela Cheia 9:16 (com sobreposição de 6 frames nas transições) */}
      {beats.map((b, idx) => {
        const startF = Math.max(0, Math.round(b.startSec * fps));
        const endF =
          idx === beats.length - 1
            ? durationInFrames
            : Math.max(startF + 15, Math.round(b.endSec * fps));
        const durF = Math.max(15, endF - startF);
        const seqDur = idx === beats.length - 1 ? durF : durF + TRANSITION_FRAMES;

        return (
          <Sequence key={`beat-${b.index}-${startF}`} from={startF} durationInFrames={seqDur}>
            <BeatSequenceView
              beat={b}
              isFirst={idx === 0}
              openingSplit={openingSplit}
              versusCard={versusCard}
              headlineBanner={headlineBanner}
              primaryColor={primaryColor}
              secondaryColor={secondaryColor}
              accentColor={accentColor}
              durFrames={durF}
              isLast={idx === beats.length - 1}
            />
          </Sequence>
        );
      })}

      {/* Vinheta esportiva limpa (garante legibilidade máxima das legendas e badge sem escurecer o centro) */}
      <AbsoluteFill
        style={{
          pointerEvents: "none",
          background:
            "linear-gradient(180deg, rgba(4,7,14,0.62) 0%, rgba(4,7,14,0.06) 15%, rgba(4,7,14,0.0) 64%, rgba(4,7,14,0.62) 86%, rgba(4,7,14,0.86) 100%)",
        }}
      />

      {/* Barra de progresso fina no topo */}
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          height: 8,
          backgroundColor: "rgba(0,0,0,0.45)",
        }}
      >
        <div
          style={{
            width: `${progressPct.toFixed(2)}%`,
            height: "100%",
            background: `linear-gradient(90deg, ${primaryColor}, #EF4444)`,
            boxShadow: `0 0 12px ${primaryColor}`,
          }}
        />
      </div>

      {/* Badge de Plantão Limpo no Topo */}
      <div
        style={{
          position: "absolute",
          top: 76,
          left: 0,
          right: 0,
          display: "flex",
          justifyContent: "center",
          pointerEvents: "none",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 14,
            backgroundColor: "rgba(8, 12, 22, 0.86)",
            border: `2px solid ${primaryColor}CC`,
            borderRadius: 999,
            padding: "9px 26px",
            boxShadow: "0 10px 26px rgba(0,0,0,0.65)",
          }}
        >
          <div
            style={{
              width: 14,
              height: 14,
              borderRadius: "50%",
              backgroundColor: "#EF4444",
              opacity: livePulse,
              boxShadow: "0 0 14px #EF4444, 0 0 4px #FFFFFF",
            }}
          />
          <span
            style={{
              fontFamily: "'Segoe UI', 'Arial Black', Impact, sans-serif",
              fontSize: 26,
              fontWeight: 900,
              letterSpacing: 2.1,
              color: "#F8FAFC",
              textTransform: "uppercase",
            }}
          >
            {badgeText}
          </span>
        </div>
      </div>

      {/* Legendas Cinéticas (brancas caixa alta + borda preta espessa + palavra ativa amarela • faster-whisper) */}
      <KineticCaptions
        words={words}
        accentColor={accentColor}
        yPercent={76}
        maxWordsPerGroup={3}
      />

      {/* ÁUDIO 1: Narração Principal ÚNICA (100% mesmo timbre) */}
      {narrationAudioSrc ? (
        <Audio src={resolveSrc(narrationAudioSrc)} volume={1.0} />
      ) : null}

      {/* ÁUDIO 2: Trilha Tensa Esportiva (~10%) */}
      {musicAudioSrc ? (
        <Audio src={resolveSrc(musicAudioSrc)} volume={musicVolume} loop />
      ) : null}

      {/* ÁUDIO 3: SFX Sincronizados em cada corte (whoosh / bass_impact / camera_shutter) + POP nas setas */}
      {beats.map((b, idx) => {
        const cutFrame = Math.max(0, Math.round(b.startSec * fps));
        const isVersus = versusCard && b.index === versusCard.beatIndex;
        let sfxKey = "whoosh";
        let vol = 0.30;
        if (idx === 0 || isVersus || b.transition === "zoom_punch") {
          sfxKey = "bass_impact";
          vol = isVersus ? 0.44 : 0.36;
        } else if (b.transition === "flash_cut") {
          sfxKey = "camera_shutter";
          vol = 0.32;
        }
        const sfxRel = sfx[sfxKey] || sfx.whoosh;
        const popRel = b.pointerOverlay ? sfx.pop : undefined;
        // Micro-SFX sutil (-18 dB a -22 dB abaixo da voz, volume ~0.09–0.11) em callouts e viradas de bloco
        const hasCallout = Boolean(b.visualCallout) && !b.pointerOverlay;
        const isClosingTurn = idx === beats.length - 1 && !b.pointerOverlay;
        const microSfxRel = hasCallout
          ? b.visualCallout?.type === "list_marker"
            ? sfx.whoosh || sfx.pop
            : sfx.pop || sfx.whoosh
          : isClosingTurn
            ? sfx.pop || sfx.whoosh
            : undefined;
        const microSfxVol = b.visualCallout?.type === "list_marker" ? 0.09 : 0.11;
        const offsetFrame = Math.max(0, sfxKey === "whoosh" ? cutFrame - 2 : cutFrame);
        return (
          <React.Fragment key={`sfx-grp-${b.index}-${cutFrame}`}>
            {sfxRel ? (
              <Sequence from={offsetFrame} durationInFrames={Math.round(fps * 0.55)}>
                <Audio src={resolveSrc(sfxRel)} volume={vol} />
              </Sequence>
            ) : null}
            {popRel ? (
              <Sequence from={cutFrame + 3} durationInFrames={Math.round(fps * 0.35)}>
                <Audio src={resolveSrc(popRel)} volume={0.42} />
              </Sequence>
            ) : null}
            {microSfxRel ? (
              <Sequence from={cutFrame + 2} durationInFrames={Math.round(fps * 0.24)}>
                <Audio src={resolveSrc(microSfxRel)} volume={microSfxVol} />
              </Sequence>
            ) : null}
          </React.Fragment>
        );
      })}
    </AbsoluteFill>
  );
};
