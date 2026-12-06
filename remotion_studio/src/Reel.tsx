import { AbsoluteFill, CalculateMetadataFunction, Sequence, useVideoConfig } from "remotion";
import { z } from "zod";
import { BRANDS, brandSchema, wordSchema } from "./brand";
import { BrandBug, Hook, Outro } from "./components/Brand";
import { Captions } from "./components/Captions";
import { FitVideo } from "./components/Media";

/** Готовый Reels из одного видео: субтитры, крючок сверху, знак канала, концовка «Подпишись». */
export const reelSchema = z.object({
  video: z.string(), // путь в public/ или https://
  srcW: z.number(),
  srcH: z.number(),
  trimBefore: z.number(), // с какой секунды исходника начинать
  durationSec: z.number(),
  words: z.array(wordSchema), // время слов относительно trimBefore
  hook: z.string(),
  captions: z.enum(["pop", "karaoke", "box", "none"]),
  brand: brandSchema,
  intro: z.boolean(), // знак канала выскакивает в начале
  outro: z.boolean(),
  outroSec: z.number(),
  outroText: z.string(),
});
export type ReelProps = z.infer<typeof reelSchema>;

export const reelDefaults: ReelProps = {
  video: "https://remotion.media/video.mp4",
  srcW: 1920, srcH: 1080, trimBefore: 0, durationSec: 10,
  words: [
    { text: "Это", startMs: 300, endMs: 520 }, { text: "пример", startMs: 520, endMs: 900 },
    { text: "субтитров", startMs: 900, endMs: 1500 }, { text: "по", startMs: 1700, endMs: 1850 },
    { text: "словам", startMs: 1850, endMs: 2400 },
  ],
  hook: "Смотри до конца 😳",
  captions: "pop",
  brand: BRANDS.comedy,
  intro: true, outro: true, outroSec: 2.6, outroText: "",
};

export const reelMetadata: CalculateMetadataFunction<ReelProps> = ({ props }) => ({
  durationInFrames: Math.max(30, Math.ceil(props.durationSec * 30)),
  defaultOutName: "reel",
});

export const Reel: React.FC<ReelProps> = (p) => {
  const { fps, durationInFrames } = useVideoConfig();
  const outroF = p.outro && p.durationSec >= 6 ? Math.round(p.outroSec * fps) : 0;
  // субтитры не закрывают картинку: у горизонтального видео — под ним, у вертикального — в нижней трети
  const vertical = p.srcH > p.srcW * 1.1;
  const fgBottom = (1920 + Math.min(1920, (1080 * p.srcH) / Math.max(1, p.srcW))) / 2 - 40;
  const capY = vertical ? 1250 : Math.min(1480, Math.max(1250, fgBottom + 150));
  return (
    <AbsoluteFill style={{ backgroundColor: "#000" }}>
      <FitVideo file={p.video} srcW={p.srcW} srcH={p.srcH} trimBefore={p.trimBefore} />
      <Sequence durationInFrames={durationInFrames - outroF} layout="none">
        <Captions words={p.words} accent={p.brand.accent} style={p.captions} y={capY} />
        <Hook text={p.hook} brand={p.brand} />
        <BrandBug brand={p.brand} intro={p.intro} />
      </Sequence>
      {outroF ? (
        <Sequence from={durationInFrames - outroF} durationInFrames={outroF} layout="none">
          <Outro brand={p.brand} text={p.outroText} frames={outroF} />
        </Sequence>
      ) : null}
    </AbsoluteFill>
  );
};
