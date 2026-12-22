import React from "react";
import { Composition } from "remotion";
import { PackOpening65s } from "./compositions/PackOpening65s";
import { TcgDoc16x9 } from "./compositions/TcgDoc16x9";
import { TcgDocShort9x16 } from "./compositions/TcgDocShort9x16";
import { PackOpening65sProps, TcgDocProps } from "./types";

const DEFAULT_DOC_PROPS: TcgDocProps = {
  title: "The $3.5M Fake Pokémon Box Scam",
  channelName: "Vault Ledger",
  channelHandle: "@vaultledger",
  durationSec: 60,
  fps: 30,
  scenes: [],
  words: [],
};

const DEFAULT_PACK_PROPS: PackOpening65sProps = {
  game: "pokemon",
  setName: "Pokémon 151",
  hookTitle: "$14.99 POKÉMON 151 PACK",
  packCostUsd: 14.99,
  totalPulledUsd: 42.5,
  netPnlUsd: 27.51,
  durationSec: 65,
  fps: 30,
  cards: [],
  segments: [],
  words: [],
  hostMedia: {},
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="PackOpening65s"
        component={PackOpening65s}
        width={1080}
        height={1920}
        fps={30}
        durationInFrames={1950}
        defaultProps={DEFAULT_PACK_PROPS}
        calculateMetadata={({ props }) => {
          const p = props as PackOpening65sProps;
          const fps = p.fps || 30;
          const dur = Math.max(60, p.durationSec || 65);
          return {
            fps,
            durationInFrames: Math.round(dur * fps),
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
