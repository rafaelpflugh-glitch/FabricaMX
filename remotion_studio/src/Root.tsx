import React from "react";
import { Composition } from "remotion";
import { ViralShortPro } from "./compositions/ViralShortPro";
import { TcgPackOpening } from "./compositions/TcgPackOpening";
import { ViralQuizFast } from "./compositions/ViralQuizFast";
import { ClayExplainer3D } from "./compositions/ClayExplainer3D";
import { ClayExplainer3DProps, TcgPackOpeningProps, ViralQuizFastProps, ViralShortProProps } from "./types";

const DEFAULT_SHORT_PROPS: ViralShortProProps = {
  channelName: "Vice Radar",
  channelHandle: "@viceradar",
  accentColor: "#FF2ED1",
  hookTitle: "SEGREDOS INSANOS DE GTA 6",
  durationSec: 10,
  fps: 60,
  layout: "framed_1x1",
  segments: [],
  words: [],
};

const DEFAULT_TCG_PROPS: TcgPackOpeningProps = {
  channelName: "Vice Radar TCG",
  channelHandle: "@viceradar",
  accentColor: "#F59E0B",
  packTitle: "BOOSTER PACK POKÉMON",
  packCost: 45,
  currencySymbol: "R$",
  cards: [],
  secondsPerCard: 3.4,
};

const DEFAULT_QUIZ_PROPS: ViralQuizFastProps = {
  channelName: "Vice Radar",
  channelHandle: "@viceradar",
  accentColor: "#22D3EE",
  questionTop: "QUAL DESSES VOCÊ ESCOLHE?",
  options: [],
  durationSec: 12,
};

const DEFAULT_CLAY3D_PROPS: ClayExplainer3DProps = {
  channelName: "ClayMind",
  channelHandle: "@claymindhq",
  accentColor: "#4ADE80",
  hookTitle: "WHY 90% STAY BROKE",
  durationSec: 15,
  fps: 30,
  aspectRatio: "9:16",
  scenes: [],
  words: [],
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="ViralShortPro"
        component={ViralShortPro}
        width={1080}
        height={1920}
        fps={60}
        durationInFrames={600}
        defaultProps={DEFAULT_SHORT_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as ViralShortProProps;
          const fps = p.fps || 60;
          const dur = Math.max(3, p.durationSec || 10);
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
            width: 1080,
            height: 1920,
          };
        }}
      />

      <Composition
        id="TcgPackOpening"
        component={TcgPackOpening}
        width={1080}
        height={1920}
        fps={60}
        durationInFrames={900}
        defaultProps={DEFAULT_TCG_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as TcgPackOpeningProps;
          const fps = 60;
          if (p.totalDurationSec && p.totalDurationSec > 3) {
            return {
              fps,
              durationInFrames: Math.round(p.totalDurationSec * fps),
              width: 1080,
              height: 1920,
            };
          }
          const secPerCard = p.secondsPerCard || 3.4;
          const introS = p.introDurationSec || 2.6;
          const totalSec = introS + Math.max(1, (p.cards || []).length) * secPerCard + 1.2;
          return {
            fps,
            durationInFrames: Math.round(totalSec * fps),
            width: 1080,
            height: 1920,
          };
        }}
      />

      <Composition
        id="ViralQuizFast"
        component={ViralQuizFast}
        width={1080}
        height={1920}
        fps={60}
        durationInFrames={720}
        defaultProps={DEFAULT_QUIZ_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as ViralQuizFastProps;
          const fps = 60;
          const dur = Math.max(6, p.durationSec || 12);
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
            width: 1080,
            height: 1920,
          };
        }}
      />

      <Composition
        id="ClayExplainer3D"
        component={ClayExplainer3D}
        width={1080}
        height={1920}
        fps={30}
        durationInFrames={450}
        defaultProps={DEFAULT_CLAY3D_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as ClayExplainer3DProps;
          const fps = p.fps || 30;
          const dur = Math.max(5, p.durationSec || 15);
          const isWide = p.aspectRatio === "16:9";
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
            width: isWide ? 1920 : 1080,
            height: isWide ? 1080 : 1920,
          };
        }}
      />
    </>
  );
};
