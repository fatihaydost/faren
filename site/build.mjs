#!/usr/bin/env node
// Builds the FarenAI site into site/dist: one page per language, no dependencies.
//   node site/build.mjs            build
//   node site/build.mjs --serve    build, then serve on http://127.0.0.1:4173
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { dirname, extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

import en from "./src/i18n/en.mjs";
import tr from "./src/i18n/tr.mjs";
import { render, SITE } from "./src/page.mjs";
import { scope } from "./src/radar.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const out = join(here, "dist");

function build() {
  rmSync(out, { recursive: true, force: true });
  mkdirSync(join(out, "tr"), { recursive: true });
  cpSync(join(here, "static"), join(out, "assets"), { recursive: true });
  // The hero's radar, used as a CSS mask so the page HTML stays small and the file is cached.
  writeFileSync(
    join(out, "assets", "img", "scope.svg"),
    scope({ rings: 9, step: 34, density: 0.42, r: [0.9, 3.1], o: [0.18, 0.82], fade: 1.25, standalone: true }),
  );
  writeFileSync(join(out, "index.html"), render(en));
  writeFileSync(join(out, "tr", "index.html"), render(tr));
  writeFileSync(join(out, ".nojekyll"), "");
  writeFileSync(join(out, "robots.txt"), `User-agent: *\nAllow: /\nSitemap: ${SITE}sitemap.xml\n`);
  const urls = [SITE, `${SITE}tr/`]
    .map(
      (loc) =>
        `  <url><loc>${loc}</loc><xhtml:link rel="alternate" hreflang="en" href="${SITE}"/><xhtml:link rel="alternate" hreflang="tr" href="${SITE}tr/"/></url>`,
    )
    .join("\n");
  writeFileSync(
    join(out, "sitemap.xml"),
    `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n${urls}\n</urlset>\n`,
  );
  console.log(`built ${out}`);
}

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".woff2": "font/woff2",
  ".xml": "application/xml",
  ".txt": "text/plain; charset=utf-8",
};

function serve(port = 4173) {
  // Mirrors GitHub Pages: the site lives under /farenai/.
  createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    if (!url.pathname.startsWith("/farenai/")) {
      res.writeHead(302, { location: "/farenai/" });
      return res.end();
    }
    let path = normalize(decodeURIComponent(url.pathname.slice("/farenai/".length)));
    if (path.startsWith("..")) {
      res.writeHead(400);
      return res.end();
    }
    if (path === "." || path.endsWith("/")) path = join(path, "index.html");
    try {
      const body = readFileSync(join(out, path));
      res.writeHead(200, { "content-type": TYPES[extname(path)] || "application/octet-stream" });
      res.end(body);
    } catch {
      res.writeHead(404);
      res.end("not found");
    }
  }).listen(port, "127.0.0.1", () => console.log(`http://127.0.0.1:${port}/farenai/`));
}

build();
if (process.argv.includes("--serve")) serve();
