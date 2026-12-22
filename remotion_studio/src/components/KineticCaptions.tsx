import React from "react";
import { spring, useCurrentFrame, useVideoConfig } from "remotion";
import { WordCue } from "../types";

interface Props {
  words: WordCue[];
  accentColor: string;
  yPercent?: number;
  maxWordsPerGroup?: number;
}

interface WordGroup {
  words: WordCue[];
  start: number;
  end: number;
}

function groupWords(words: WordCue[], maxPerGroup: number): WordGroup[] {
  const groups: WordGroup[] = [];
  let cur: WordCue[] = [];
  let chars = 0;

  for (let i = 0; i < words.length; i++) {
    const w = words[i];
    const prev = cur.length > 0 ? cur[cur.length - 1] : null;
    const gap = prev ? w.start - prev.end : 0;
    const nextChars = chars + w.text.length + (cur.length > 0 ? 1 : 0);

    if (cur.length > 0 && (cur.length >= maxPerGroup || nextChars > 22 || gap > 0.42)) {
      groups.push({ words: cur, start: cur[0].start, end: cur[cur.length - 1].end });
      cur = [];
      chars = 0;
    }
    cur.push(w);
    chars += w.text.length + (cur.length > 1 ? 1 : 0);

    if (/[.!?]$/.test(w.text) && cur.length >= 2) {
      groups.push({ words: cur, start: cur[0].start, end: cur[cur.length - 1].end });
      cur = [];
      chars = 0;
    }
  }
  if (cur.length > 0) {
    groups.push({ words: cur, start: cur[0].start, end: cur[cur.length - 1].end });
  }
  return groups;
}

export const KineticCaptions: React.FC<Props> = ({
  words,
  accentColor,
  yPercent = 76,
  maxWordsPerGroup = 3,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const nowSec = frame / fps;

  const groups = React.useMemo(() => groupWords(words || [], maxWordsPerGroup), [words, maxWordsPerGroup]);
  const activeGroup = groups.find((g) => nowSec >= g.start - 0.04 && nowSec <= g.end + 0.12);
  if (!activeGroup) return null;

  const groupEnterFrame = Math.max(0, Math.floor(activeGroup.start * fps));
  const pop = spring({
    frame: frame - groupEnterFrame,
    fps,
    config: { damping: 14, stiffness: 260, mass: 0.6 },
  });

  return (
    <div
      style={{
        position: "absolute",
        left: 56,
        right: 56,
        top: `${yPercent}%`,
        transform: `translateY(-50%) scale(${0.94 + 0.06 * pop})`,
        display: "flex",
        justifyContent: "center",
        alignItems: "center",
        flexWrap: "wrap",
        columnGap: 28,
        rowGap: 14,
        pointerEvents: "none",
      }}
    >
      {activeGroup.words.map((w, idx) => {
        const isCurrent = nowSec >= w.start - 0.02 && nowSec <= w.end + 0.04;
        const wFrame = Math.max(0, Math.floor(w.start * fps));
        const wPop = isCurrent
          ? spring({
              frame: frame - wFrame,
              fps,
              config: { damping: 14, stiffness: 300, mass: 0.5 },
            })
          : 0;

        return (
          <span
            key={`${w.start}-${idx}`}
            style={{
              fontFamily: "Impact, 'Arial Black', 'Segoe UI', sans-serif",
              fontSize: 68,
              fontWeight: 900,
              letterSpacing: 1.5,
              padding: "0 8px",
              textTransform: "uppercase",
              color: isCurrent ? accentColor : "#FFFFFF",
              transform: `scale(${1 + 0.08 * wPop})`,
              display: "inline-block",
              WebkitTextStroke: "4px #000000",
              paintOrder: "stroke fill",
              textShadow: isCurrent
                ? `0 6px 24px ${accentColor}99, 0 6px 0 #000000`
                : "0 6px 14px rgba(0,0,0,0.92), 0 4px 0 #000000",
              lineHeight: 1.08,
            }}
          >
            {w.text}
          </span>
        );
      })}
    </div>
  );
};
