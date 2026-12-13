import React from "react";
import { Img, spring, staticFile, useCurrentFrame, useVideoConfig } from "remotion";

interface Props {
  channelName: string;
  channelHandle: string;
  logoSrc?: string;
  accentColor: string;
  hookTitle?: string;
  hookDurationSec?: number;
}

export const ChannelHeader: React.FC<Props> = ({
  channelName,
  channelHandle,
  logoSrc,
  accentColor,
  hookTitle,
  hookDurationSec = 4.2,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const nowSec = frame / fps;

  const pillIn = spring({
    frame,
    fps,
    config: { damping: 16, stiffness: 180 },
  });

  const hookVisible = Boolean(hookTitle && nowSec <= hookDurationSec);
  const hookSpring = spring({
    frame: Math.max(0, frame - 2),
    fps,
    config: { damping: 13, stiffness: 220 },
  });
  const hookFadeOut =
    hookTitle && nowSec > hookDurationSec - 0.35
      ? Math.max(0, (hookDurationSec - nowSec) / 0.35)
      : 1;

  return (
    <div
      style={{
        position: "absolute",
        top: 66,
        left: 42,
        right: 42,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        gap: 18,
        pointerEvents: "none",
      }}
    >
      {/* Brand identity pill */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 14,
          padding: "10px 24px 10px 12px",
          borderRadius: 999,
          background: "rgba(10, 14, 24, 0.84)",
          border: `2px solid ${accentColor}AA`,
          boxShadow: `0 10px 30px rgba(0,0,0,0.55), 0 0 20px ${accentColor}33`,
          transform: `translateY(${(1 - pillIn) * -30}px)`,
          opacity: pillIn,
        }}
      >
        {logoSrc ? (
          <Img
            src={logoSrc.startsWith("http") ? logoSrc : staticFile(logoSrc)}
            style={{ width: 58, height: 58, borderRadius: "50%", objectFit: "cover" }}
          />
        ) : (
          <div
            style={{
              width: 54,
              height: 54,
              borderRadius: "50%",
              background: accentColor,
            }}
          />
        )}
        <div style={{ display: "flex", flexDirection: "column" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span
              style={{
                fontFamily: "'Segoe UI', Arial, sans-serif",
                fontWeight: 900,
                fontSize: 28,
                color: "#FFFFFF",
                letterSpacing: 0.4,
              }}
            >
              {channelName}
            </span>
            <span
              style={{
                display: "inline-flex",
                width: 24,
                height: 24,
                borderRadius: "50%",
                background: "#1D9BF0",
                color: "#FFF",
                fontSize: 15,
                fontWeight: 900,
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              ✓
            </span>
          </div>
          <span
            style={{
              fontFamily: "'Segoe UI', Arial, sans-serif",
              fontSize: 20,
              fontWeight: 700,
              color: accentColor,
            }}
          >
            {channelHandle}
          </span>
        </div>
      </div>

      {/* Punchy Hook Banner */}
      {hookVisible && hookTitle && (
        <div
          style={{
            maxWidth: 960,
            padding: "16px 32px",
            borderRadius: 22,
            background: `linear-gradient(135deg, ${accentColor} 0%, #111827 160%)`,
            border: "3px solid rgba(255,255,255,0.85)",
            boxShadow: `0 16px 40px rgba(0,0,0,0.65), 0 0 32px ${accentColor}66`,
            transform: `scale(${0.82 + 0.18 * hookSpring})`,
            opacity: hookSpring * hookFadeOut,
            textAlign: "center",
          }}
        >
          <span
            style={{
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: 52,
              fontWeight: 900,
              color: "#FFFFFF",
              textTransform: "uppercase",
              letterSpacing: 1.2,
              WebkitTextStroke: "2px #000000",
              paintOrder: "stroke fill",
              textShadow: "0 4px 12px rgba(0,0,0,0.85)",
              lineHeight: 1.1,
            }}
          >
            {hookTitle}
          </span>
        </div>
      )}
    </div>
  );
};
