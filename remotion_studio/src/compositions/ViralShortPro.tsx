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
import { KineticCaptions } from "../components/KineticCaptions";
import { CalloutAnnotation, VideoSegment, ViralShortProProps } from "../types";

const resolveSrc = (s: string) => (s.startsWith("http") ? s : staticFile(s));

const SegmentLayer: React.FC<{
  seg: VideoSegment;
  layout: "framed_1x1" | "fullscreen";
  accentColor: string;
}> = ({ seg, layout, accentColor }) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const isImage = /\.(jpg|jpeg|png|webp)$/i.test(seg.src);
  const startFromFrames = Math.max(0, Math.round((seg.startFromSec || 0) * fps));
  const zoomEnd = seg.zoom || 1.05;
  const scale = interpolate(frame, [0, Math.max(1, durationInFrames)], [1.0, zoomEnd], {
    extrapolateRight: "clamp",
  });
  const mediaSrc = resolveSrc(seg.src);

  if (layout === "fullscreen") {
    return (
      <AbsoluteFill style={{ overflow: "hidden", backgroundColor: "#05070D" }}>
        {isImage ? (
          <Img
            src={mediaSrc}
            style={{ width: "100%", height: "100%", objectFit: "cover", transform: `scale(${scale})` }}
          />
        ) : (
          <OffthreadVideo
            src={mediaSrc}
            startFrom={startFromFrames}
            muted={!seg.keepAudio}
            volume={seg.volume ?? 1}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              transform: `scale(${scale})`,
              filter: "contrast(1.06) saturate(1.12)",
            }}
          />
        )}
        <AbsoluteFill
          style={{
            background:
              "linear-gradient(180deg, rgba(0,0,0,0.58) 0%, rgba(0,0,0,0.08) 28%, rgba(0,0,0,0.08) 65%, rgba(0,0,0,0.72) 100%)",
          }}
        />
      </AbsoluteFill>
    );
  }

  // Clean 1080x1080 HD square viewport centered over darkened blurred atmospheric background (zero excessive zoom!)
  return (
    <AbsoluteFill style={{ backgroundColor: "#070B14", overflow: "hidden" }}>
      {/* Blurred atmospheric background */}
      <AbsoluteFill style={{ filter: "blur(26px) brightness(0.45) saturate(1.25)", transform: "scale(1.15)" }}>
        {isImage ? (
          <Img src={mediaSrc} style={{ width: "100%", height: "100%", objectFit: "cover" }} />
        ) : (
          <OffthreadVideo src={mediaSrc} startFrom={startFromFrames} muted style={{ width: "100%", height: "100%", objectFit: "cover" }} />
        )}
      </AbsoluteFill>

      {/* Crisp native 1:1 HD viewport (y=360..1440) */}
      <div
        style={{
          position: "absolute",
          top: 360,
          left: 0,
          width: 1080,
          height: 1080,
          overflow: "hidden",
          borderTop: `3px solid ${accentColor}99`,
          borderBottom: `3px solid ${accentColor}99`,
          boxShadow: "0 20px 60px rgba(0,0,0,0.75)",
        }}
      >
        {isImage ? (
          <Img
            src={mediaSrc}
            style={{ width: "100%", height: "100%", objectFit: "cover", transform: `scale(${scale})` }}
          />
        ) : (
          <OffthreadVideo
            src={mediaSrc}
            startFrom={startFromFrames}
            muted={!seg.keepAudio}
            volume={seg.volume ?? 1}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "cover",
              transform: `scale(${scale})`,
              filter: "contrast(1.06) saturate(1.10)",
            }}
          />
        )}
      </div>
    </AbsoluteFill>
  );
};

