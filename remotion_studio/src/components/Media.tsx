import { Video } from "@remotion/media";
import { AbsoluteFill, Img, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { src } from "../brand";

/** Видео в вертикальный кадр: вертикальное — на весь экран, горизонтальное — по ширине на размытом фоне. */
export const FitVideo: React.FC<{
  file: string;
  srcW: number;
  srcH: number;
  trimBefore?: number; // секунды
  muted?: boolean;
  volume?: number;
  dim?: number; // затемнение 0..1
}> = ({ file, srcW, srcH, trimBefore = 0, muted = false, volume = 1, dim = 0 }) => {
  const { fps, width, height } = useVideoConfig();
  const vertical = srcH > srcW * 1.1;
  const tb = Math.round(trimBefore * fps);
  const fgH = Math.min(height, Math.round((width * srcH) / Math.max(1, srcW)));
  return (
    <AbsoluteFill style={{ backgroundColor: "#000" }}>
      {vertical ? (
        <Video src={src(file)} trimBefore={tb} muted={muted} volume={volume} objectFit="cover"
          style={{ width, height }} />
      ) : (
        <>
          <Video src={src(file)} trimBefore={tb} muted objectFit="cover"
            style={{ width, height, filter: "blur(38px) brightness(.55) saturate(1.2)", scale: 1.15 }} />
          <Video src={src(file)} trimBefore={tb} muted={muted} volume={volume} objectFit="contain"
            style={{ position: "absolute", left: 0, top: (height - fgH) / 2 - 40, width, height: fgH }} />
        </>
      )}
      {dim > 0 ? <AbsoluteFill style={{ backgroundColor: `rgba(0,0,0,${dim})` }} /> : null}
    </AbsoluteFill>
  );
};

/** Сцена из стока: видео или картинка на весь кадр с медленным наездом (Ken Burns). */
export const SceneMedia: React.FC<{ file: string; kind: "video" | "image"; frames: number; zoomIn?: boolean }> = ({
  file, kind, frames, zoomIn = true,
}) => {
  const frame = useCurrentFrame();
  const { width, height } = useVideoConfig();
  const z = interpolate(frame, [0, Math.max(1, frames)], zoomIn ? [1, 1.12] : [1.12, 1], {
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill style={{ backgroundColor: "#000", overflow: "hidden" }}>
      {kind === "video" ? (
        <Video src={src(file)} muted loop objectFit="cover" style={{ width, height, scale: z }} />
      ) : (
        <Img src={src(file)} style={{ width, height, objectFit: "cover", scale: z }} />
      )}
    </AbsoluteFill>
  );
};
