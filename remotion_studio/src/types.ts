export interface WordCue {
  text: string;
  start: number;
  end: number;
}

export interface VideoSegment {
  /** Path relative to remotion_studio/public/ (e.g. "jobs/current/clip_01.mp4") */
  src: string;
  /** Duration of this segment in seconds */
  durationSec: number;
  /** Start offset inside source video in seconds */
  startFromSec?: number;
  /** Optional subtle zoom punch */
  zoom?: number;
  /** Keep original clip audio? */
  keepAudio?: boolean;
  volume?: number;
}

export interface CalloutAnnotation {
  startSec: number;
  endSec: number;
  badge: string;
  text: string;
  color?: string;
}

export type ViralShortProProps = {
  channelName: string;
  channelHandle: string;
  logoSrc?: string;
  accentColor: string;
  hookTitle: string;
  hookDurationSec?: number;
  durationSec: number;
  fps?: number;
  /** Layout: "framed_1x1" (clean 1080x1080 over blurred moving bg) or "fullscreen" */
  layout?: "framed_1x1" | "fullscreen";
  segments: VideoSegment[];
  narrationAudioSrc?: string;
  musicAudioSrc?: string;
  musicVolume?: number;
  sfxWhooshSrc?: string;
  words: WordCue[];
  annotations?: CalloutAnnotation[];
  avatarSrc?: string;
  captionYPercent?: number;
};

export interface TcgCardItem {
  name: string;
  setName: string;
  rarity: string;
  imageSrc: string;
  priceUsd: number;
  priceBrl?: number;
  isChase?: boolean;
  startSec?: number;
  durationSec?: number;
}

export type TcgPackOpeningProps = {
  channelName: string;
  channelHandle: string;
  logoSrc?: string;
  accentColor: string;
  packTitle: string;
  packCost: number;
  currencySymbol: string;
  cards: TcgCardItem[];
  introDurationSec?: number;
  secondsPerCard?: number;
  totalDurationSec?: number;
  musicAudioSrc?: string;
  sfxDingSrc?: string;
  sfxJackpotSrc?: string;
  narrationAudioSrc?: string;
  avatarSrc?: string;
  avatarVideoSrc?: string;
  ctaText?: string;
};

export interface QuizOptionItem {
  label: string;
  title: string;
  imageSrc: string;
  isCorrect?: boolean;
}

export type ViralQuizFastProps = {
  channelName: string;
  channelHandle: string;
  logoSrc?: string;
  accentColor: string;
  questionTop: string;
  subtitle?: string;
  options: QuizOptionItem[];
  durationSec: number;
  revealAtSec?: number;
  musicAudioSrc?: string;
  avatarSrc?: string;
  ctaBottom?: string;
};

export type ClayMood = "happy" | "shocked" | "sad" | "angry" | "thinking" | "rich" | "danger";
export type ClaySceneType =
  | "solo_explainer"
  | "two_characters"
  | "money_rain"
  | "chart_moon"
  | "chart_crash"
  | "brain_scan"
  | "clock_rush"
  | "spotlight_fact";
export type ClayPropType =
  | "coin"
  | "money_stack"
  | "brain"
  | "heart"
  | "phone"
  | "clock"
  | "warning"
  | "lightbulb"
  | "rocket"
  | "shield"
  | "credit_card";
export type ClayBgTheme =
  | "warm_studio"
  | "dark_money"
  | "medical_mint"
  | "danger_crimson"
  | "deep_violet";

export interface ClaySceneBeat {
  startSec: number;
  endSec: number;
  headline: string;
  statNumber?: string;
  mood: ClayMood;
  sceneType: ClaySceneType;
  prop: ClayPropType;
  clayColor: string;
  secondaryColor?: string;
  bgTheme: ClayBgTheme;
}

export type ClayExplainer3DProps = {
  channelName: string;
  channelHandle: string;
  logoSrc?: string;
  accentColor: string;
  hookTitle: string;
  durationSec: number;
  fps?: number;
  aspectRatio?: "9:16" | "16:9";
  scenes: ClaySceneBeat[];
  words: WordCue[];
  narrationAudioSrc?: string;
  musicAudioSrc?: string;
  musicVolume?: number;
  sfxWhooshSrc?: string;
  sfxDingSrc?: string;
};
