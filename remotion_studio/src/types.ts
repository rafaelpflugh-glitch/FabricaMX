export interface WordCue {
  text: string;
  start: number;
  end: number;
}

export type DocVisualType =
  | "veo_clip"
  | "card_showcase"
  | "price_chart"
  | "timeline_event"
  | "headline_quote";

export interface ChartDataPoint {
  label: string;
  value: number;
}

export interface DocSceneItem {
  id: number;
  chapter: string;
  visualType: DocVisualType;
  startSec: number;
  endSec: number;
  headline: string;
  subtext?: string;
  year?: string;
  highlightPhrase?: string;
  quoteSource?: string;
  veoSrc?: string;
  cardSrc?: string;
  cardName?: string;
  cardSet?: string;
  cardRarity?: string;
  priceBadge?: string;
  chartTitle?: string;
  chartPoints?: ChartDataPoint[];
  sfx?: "whoosh" | "pop" | "cash";
}

export type TcgDocProps = {
  title: string;
  channelName: string;
  channelHandle: string;
  durationSec: number;
  fps?: number;
  scenes: DocSceneItem[];
  words: WordCue[];
  narrationAudioSrc?: string;
  musicAudioSrc?: string;
  musicVolume?: number;
  sfxWhooshSrc?: string;
  sfxPopSrc?: string;
  sfxCashSrc?: string;
  closingCtaStartSec?: number;
  closingCtaText?: string;
};

export type SportsTransitionType =
  | "whip_left"
  | "whip_right"
  | "zoom_punch"
  | "flash_cut";

export type SportsLayoutMode =
  | "fullscreen_video"
  | "fullscreen_face"
  | "framed_cinema";

export type SportsPointerType = "arrow_red" | "arrow_yellow" | "question_marks";

export interface SportsPointerOverlay {
  type: SportsPointerType;
  target_side: "left" | "right" | "center";
  label?: string;
}

export type SportsVisualCalloutType = "stat_badge" | "list_marker";

export interface SportsVisualCallout {
  type: SportsVisualCalloutType;
  text: string;
  sublabel?: string;
}

export interface SportsBeatItem {
  index: number;
  startSec: number;
  endSec: number;
  text: string;
  mediaType?: "video" | "image";
  videoSrc?: string;
  videoStartOffsetSec?: number;
  imageSrc: string;
  transition: SportsTransitionType;
  motionMode: number;
  width: number;
  height: number;
  aspectRatio: number;
  sharpness: number;
  hasFace: boolean;
  focusX: number;
  focusY: number;
  layoutMode: SportsLayoutMode;
  pointerOverlay?: SportsPointerOverlay | null;
  visualCallout?: SportsVisualCallout | null;
}

export interface SportsOpeningSplit {
  leftSrc: string;
  leftMediaType: "video" | "image";
  leftFocusX: number;
  leftFocusY: number;
  rightSrc: string;
  rightMediaType: "video" | "image";
  rightFocusX: number;
  rightFocusY: number;
  leftLabel?: string;
  rightLabel?: string;
}

export interface SportsVersusCard {
  beatIndex: number;
  leftLabel: string;
  rightLabel: string;
  question: string;
  leftImageSrc: string;
  leftMediaType?: "video" | "image";
  rightImageSrc: string;
  rightMediaType?: "video" | "image";
  leftFocusX?: number;
  leftFocusY?: number;
  rightFocusX?: number;
  rightFocusY?: number;
}

export type SportsViral65sProps = {
  badgeText: string;
  headlineBanner: string;
  primaryColor: string;
  secondaryColor: string;
  accentColor: string;
  durationSec: number;
  audioDurationSec?: number;
  durationInFrames?: number;
  fps?: number;
  beats: SportsBeatItem[];
  openingSplit?: SportsOpeningSplit;
  versusCard?: SportsVersusCard;
  words: WordCue[];
  narrationAudioSrc?: string;
  musicAudioSrc?: string;
  musicVolume?: number;
  sfx?: Record<string, string>;
};