const AnnotationCard: React.FC<{ item: CalloutAnnotation; accentColor: string }> = ({
  item,
  accentColor,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const pop = spring({ frame, fps, config: { damping: 14, stiffness: 240 } });
  const col = item.color || accentColor;

  return (
    <div
      style={{
        position: "absolute",
        top: 392,
        left: 44,
        right: 44,
        display: "flex",
        justifyContent: "center",
        transform: `translateY(${(1 - pop) * -28}px) scale(${0.9 + 0.1 * pop})`,
        opacity: pop,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 14,
          padding: "12px 24px",
          borderRadius: 18,
          background: "rgba(9, 13, 24, 0.88)",
          border: `2px solid ${col}`,
          boxShadow: `0 12px 30px rgba(0,0,0,0.65), 0 0 22px ${col}44`,
        }}
      >
        <span
          style={{
            padding: "5px 12px",
            borderRadius: 10,
            background: col,
            color: "#0A0E18",
            fontFamily: "Impact, sans-serif",
            fontSize: 26,
            fontWeight: 900,
            textTransform: "uppercase",
          }}
        >
          {item.badge}
        </span>
        <span
          style={{
            fontFamily: "'Segoe UI', Arial, sans-serif",
            fontSize: 28,
            fontWeight: 800,
            color: "#FFFFFF",
          }}
        >
          {item.text}
        </span>
      </div>
    </div>
  );
};

export const ViralShortPro: React.FC<ViralShortProProps> = (props) => {
  const { fps } = useVideoConfig();
  const layout = props.layout || "framed_1x1";

  let cursorFrame = 0;
  const timedSegments = (props.segments || []).map((seg) => {
    const startFrame = cursorFrame;
    const durFrames = Math.max(15, Math.round(seg.durationSec * fps));
    cursorFrame += durFrames;
    return { seg, startFrame, durFrames };
  });

  return (
    <AbsoluteFill style={{ backgroundColor: "#060912" }}>
      {/* Video / Image clips timeline */}
      {timedSegments.map(({ seg, startFrame, durFrames }, idx) => (
        <Sequence key={idx} from={startFrame} durationInFrames={durFrames}>
          <SegmentLayer seg={seg} layout={layout} accentColor={props.accentColor} />
          {idx > 0 && props.sfxWhooshSrc && (
            <Audio src={resolveSrc(props.sfxWhooshSrc)} volume={0.35} />
          )}
        </Sequence>
      ))}

      {/* Educational / Technical Callout Annotations (MusiciangoodsTV / GTA6 Detail style) */}
      {(props.annotations || []).map((ann, idx) => {
        const from = Math.max(0, Math.round(ann.startSec * fps));
        const dur = Math.max(15, Math.round((ann.endSec - ann.startSec) * fps));
        return (
          <Sequence key={`ann-${idx}`} from={from} durationInFrames={dur}>
            <AnnotationCard item={ann} accentColor={props.accentColor} />
          </Sequence>
        );
      })}

      {/* Optional corner virtual presenter / avatar */}
      {props.avatarSrc && (
        <div
          style={{
            position: "absolute",
            right: 26,
            bottom: 330,
            width: 260,
            height: 260,
            borderRadius: "50%",
            overflow: "hidden",
            border: `5px solid ${props.accentColor}`,
            boxShadow: `0 12px 36px rgba(0,0,0,0.7), 0 0 24px ${props.accentColor}55`,
          }}
        >
          {/\.(mp4|webm|mov)$/i.test(props.avatarSrc) ? (
            <OffthreadVideo
              src={resolveSrc(props.avatarSrc)}
              muted
              style={{ width: "100%", height: "100%", objectFit: "cover" }}
            />
          ) : (
            <Img
              src={resolveSrc(props.avatarSrc)}
              style={{ width: "100%", height: "100%", objectFit: "cover" }}
            />
          )}
        </div>
      )}

      {/* Channel Header + Pop-in Hook Banner */}
      <ChannelHeader
        channelName={props.channelName}
        channelHandle={props.channelHandle}
        logoSrc={props.logoSrc}
        accentColor={props.accentColor}
        hookTitle={props.hookTitle}
        hookDurationSec={props.hookDurationSec ?? 4.2}
      />

      {/* Spring-animated Kinetic Word-by-Word Captions */}
      <KineticCaptions
        words={props.words || []}
        accentColor={props.accentColor}
        yPercent={props.captionYPercent ?? 78}
      />

      {/* Narration + Background Music */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.16} loop />
      )}
    </AbsoluteFill>
  );
};
