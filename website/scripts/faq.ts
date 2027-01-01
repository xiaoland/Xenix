import { existsSync } from "node:fs";
import path from "node:path";
import type { Plugin } from "vite";
import { questions, topics, type Question, type TopicId } from "../faq/questions";
import { escapeHtml, plainText } from "./site";

const topicIds = Object.keys(topics) as TopicId[];
const topicPath = (id: TopicId) => "/faq/topic/" + id + "/";
const questionPath = (entry: Question) => "/faq/" + entry.slug + "/";
const tags = (ids: TopicId[]) => `<p class="tags">${ids.map((id) => `<a href="${topicPath(id)}">${topics[id].name}</a>`).join("")}</p>`;
const list = (entries: Question[]) => `<ul class="asked">${entries.map((entry) => `<li><a href="${questionPath(entry)}">${entry.question}</a></li>`).join("")}</ul>`;
const trail = (...crumbs: [string, string][]) => `<nav class="trail" aria-label="当前位置">${crumbs.map(([href, name]) => `<a href="${href}">${name}</a>`).join("")}</nav>`;
const firstParagraph = (entry: Question) => plainText(entry.answer.match(/<p>([\s\S]*?)<\/p>/)![1]);

function shell(title: string, description: string, body: string) {
  return `<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="description" content="${escapeHtml(description)}" />
    <title>${title} - 择析 Xenix</title>
    <link rel="icon" href="/images/xenix/app-icon-small.svg" />
    <link rel="icon" media="(prefers-color-scheme: dark)" href="/images/xenix/app-icon-small-on-dark.svg" />
    <!-- head -->
    <link rel="stylesheet" href="/src/styles.css" />
    <link rel="stylesheet" href="/src/faq.css" />
    <script type="module" src="/src/site.ts"></script>
  </head>
  <body>
    <!-- preview-notice -->
    <!-- header -->
    <main id="main" class="wrap faq">${body}</main>
    <!-- footer -->
  </body>
</html>`;
}

function questionPage(entry: Question) {
  const related = questions.filter((other) => other !== entry && other.topics.some((id) => entry.topics.includes(id)))
    .sort((a, b) => Number(b.topics[0] === entry.topics[0]) - Number(a.topics[0] === entry.topics[0])).slice(0, 6);
  const [main] = entry.topics;
  return shell(entry.question.replace(/？$/, ""), firstParagraph(entry), `
      ${trail(["/faq/", "常见问题"], [topicPath(main), topics[main].name])}
      <article>
        <h1>${entry.question}</h1>
        <div class="answer">${entry.answer}</div>
        <section class="ask"><h2>用择析，直接说出来</h2><p>添加表格，然后输入：</p><blockquote>${entry.ask}</blockquote>
          <a class="primary" href="/#download" data-track="faq" data-track-place="${entry.slug}">下载择析</a></section>
      </article>
      <aside><h2>大家也这样问</h2><ul>${entry.also.map((text) => `<li>${text}</li>`).join("")}</ul>
        <h2>相关主题</h2>${tags(entry.topics)}
        <h2>相关问题</h2>${list(related)}</aside>`);
}

function topicPage(id: TopicId) {
  const topic = topics[id];
  return shell(topic.name + "常见问题", topic.description, `
      ${trail(["/faq/", "常见问题"])}
      <h1>${topic.name}常见问题</h1>
      <div class="scene"><p>${topic.scene}</p><p>${topic.product} <a href="/#download">下载择析</a></p></div>
      ${list(questions.filter((entry) => entry.topics.includes(id)))}
      <section class="others"><h2>其他主题</h2>${tags(topicIds.filter((other) => other !== id))}</section>`);
}

function indexPage() {
  return shell("数据分析常见问题", "数据分析常见问题解答：Excel 表格整理、销售分析、复购率与流失率、库存周转、餐饮外卖和 AI 数据分析，每个问题都有可以照做的方法。", `
      <div class="faq-opening"><div><h1>数据分析常见问题</h1>
        <p class="lead">做生意会遇到的数据分析问题，这里有可以照做的方法。</p></div>
        <img src="/images/xenix/questions.avif" width="1536" height="1024" alt="索引盒里抽高的一张卡片" /></div>
      ${topicIds.map((id) => `<section class="topic"><h2><a href="${topicPath(id)}">${topics[id].name}</a></h2>${list(questions.filter((entry) => entry.topics[0] === id))}</section>`).join("")}
      <section class="others"><h2>关于择析</h2><ul class="asked"><li><a href="/#faq">安装、计费和数据安全</a></li><li><a href="/experts/">专家顾问</a></li></ul></section>`);
}

const rendered = new Map<string, () => string>([
  ["/faq/", indexPage],
  ...topicIds.map((id) => [topicPath(id), () => topicPage(id)] as [string, () => string]),
  ...questions.map((entry) => [questionPath(entry), () => questionPage(entry)] as [string, () => string]),
]);
if (rendered.size !== 1 + topicIds.length + questions.length) throw new Error("Repeated FAQ address");

export const faqInputs = [...rendered.keys()].map((url) => url.slice(1) + "index.html");

/** Structured data for a generated page. */
export function faqEntry(url: string) {
  const entry = questions.find((item) => questionPath(item) === url);
  return entry && { question: entry.question, answer: plainText(entry.answer.replaceAll(/<\/(?:p|li|h2|td|th|tr)>/g, " ")),
    parent: { name: topics[entry.topics[0]].name, path: topicPath(entry.topics[0]) } };
}

/** The pages exist only in faq/questions.ts. Vite is given their HTML as if the files were on disk. */
export function faqPages(root = process.cwd()): Plugin {
  const render = (file: string) => rendered.get("/" + path.relative(root, file).replaceAll("\\", "/").replace(/index\.html$/, ""));
  return {
    name: "faq",
    enforce: "pre",
    resolveId(id) {
      const file = path.resolve(root, id);
      if (id.endsWith(".html") && render(file) && !existsSync(file)) return file;
    },
    load(id) {
      if (id.endsWith(".html")) return render(id)?.();
    },
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        const url = request.url!.split("?")[0];
        const page = rendered.get(url);
        if (!page) return next();
        server.transformIndexHtml(url + "index.html", page())
          .then((html) => response.setHeader("Content-Type", "text/html").end(html), next);
      });
    },
  };
}
