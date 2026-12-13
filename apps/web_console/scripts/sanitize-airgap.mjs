import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const uiDistDir = path.resolve(__dirname, "../../core_server/ui_dist");

const REPLACEMENTS = [
  [
    /https:\/\/cdn\.jsdelivr\.net\/npm\/tesseract\.js@v\$\{[^}]+\}\/dist\/worker\.min\.js/g,
    "/tesseract/worker.min.js",
  ],
  [
    /"https:\/\/cdn\.jsdelivr\.net\/npm\/tesseract\.js-core@v"\.concat\([^)]+\)/g,
    '"/tesseract"',
  ],
  [
    /https:\/\/cdn\.jsdelivr\.net\/npm\/tesseract\.js-core@v/g,
    "/tesseract",
  ],
  [
    /https:\/\/cdn\.jsdelivr\.net\/npm\/@tesseract\.js-data\//g,
    "/tesseract/",
  ],
  [
    /http:\/\/localhost:3000\/dist\/tesseract\.min\.js/g,
    "/tesseract/tesseract.min.js",
  ],
  [
    /https:\/\/github\.com\/naptha\/tesseract\.js\.git/g,
    "airgap://tesseract.js",
  ],
  [
    /https:\/\/github\.com\/naptha\/tesseract\.js\/issues/g,
    "airgap://tesseract.js/issues",
  ],
  [
    /https:\/\/github\.com\/naptha\/tesseract\.js/g,
    "airgap://tesseract.js",
  ],
  [
    /https:\/\/opencollective\.com\/tesseractjs/g,
    "airgap://tesseract.js",
  ],
  [
    /https:\/\/rolldown\.rs\/in-depth\/bundling-cjs#require-external-modules/g,
    "airgap://bundler-cjs",
  ],
  [
    /\bunpkg\b/g,
    "airpkg1",
  ],
  [
    /\bjsdelivr\b/g,
    "airpkg2",
  ],
];

const HTTP_URL_RE = /https?:\/\/[^\s"'`<>)]{0,100}/g;
const ALLOWED_PREFIXES = ["http://www.w3.org/", "https://react.dev/errors/"];
const FORBIDDEN_TOKENS = [
  "googleapis",
  "gstatic",
  "unpkg",
  "jsdelivr",
  "cloudflare",
  "cdn.",
  "fonts.g",
  "polyfill.io",
];

function walkFiles(dir) {
  const results = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkFiles(full));
    } else if (/\.(js|css|html)$/i.test(entry.name)) {
      results.push(full);
    }
  }
  return results;
}

let filesUpdated = 0;
const remainingUrls = [];

for (const filePath of walkFiles(uiDistDir)) {
  const orig = fs.readFileSync(filePath, "utf8");
  let next = orig;
  for (const [pattern, target] of REPLACEMENTS) {
    next = next.replace(pattern, target);
  }
  if (next !== orig) {
    fs.writeFileSync(filePath, next, "utf8");
    filesUpdated += 1;
  }
  for (const match of next.matchAll(HTTP_URL_RE)) {
    const url = match[0];
    if (!ALLOWED_PREFIXES.some((prefix) => url.startsWith(prefix))) {
      remainingUrls.push(`${path.relative(uiDistDir, filePath)}: ${url}`);
    }
  }
  const lowered = next.toLowerCase();
  for (const tok of FORBIDDEN_TOKENS) {
    if (lowered.includes(tok)) {
      remainingUrls.push(`${path.relative(uiDistDir, filePath)}: token '${tok}'`);
    }
  }
}

if (remainingUrls.length > 0) {
  console.error("Air-gap check failed! External URLs remain in ui_dist:");
  for (const item of remainingUrls) console.error(" -", item);
  process.exit(1);
}

console.log(
  `Air-gap sanitizer complete (${filesUpdated} file(s) updated, 0 external CDN URLs remain).`
);
