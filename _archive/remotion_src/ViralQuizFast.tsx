import React from "react";
import {
  AbsoluteFill,
  Audio,
  Img,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { ChannelHeader } from "../components/ChannelHeader";
import { ViralQuizFastProps } from "../types";

const resolveSrc = (s: string) => (s.startsWith("http") ? s : staticFile(s));

export const ViralQuizFast: React.FC<ViralQuizFastProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const nowSec = frame / fps;
  const revealAt = props.revealAtSec ?? Math.max(4, props.durationSec - 2.5);
  const revealed = nowSec >= revealAt;

  const timerProgress = interpolate(nowSec, [0.5, revealAt], [1, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const options = (props.options || []).slice(0, 4);

  return (
    <AbsoluteFill
      style={{
        background: "radial-gradient(circle at 50% 20%, #1E293B 0%, #060912 75%)",
      }}
    >
      <ChannelHeader
        channelName={props.channelName}
        channelHandle={props.channelHandle}
        logoSrc={props.logoSrc}
        accentColor={props.accentColor}
      />

      {/* Question Headline */}
      <div
        style={{
          position: "absolute",
          top: 205,
          left: 48,
          right: 48,
          textAlign: "center",
        }}
      >
        <div
          style={{
            fontFamily: "Impact, 'Arial Black', sans-serif",
            fontSize: 66,
            color: "#FFFFFF",
            textTransform: "uppercase",
            lineHeight: 1.08,
            WebkitTextStroke: "3px #000000",
            paintOrder: "stroke fill",
            textShadow: `0 8px 30px ${props.accentColor}77`,
          }}
        >
          {props.questionTop}
        </div>
        {props.subtitle && (
          <div
            style={{
              marginTop: 10,
              fontFamily: "'Segoe UI', sans-serif",
              fontSize: 28,
              fontWeight: 700,
              color: "#CBD5E1",
            }}
          >
            {props.subtitle}
          </div>
        )}
      </div>

      {/* Countdown Progress Bar */}
      <div
        style={{
          position: "absolute",
          top: 390,
          left: 80,
          right: 80,
          height: 18,
          borderRadius: 999,
          background: "rgba(255,255,255,0.14)",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            width: `${timerProgress * 100}%`,
            height: "100%",
            background: `linear-gradient(90deg, ${props.accentColor}, #FACC15)`,
            borderRadius: 999,
          }}
        />
      </div>

      {/* 2x2 Option Grid */}
      <div
        style={{
          position: "absolute",
          top: 445,
          left: 54,
          right: 54,
          display: "grid",
          gridTemplateColumns: "1fr 1fr",
          gap: 28,
        }}
      >
        {options.map((opt, idx) => {
          const delay = Math.round(fps * (0.25 + idx * 0.22));
          const pop = spring({
            frame: Math.max(0, frame - delay),
            fps,
            config: { damping: 13, stiffness: 220 },
          });
          const highlightCorrect = revealed && opt.isCorrect;
          const dimWrong = revealed && !opt.isCorrect && options.some((o) => o.isCorrect);

          return (
            <div
              key={idx}
              style={{
                borderRadius: 28,
                overflow: "hidden",
                background: "#0F172A",
                border: highlightCorrect
                  ? "6px solid #22C55E"
                  : `3px solid ${props.accentColor}77`,
                boxShadow: highlightCorrect
                  ? "0 0 42px rgba(34,197,94,0.75)"
                  : "0 16px 36px rgba(0,0,0,0.65)",
                transform: `scale(${(0.84 + 0.16 * pop) * (highlightCorrect ? 1.04 : 1)})`,
                opacity: pop * (dimWrong ? 0.42 : 1),
              }}
            >
              <div style={{ position: "relative", height: 430 }}>
                <Img
                  src={resolveSrc(opt.imageSrc)}
                  style={{ width: "100%", height: "100%", objectFit: "cover" }}
                />
                <div
                  style={{
                    position: "absolute",
                    top: 16,
                    left: 16,
                    width: 60,
                    height: 60,
                    borderRadius: "50%",
                    background: highlightCorrect ? "#22C55E" : props.accentColor,
                    color: "#090D18",
                    fontFamily: "Impact, sans-serif",
                    fontSize: 36,
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                    border: "3px solid #FFFFFF",
                  }}
                >
                  {opt.label}
                </div>
              </div>
              <div
                style={{
                  padding: "16px 14px",
                  textAlign: "center",
                  fontFamily: "Impact, sans-serif",
                  fontSize: 34,
                  color: "#FFFFFF",
                  textTransform: "uppercase",
                  letterSpacing: 0.6,
                }}
              >
                {opt.title}
              </div>
            </div>
          );
        })}
      </div>

      {/* Bottom Engagement CTA */}
      <div
        style={{
          position: "absolute",
          bottom: 110,
          left: 54,
          right: 54,
          textAlign: "center",
          fontFamily: "Impact, sans-serif",
          fontSize: 44,
          color: "#FACC15",
          textTransform: "uppercase",
          WebkitTextStroke: "2px #000000",
          paintOrder: "stroke fill",
          opacity: interpolate(frame, [0, Math.min(20, durationInFrames)], [0, 1]),
        }}
      >
        {props.ctaBottom || "COMENTA A SUA ESCOLHA AGORA! 👇"}
      </div>

      {props.musicAudioSrc && <Audio src={resolveSrc(props.musicAudioSrc)} volume={0.28} loop />}
    </AbsoluteFill>
  );
};
