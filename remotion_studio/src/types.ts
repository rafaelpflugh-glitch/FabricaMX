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
