import React from "react";
import { Composition } from "remotion";
import { SportsViral65s } from "./compositions/SportsViral65s";
import { TcgDoc16x9 } from "./compositions/TcgDoc16x9";
import { TcgDocShort9x16 } from "./compositions/TcgDocShort9x16";
import { SportsViral65sProps, TcgDocProps } from "./types";

const DEFAULT_DOC_PROPS: TcgDocProps = {
  title: "The $3.5M Fake Pokémon Box Scam",
  channelName: "Vault Ledger",
  channelHandle: "@vaultledger",
  durationSec: 60,
  fps: 30,
  scenes: [],
  words: [],
};

const DEFAULT_SPORTS_PROPS: SportsViral65sProps = {
  badgeText: "ÚLTIMA HORA • LIGA MX",
  headlineBanner: "¿TRAICIÓN EN COAPA?",
  primaryColor: "#FACC15",
  secondaryColor: "#0A2463",
  accentColor: "#FACC15",
  durationSec: 65,
  fps: 30,
  beats: [],
  words: [],
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="SportsViral65s"
        component={SportsViral65s}
        width={1080}
        height={1920}
        fps={30}
        durationInFrames={1950}
        defaultProps={DEFAULT_SPORTS_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as SportsViral65sProps;
          const fps = p.fps || 30;
          const audioSec = Math.max(5, Number(p.audioDurationSec ?? p.durationSec ?? 65));
          const computedFrames = Math.ceil((audioSec + 0.45) * fps);
          const durationInFrames =
            typeof p.durationInFrames === "number" && p.durationInFrames > 0
              ? Math.ceil(p.durationInFrames)
              : computedFrames;
          return {
            fps,
            durationInFrames,
            width: 1080,
            height: 1920,
          };
        }}
      />

      <Composition
        id="TcgDoc16x9"
        component={TcgDoc16x9}
        width={1920}
        height={1080}
        fps={30}
        durationInFrames={1800}
        defaultProps={DEFAULT_DOC_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as TcgDocProps;
          const fps = p.fps || 30;
          const dur = Math.max(5, p.durationSec || 60);
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
            width: 1920,
            height: 1080,
          };
        }}
      />

      <Composition
        id="TcgDocShort9x16"
        component={TcgDocShort9x16}
        width={1080}
        height={1920}
        fps={30}
        durationInFrames={1350}
        defaultProps={{ ...DEFAULT_DOC_PROPS, durationSec: 45 }}
        calculateMetadata={({ props }) => {
          const p = props as TcgDocProps;
          const fps = p.fps || 30;
          const dur = Math.max(5, Math.min(58, p.durationSec || 45));
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
            width: 1080,
            height: 1920,
          };
        }}
      />
    </>
  );
};
