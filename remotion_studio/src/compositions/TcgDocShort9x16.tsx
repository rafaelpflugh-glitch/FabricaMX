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
import { DocSceneItem, TcgDocProps } from "../types";

const GOLD = "#F5C451";
const EMERALD = "#22C55E";

const resolveSrc = (src?: string): string => {
  if (!src) return "";
  if (src.startsWith("http://") || src.startsWith("https://") || src.startsWith("data:")) return src;
  return staticFile(src.replace(/^\/+/, ""));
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

  return (
    <AbsoluteFill
      style={{
        background: "radial-gradient(circle at 50% 34%, rgba(245,196,81,0.16) 0%, #0B101D 52%, #06080E 100%)",
      }}
    >
      <div
        style={{
          position: "absolute",
          inset: 0,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          justifyContent: "center",
          padding: "210px 70px 420px 70px",
          gap: 32,
          opacity: enter,
        }}
      >
        {scene.cardSrc && (
          <div style={{ perspective: 1000 }}>
            <div
              style={{
                width: 470,
                borderRadius: 24,
                overflow: "hidden",
                transform: `translateY(${floatY}px) rotateY(${rotY}deg) scale(${0.9 + 0.1 * enter})`,
                boxShadow: `0 28px 75px rgba(0,0,0,0.88), 0 0 46px ${GOLD}30`,
                border: `2.5px solid ${GOLD}66`,
              }}
            >
              <Img src={resolveSrc(scene.cardSrc)} style={{ width: "100%", display: "block" }} />
            </div>
          </div>
        )}

        {scene.priceBadge && (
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
            }}
          >
            {scene.priceBadge}
          </div>
        )}
      </div>
    </AbsoluteFill>
  );
};

export const TcgDocShort9x16: React.FC<TcgDocProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const scenes = props.scenes || [];
  const timeSec = frame / fps;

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

      {/* Top Bold Documentary Hook Banner */}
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

      {/* Kinetic Word-by-Word Captions */}
      <KineticCaptions words={props.words || []} accentColor={GOLD} yPercent={77} />

      {/* Audio */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.11} loop />
      )}
    </AbsoluteFill>
  );
};
