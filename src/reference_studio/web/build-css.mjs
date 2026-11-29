import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const dir = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(join(dir, "studio.css"), "utf8").trim();
const pages = ["act_depth_review.html", "profile_coverage.html", "depth_tagger_ui.html"];
const styleRe = /<style data-app-css>[\s\S]*?<\/style>/;
const style = `<style data-app-css>\n${css}\n</style>`;

for (const name of pages) {
  const htmlPath = join(dir, name);
  const html = readFileSync(htmlPath, "utf8");
  if (!styleRe.test(html)) throw new Error(`${name} is missing <style data-app-css>`);
  writeFileSync(htmlPath, html.replace(styleRe, style));
}
