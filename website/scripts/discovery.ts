import { existsSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { origin, questionsIn, summary } from "./site";

// Read the built pages, so a page cannot be published without reaching crawlers.
const paths = readdirSync("dist", { recursive: true, encoding: "utf8" })
  .map((file) => file.replaceAll("\\", "/"))
  .filter((file) => file === "index.html" || file.endsWith("/index.html"))
  .map((file) => "/" + file.slice(0, -"index.html".length))
  .sort((a, b) => a.split("/").length - b.split("/").length || a.localeCompare(b));
const pages = paths.map((path) => {
  const html = readFileSync("dist" + path + "index.html", "utf8");
  return { path, html, title: summary.title(html), description: summary.description(html) };
});

writeFileSync("dist/sitemap.xml", `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${pages.map(({ path }) => `  <url><loc>${origin}${path}</loc></url>`).join("\n")}
</urlset>
`);
writeFileSync("dist/robots.txt", `User-agent: *
Allow: /

Sitemap: ${origin}/sitemap.xml
`);
const home = pages.find(({ path }) => path === "/")!;
const questions = pages.flatMap(({ html }) => questionsIn(html));
writeFileSync("dist/llms.txt", `# 择析 Xenix

> ${home.description}

## 页面

${pages.map(({ path, title, description }) => `- [${title}](${origin}${path}): ${description}`).join("\n")}

## 常见问题

${questions.map(({ question, answer }) => `### ${question}\n\n${answer}`).join("\n\n")}
`);
if (!existsSync("dist/404.html")) throw new Error("Missing 404 page");
