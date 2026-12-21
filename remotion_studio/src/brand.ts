import { loadFont } from "@remotion/fonts";
import { staticFile } from "remotion";
import { z } from "zod";
import black from "./fonts/Inter-Black.woff2";
import bold from "./fonts/Inter-Bold.woff2";
import semiBold from "./fonts/Inter-SemiBold.woff2";

// Шрифт с кириллицей: Inter (OFL). Лежит в src/fonts, интернет при рендере не нужен.
export const FONT = "InterStudio";
export const fontsReady = Promise.all([
  loadFont({ family: FONT, url: semiBold, format: "woff2", weight: "600" }),
  loadFont({ family: FONT, url: bold, format: "woff2", weight: "700" }),
  loadFont({ family: FONT, url: black, format: "woff2", weight: "900" }),
]);

export const INK = "#191923";

export const brandSchema = z.object({
  name: z.string(), // СМЕХОТЕРАПИЯ
  handle: z.string(), // @smehterapiya
  color: z.string(), // основной цвет канала
  color2: z.string(), // второй цвет (градиент)
  accent: z.string(), // цвет активного слова и плашек
  avatar: z.string(), // путь в public/ или https://; "letter" — кружок с первой буквой названия; пусто — без знака
  tagline: z.string(), // строка под «Подпишись»
});
export type Brand = z.infer<typeof brandSchema>;

export const BRANDS: Record<string, Brand> = {
  comedy: {
    name: "СМЕХОТЕРАПИЯ",
    handle: "@smehterapiya",
    color: "#20C9B2",
    color2: "#0E808C",
    accent: "#FFCD28",
    avatar: "brand/comedy.png",
    tagline: "приколы каждый день",
  },
  rehab: {
    name: "РЕХАБ",
    handle: "@rehab_centr_live",
    color: "#7C6CF0",
    color2: "#4834AA",
    accent: "#FFCD28",
    avatar: "brand/rehab.png",
    tagline: "жизнь центра без фильтров",
  },
};

export const wordSchema = z.object({
  text: z.string(),
  startMs: z.number(),
  endMs: z.number(),
});
export type Word = z.infer<typeof wordSchema>;

// public/… или ссылка
export const src = (p: string) => (/^(https?:|data:|blob:)/.test(p) ? p : staticFile(p));
