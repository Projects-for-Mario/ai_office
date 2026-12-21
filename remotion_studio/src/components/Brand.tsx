import { AbsoluteFill, Easing, Img, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { Brand, FONT, INK, src } from "../brand";

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
const springy = Easing.bezier(0.2, 1.5, 0.35, 1);

/** Плашка-крючок сверху (под шапкой Instagram). */
export const Hook: React.FC<{ text: string; brand: Brand }> = ({ text, brand }) => {
  const frame = useCurrentFrame();
  if (!text) return null;
  const size = text.length > 38 ? 50 : text.length > 24 ? 58 : 66;
  return (
    <div
      style={{
        position: "absolute", top: 250, left: 80, right: 80, display: "flex", justifyContent: "center",
        scale: interpolate(frame, [0, 9], [0.6, 1], { ...clamp, easing: springy }),
        opacity: interpolate(frame, [0, 4], [0, 1], clamp),
        rotate: "-2deg",
      }}
    >
      <div
        style={{
          background: brand.accent, color: INK, fontFamily: FONT, fontWeight: 900, fontSize: size,
          lineHeight: 1.08, textAlign: "center", padding: "18px 30px", borderRadius: 26,
          border: `7px solid ${INK}`, boxShadow: "0 12px 0 rgba(0,0,0,.35)", textTransform: "uppercase",
          maxWidth: 920,
        }}
      >
        {text}
      </div>
    </div>
  );
};

/** Аватар канала; картинки нет — кружок цвета канала с первой буквой названия. */
const Avatar: React.FC<{ brand: Brand; style: React.CSSProperties }> = ({ brand, style }) =>
  brand.avatar && brand.avatar !== "letter" ? (
    <Img src={src(brand.avatar)} style={style} />
  ) : (
    <div style={{ ...style, boxSizing: "border-box", containerType: "size", display: "flex", justifyContent: "center", alignItems: "center", overflow: "hidden",
      background: `linear-gradient(135deg, ${brand.color}, ${brand.color2})` }}>
      <span style={{ fontFamily: FONT, fontWeight: 900, fontSize: "56cqh", lineHeight: 1, color: "#fff" }}>{(brand.name || "★").trim().slice(0, 1).toUpperCase()}</span>
    </div>
  );

/** Знак канала: в начале выскакивает крупно, потом уезжает в угол и остаётся маленьким. */
export const BrandBug: React.FC<{ brand: Brand; intro?: boolean }> = ({ brand, intro = true }) => {
  const frame = useCurrentFrame();
  const { fps, width } = useVideoConfig();
  if (!brand.avatar) return null; // ролик без знака канала (например, нарезки для чужих кампаний)
  const t0 = intro ? Math.round(0.55 * fps) : 0;
  const move = interpolate(frame, [t0, t0 + 10], [0, 1], { ...clamp, easing: Easing.bezier(0.6, 0, 0.2, 1) });
  const appear = intro ? interpolate(frame, [0, 8], [0, 1], { ...clamp, easing: springy }) : 1;
  const size = interpolate(move, [0, 1], [300, 96]);
  const x = interpolate(move, [0, 1], [(width - 300) / 2, width - 96 - 56]);
  const y = interpolate(move, [0, 1], [700, 1520]);
  return (
    <div style={{ position: "absolute", left: x, top: y, width: size, height: size, scale: appear,
      opacity: interpolate(move, [0, 1], [1, 0.85]) }}>
      <Avatar brand={brand} style={{ width: "100%", height: "100%", borderRadius: "50%",
        border: `${Math.round(size / 18)}px solid #fff`, boxShadow: "0 8px 24px rgba(0,0,0,.45)", objectFit: "cover" }} />
    </div>
  );
};

/** Концовка поверх последних секунд: аватар, «ПОДПИШИСЬ», нажатие на кнопку. */
export const Outro: React.FC<{ brand: Brand; text?: string; frames: number }> = ({ brand, text, frames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const inn = interpolate(frame, [0, 10], [0, 1], { ...clamp, easing: Easing.bezier(0.16, 1, 0.3, 1) });
  const tap = Math.round(frames * 0.55);
  const pressed = frame >= tap;
  const press = interpolate(frame, [tap - 4, tap, tap + 5], [1, 0.9, 1], clamp);
  const hand = interpolate(frame, [Math.round(0.35 * fps), tap], [0, 1], { ...clamp, easing: Easing.bezier(0.3, 0, 0.2, 1) });
  return (
    <AbsoluteFill style={{ backgroundColor: `rgba(10,10,20,${0.7 * inn})` }}>
      <AbsoluteFill style={{ justifyContent: "center", alignItems: "center", translate: `0 ${(1 - inn) * 320}px`, opacity: inn }}>
        <Avatar brand={brand} style={{ width: 260, height: 260, borderRadius: "50%", border: "12px solid #fff",
          boxShadow: "0 14px 40px rgba(0,0,0,.5)", objectFit: "cover" }} />
        <div style={{ marginTop: 34, fontFamily: FONT, fontWeight: 900, fontSize: 70, color: "#fff", letterSpacing: -1 }}>
          {brand.name}
        </div>
        <div style={{ marginTop: 6, fontFamily: FONT, fontWeight: 600, fontSize: 40, color: "rgba(255,255,255,.8)" }}>
          {text || brand.tagline}
        </div>
        <div style={{ position: "relative", marginTop: 48 }}>
          <div style={{
            scale: press, background: pressed ? "#3a3b4a" : brand.accent, color: pressed ? "#fff" : INK,
            fontFamily: FONT, fontWeight: 900, fontSize: 64, padding: "22px 64px", borderRadius: 30,
            border: `7px solid ${INK}`, boxShadow: "0 12px 0 rgba(0,0,0,.4)", textTransform: "uppercase",
          }}>
            {pressed ? "✓ ВЫ ПОДПИСАНЫ" : "ПОДПИШИСЬ"}
          </div>
          {/* «палец»: кружок нажатия, который подъезжает к кнопке и расходится волной */}
          <div style={{ position: "absolute", right: 40, bottom: -30, width: 90, height: 90, borderRadius: "50%",
            background: "rgba(255,255,255,.9)", border: `6px solid ${INK}`,
            translate: `${(1 - hand) * 260}px ${(1 - hand) * 300}px`, scale: pressed ? 0.8 : 1,
            opacity: interpolate(frame, [tap + 10, tap + 18], [1, 0], clamp) }} />
          <div style={{ position: "absolute", right: 25, bottom: -45, width: 120, height: 120, borderRadius: "50%",
            border: "6px solid #fff", opacity: interpolate(frame, [tap, tap + 12], [0.9, 0], clamp),
            scale: interpolate(frame, [tap, tap + 12], [0.6, 2.2], clamp) }} />
        </div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

/** Полноэкранная карточка: заставка подборки / начало ролика с нуля. */
export const TitleCard: React.FC<{ brand: Brand; kicker?: string; title: string; sub?: string }> = ({
  brand, kicker, title, sub,
}) => {
  const frame = useCurrentFrame();
  const a = (d: number) => interpolate(frame, [d, d + 10], [0, 1], { ...clamp, easing: springy });
  return (
    <AbsoluteFill style={{ background: `linear-gradient(170deg, ${brand.color}, ${brand.color2})`,
      justifyContent: "center", alignItems: "center", overflow: "hidden" }}>
      {[...Array(14)].map((_, i) => (
        <div key={i} style={{
          position: "absolute", left: (i * 157) % 1080, top: ((i * 311) % 1700) + 60,
          width: 26 + (i % 4) * 10, height: 26 + (i % 4) * 10, borderRadius: i % 2 ? "50%" : 8,
          background: i % 3 ? "rgba(255,255,255,.22)" : brand.accent, rotate: `${frame * (i % 2 ? 2 : -3)}deg`,
          translate: `0 ${Math.sin((frame + i * 9) / 12) * 18}px`,
        }} />
      ))}
      <Avatar brand={brand} style={{ width: 230, height: 230, borderRadius: "50%", border: "12px solid #fff",
        scale: a(0), boxShadow: "0 14px 40px rgba(0,0,0,.4)", objectFit: "cover" }} />
      {kicker ? (
        <div style={{ marginTop: 40, scale: a(5), rotate: "-4deg", background: brand.accent, color: INK, fontFamily: FONT,
          fontWeight: 900, fontSize: 150, padding: "6px 44px", borderRadius: 34, border: `9px solid ${INK}`,
          boxShadow: "0 16px 0 rgba(0,0,0,.3)" }}>{kicker}</div>
      ) : null}
      <div style={{ marginTop: 40, scale: a(9), rotate: "2deg", background: "#fff", color: INK, fontFamily: FONT,
        fontWeight: 900, fontSize: title.length > 26 ? 58 : 76, padding: "16px 38px", borderRadius: 28,
        border: `8px solid ${INK}`, maxWidth: 900, textAlign: "center", textTransform: "uppercase", lineHeight: 1.1 }}>
        {title}
      </div>
      {sub ? (
        <div style={{ marginTop: 34, opacity: a(14), fontFamily: FONT, fontWeight: 700, fontSize: 46, color: "#fff" }}>{sub}</div>
      ) : null}
    </AbsoluteFill>
  );
};

/** Большой номер для подборки «Топ-5». */
export const NumberBadge: React.FC<{ n: number; brand: Brand }> = ({ n, brand }) => {
  const frame = useCurrentFrame();
  return (
    <div style={{ position: "absolute", left: 60, top: 230, width: 190, height: 190, borderRadius: "50%",
      background: brand.accent, border: `10px solid ${INK}`, display: "flex", alignItems: "center",
      justifyContent: "center", fontFamily: FONT, fontWeight: 900, fontSize: 120, color: INK,
      boxShadow: "0 12px 0 rgba(0,0,0,.35)",
      scale: interpolate(frame, [0, 10], [2.2, 1], { ...clamp, easing: springy }),
      rotate: `${interpolate(frame, [0, 10], [-25, -6], clamp)}deg` }}>
      {n}
    </div>
  );
};
