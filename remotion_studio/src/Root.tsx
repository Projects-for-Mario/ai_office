import { Composition, Folder } from "remotion";
import "./brand";
import { Reel, reelDefaults, reelMetadata, reelSchema } from "./Reel";
import { Story, storyDefaults, storyMetadata, storySchema } from "./Story";
import { Top5, top5Defaults, top5Metadata, top5Schema } from "./Top5";

// Все ролики — вертикальные 1080×1920, 30 кадров/с (Reels / Shorts / TikTok).
export const RemotionRoot: React.FC = () => {
  return (
    <Folder name="Studio">
      <Composition id="Reel" component={Reel} schema={reelSchema} defaultProps={reelDefaults}
        calculateMetadata={reelMetadata} durationInFrames={300} fps={30} width={1080} height={1920} />
      <Composition id="Top5" component={Top5} schema={top5Schema} defaultProps={top5Defaults}
        calculateMetadata={top5Metadata} durationInFrames={300} fps={30} width={1080} height={1920} />
      <Composition id="Story" component={Story} schema={storySchema} defaultProps={storyDefaults}
        calculateMetadata={storyMetadata} durationInFrames={300} fps={30} width={1080} height={1920} />
    </Folder>
  );
};
