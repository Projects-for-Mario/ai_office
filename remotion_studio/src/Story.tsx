import { Audio } from "@remotion/media";
import { AbsoluteFill, CalculateMetadataFunction, Sequence, useVideoConfig } from "remotion";
import { z } from "zod";
import { BRANDS, brandSchema, src, wordSchema } from "./brand";
import { BrandBug, Hook, Outro } from "./components/Brand";
import { Captions } from "./components/Captions";
import { SceneMedia } from "./components/Media";

/** Ролик «с нуля»: стоковые кадры + озвучка + субтитры по словам + крючок + концовка. */
const sceneSchema = z.object({ file: z.string(), kind: z.enum(["video", "image"]), startMs: z.number(), endMs: z.number() });
export const storySchema = z.object({
  title: z.string(),
  voice: z.string(),
  voiceMs: z.number(),
  words: z.array(wordSchema),
  scenes: z.array(sceneSchema),
  music: z.string(),
  musicVolume: z.number(),
  brand: brandSchema,
  captions: z.enum(["pop", "karaoke", "box", "none"]),
  outroText: z.string(),
});
export type StoryProps = z.infer<typeof storySchema>;

const TAIL_MS = 2200; // концовка после голоса

export const storyDefaults: StoryProps = {
  title: "Пример ролика с нуля",
  voice: "",
  voiceMs: 6000,
  words: [
    { text: "Каждую", startMs: 200, endMs: 600 }, { text: "ночь", startMs: 600, endMs: 900 },
    { text: "мой", startMs: 1000, endMs: 1200 }, { text: "телефон", startMs: 1200, endMs: 1700 },
    { text: "гуляет", startMs: 1700, endMs: 2300 }, { text: "без", startMs: 2600, endMs: 2800 },
    { text: "меня", startMs: 2800, endMs: 3300 },
  ],
  scenes: [
    { file: "https://remotion.media/video.mp4", kind: "video", startMs: 0, endMs: 4000 },
    { file: "brand/comedy.png", kind: "image", startMs: 4000, endMs: 8200 },
  ],
  music: "", musicVolume: 0.12, brand: BRANDS.comedy, captions: "pop", outroText: "",
};

export const storyMetadata: CalculateMetadataFunction<StoryProps> = ({ props }) => ({
  durationInFrames: Math.ceil(((props.voiceMs + TAIL_MS) / 1000) * 30),
  defaultOutName: "story",
});

export const Story: React.FC<StoryProps> = (p) => {
  const { fps, durationInFrames } = useVideoConfig();
  const outroF = Math.round(2.6 * fps);
  const fr = (ms: number) => Math.round((ms / 1000) * fps);
  return (
    <AbsoluteFill style={{ backgroundColor: "#000" }}>
      {p.scenes.map((s, i) => {
        const from = fr(s.startMs);
        const to = i === p.scenes.length - 1 ? durationInFrames : fr(s.endMs);
        return to > from ? (
          <Sequence key={i} from={from} durationInFrames={to - from} layout="absolute-fill">
            <SceneMedia file={s.file} kind={s.kind} frames={to - from} zoomIn={i % 2 === 0} />
          </Sequence>
        ) : null;
      })}
      <AbsoluteFill style={{ background: "linear-gradient(to bottom, rgba(0,0,0,.35), rgba(0,0,0,0) 30%, rgba(0,0,0,0) 55%, rgba(0,0,0,.45))" }} />
      {p.voice ? <Audio src={src(p.voice)} /> : null}
      {p.music ? <Audio src={src(p.music)} volume={p.musicVolume} loop /> : null}
      <Sequence durationInFrames={durationInFrames - outroF} layout="none">
        <Captions words={p.words} accent={p.brand.accent} style={p.captions} y={1150} size={90} />
        <Hook text={p.title} brand={p.brand} />
        <BrandBug brand={p.brand} />
      </Sequence>
      <Sequence from={durationInFrames - outroF} durationInFrames={outroF} layout="none">
        <Outro brand={p.brand} text={p.outroText} frames={outroF} />
      </Sequence>
    </AbsoluteFill>
  );
};
