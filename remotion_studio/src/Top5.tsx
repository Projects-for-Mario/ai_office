import { linearTiming, springTiming, TransitionPresentation, TransitionSeries } from "@remotion/transitions";
import { fade } from "@remotion/transitions/fade";
import { slide } from "@remotion/transitions/slide";
import { wipe } from "@remotion/transitions/wipe";
import { AbsoluteFill, CalculateMetadataFunction } from "remotion";
import { z } from "zod";
import { BRANDS, brandSchema, wordSchema } from "./brand";
import { NumberBadge, Outro, TitleCard } from "./components/Brand";
import { Captions } from "./components/Captions";
import { FitVideo } from "./components/Media";

/** Подборка «Топ-N»: заставка → ролики с номерами от N до 1 → концовка. */
const clipSchema = z.object({
  video: z.string(), srcW: z.number(), srcH: z.number(),
  trimBefore: z.number(), durationSec: z.number(), words: z.array(wordSchema),
});
export const top5Schema = z.object({
  clips: z.array(clipSchema),
  title: z.string(),
  sub: z.string(),
  brand: brandSchema,
  captions: z.enum(["pop", "karaoke", "box", "none"]),
  outroText: z.string(),
});
export type Top5Props = z.infer<typeof top5Schema>;

const FPS = 30, INTRO = 60, OUTRO = 90, TR = 12;

export const top5Defaults: Top5Props = {
  clips: [1, 2, 3].map(() => ({ video: "https://remotion.media/video.mp4", srcW: 1920, srcH: 1080,
    trimBefore: 0, durationSec: 4, words: [] })),
  title: "приколов недели", sub: "смотри до №1", brand: BRANDS.comedy, captions: "pop",
  outroText: "какой номер лучший? пиши в комментах",
};

export const top5Metadata: CalculateMetadataFunction<Top5Props> = ({ props }) => {
  const clips = props.clips.reduce((s, c) => s + Math.round(c.durationSec * FPS), 0);
  return { durationInFrames: INTRO + clips + OUTRO - TR * (props.clips.length + 1), defaultOutName: "top5" };
};

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const presentations: TransitionPresentation<any>[] = [slide({ direction: "from-right" }), wipe({ direction: "from-left" }), slide({ direction: "from-bottom" })];

export const Top5: React.FC<Top5Props> = (p) => {
  const n = p.clips.length;
  const items = [];
  items.push(
    <TransitionSeries.Sequence key="intro" durationInFrames={INTRO}>
      <TitleCard brand={p.brand} kicker={`ТОП-${n}`} title={p.title} sub={p.sub} />
    </TransitionSeries.Sequence>,
  );
  p.clips.forEach((c, i) => {
    const f = Math.round(c.durationSec * FPS);
    items.push(
      <TransitionSeries.Transition key={`t${i}`} presentation={presentations[i % presentations.length]}
        timing={springTiming({ config: { damping: 200 }, durationInFrames: TR })} />,
      <TransitionSeries.Sequence key={`c${i}`} durationInFrames={f}>
        <AbsoluteFill>
          <FitVideo file={c.video} srcW={c.srcW} srcH={c.srcH} trimBefore={c.trimBefore} />
          <Captions words={c.words} accent={p.brand.accent} style={p.captions}
            y={c.srcH > c.srcW * 1.1 ? 1250 : Math.min(1480, Math.max(1250, (1920 + (1080 * c.srcH) / c.srcW) / 2 + 110))} />
          <NumberBadge n={n - i} brand={p.brand} />
        </AbsoluteFill>
      </TransitionSeries.Sequence>,
    );
  });
  items.push(
    <TransitionSeries.Transition key="to" presentation={fade()} timing={linearTiming({ durationInFrames: TR })} />,
    <TransitionSeries.Sequence key="outro" durationInFrames={OUTRO}>
      <AbsoluteFill style={{ background: `linear-gradient(170deg, ${p.brand.color}, ${p.brand.color2})` }}>
        <Outro brand={p.brand} text={p.outroText} frames={OUTRO} />
      </AbsoluteFill>
    </TransitionSeries.Sequence>,
  );
  return <TransitionSeries>{items}</TransitionSeries>;
};
