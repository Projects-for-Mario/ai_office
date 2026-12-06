import { createTikTokStyleCaptions } from "@remotion/captions";
import type { Caption, TikTokPage } from "@remotion/captions";
import { useMemo } from "react";
import { AbsoluteFill, Easing, interpolate, Sequence, useCurrentFrame, useVideoConfig } from "remotion";
import { FONT, INK, Word } from "../brand";

export type CaptionStyle = "pop" | "karaoke" | "box" | "none";

const toCaptions = (words: Word[]): Caption[] =>
  words
    .filter((w) => w.text.trim())
    .map((w, i) => ({
      text: (i === 0 ? "" : " ") + w.text.trim(),
      startMs: w.startMs,
      endMs: w.endMs,
      timestampMs: (w.startMs + w.endMs) / 2,
      confidence: null,
    }));

/** Субтитры по словам: страницы по 2–4 слова, активное слово подсвечивается и «подпрыгивает». */
export const Captions: React.FC<{
  words: Word[];
  accent: string;
  style?: CaptionStyle;
  y?: number; // центр строки по вертикали, px
  size?: number;
  offsetMs?: number; // сдвиг слов относительно начала этого слоя
  combineMs?: number;
}> = ({ words, accent, style = "pop", y = 1180, size = 84, offsetMs = 0, combineMs = 900 }) => {
  const { fps } = useVideoConfig();
  const pages = useMemo(() => {
    if (style === "none" || !words.length) return [];
    const shifted = words.map((w) => ({ ...w, startMs: w.startMs + offsetMs, endMs: w.endMs + offsetMs }));
    return createTikTokStyleCaptions({ captions: toCaptions(shifted), combineTokensWithinMilliseconds: combineMs }).pages;
  }, [words, style, offsetMs, combineMs]);

  return (
    <AbsoluteFill style={{ pointerEvents: "none" }}>
      {pages.map((page, i) => {
        const next = pages[i + 1];
        const from = Math.max(0, Math.round((page.startMs / 1000) * fps));
        const lastEnd = page.tokens[page.tokens.length - 1]?.toMs ?? page.startMs + 800;
        const until = Math.min(next ? (next.startMs / 1000) * fps : Infinity, ((lastEnd + 400) / 1000) * fps);
        const dur = Math.round(until - from);
        if (dur <= 0) return null;
        return (
          <Sequence key={i} from={from} durationInFrames={dur} layout="none">
            <Page page={page} accent={accent} style={style} y={y} size={size} />
          </Sequence>
        );
      })}
    </AbsoluteFill>
  );
};

const Page: React.FC<{ page: TikTokPage; accent: string; style: CaptionStyle; y: number; size: number }> = ({
  page, accent, style, y, size,
}) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = page.startMs + (frame / fps) * 1000;
  const enter = interpolate(frame, [0, 5], [0.82, 1], {
    extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: Easing.bezier(0.2, 1.4, 0.4, 1),
  });
  return (
    <div
      style={{
        position: "absolute", left: 70, right: 70, top: y, translate: "0 -50%", scale: enter,
        display: "flex", flexWrap: "wrap", justifyContent: "center", alignItems: "center",
        fontFamily: FONT, fontWeight: 900, fontSize: size, lineHeight: 1.12, textAlign: "center",
        textTransform: "uppercase", letterSpacing: -1, columnGap: Math.round(size * 0.26),
      }}
    >
      {page.tokens.map((tk, k) => {
        const active = tk.fromMs <= t && t < tk.toMs;
        const spoken = tk.toMs <= t;
        const pop = active
          ? interpolate(t - tk.fromMs, [0, 110, 220], [1, 1.16, 1.08], { extrapolateRight: "clamp" })
          : 1;
        const color =
          style === "karaoke" ? (active || spoken ? accent : "#ffffff") : active ? accent : "#ffffff";
        const boxed = style === "box" && active;
        return (
          <span
            key={k}
            style={{
              display: "inline-block", whiteSpace: "nowrap", scale: pop, color: boxed ? INK : color,
              background: boxed ? accent : "transparent", borderRadius: 18, padding: boxed ? "0 14px" : 0,
              margin: "4px 0",
              WebkitTextStroke: boxed ? "0px" : `${Math.round(size / 9)}px ${INK}`,
              paintOrder: "stroke fill",
              textShadow: boxed ? "none" : "0 8px 0 rgba(0,0,0,.35), 0 0 30px rgba(0,0,0,.35)",
            }}
          >
            {tk.text.trim()}
          </span>
        );
      })}
    </div>
  );
};
