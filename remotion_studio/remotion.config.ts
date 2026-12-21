/**
 * Note: When using the Node.JS APIs, the config file
 * doesn't apply. Instead, pass options directly to the APIs.
 *
 * All configuration options: https://remotion.dev/docs/config
 */

import { Config } from "@remotion/cli/config";

Config.setRspack(true);
Config.setVideoImageFormat("jpeg");
Config.setOverwriteOutput(true);
Config.setDefaultPremountInSeconds(2);
// свой браузер Remotion не скачался — рендерим в Chrome/Edge, который уже есть на ПК (путь даёт офис)
if (process.env.REMOTION_BROWSER) {
  Config.setBrowserExecutable(process.env.REMOTION_BROWSER);
  if (!/headless[-_]shell/i.test(process.env.REMOTION_BROWSER)) Config.setChromeMode("chrome-for-testing");
}
