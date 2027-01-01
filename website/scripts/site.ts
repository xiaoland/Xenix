import { readTarget } from "./target";
import { optionalEnv } from "./env";
import { faqEntry } from "./faq";

const name = optionalEnv("XENIX_TARGET");
export const deployment = name ? readTarget(name) : undefined;
export const origin = new URL(deployment?.website?.host
  ? "https://" + deployment.website.host
  : optionalEnv("VITE_SITE_URL") ?? "https://xenix.cn").origin;
export const contact = /^[\w.+-]+@[\w.-]+$/.test(process.env.LEGAL_CONTACT ?? "") ? process.env.LEGAL_CONTACT! : undefined;
export const provider = optionalEnv("LEGAL_PROVIDER");
const legal = Boolean(process.env.VITE_LEGAL_EDITION);

export const escapeHtml = (value: string) =>
  value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
export const plainText = (html: string) => html.replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

export const summary = {
  title: (html: string) => plainText(html.match(/<title>([^<]*)<\/title>/)![1]),
  description: (html: string) => html.match(/<meta name="description" content="([^"]*)"/)![1],
};

/** Visits are counted only where a deployment names its statistics service. */
export function analytics() {
  const url = optionalEnv("XENIX_ANALYTICS_URL");
  if (!url) return;
  if (!/^https:\/\/[\w.-]+$/.test(url)) throw new Error("XENIX_ANALYTICS_URL must be an https origin");
  return { url, site: new URL(origin).hostname };
}

/** Counterscale ignores Do Not Track, so the check happens before its script is requested. */
export function analyticsTag() {
  const config = analytics();
  return config
    ? `<script>if(navigator.doNotTrack!=="1"){const s=document.createElement("script");s.id="counterscale-script";s.dataset.siteId="${config.site}";s.src="${config.url}/tracker.js";s.async=true;document.head.append(s)}</script>`
    : "";
}

type Crumb = { name: string; path: string };
/** Canonical address and share card. Title and description come from the page itself. */
export function head(html: string, path: string) {
  const title = escapeHtml(summary.title(html));
  const url = origin + path;
  return `<link rel="canonical" href="${url}" />
    <meta property="og:type" content="website" />
    <meta property="og:site_name" content="择析 Xenix" />
    <meta property="og:locale" content="zh_CN" />
    <meta property="og:title" content="${title}" />
    <meta property="og:description" content="${summary.description(html)}" />
    <meta property="og:url" content="${url}" />
    <meta property="og:image" content="${origin}/images/xenix/share.png" />
    <meta property="og:image:width" content="1200" />
    <meta property="og:image:height" content="630" />
    <meta name="twitter:card" content="summary_large_image" />
    ${analyticsTag()}`;
}

/** Structured data repeats only what the page shows. Questions are read back from the markup. */
export function structuredData(html: string, path: string) {
  const description = summary.description(html);
  const organization = { "@type": "Organization", "@id": origin + "/#organization", name: provider ?? "择析 Xenix",
    ...(provider && { brand: { "@type": "Brand", name: "择析 Xenix" } }),
    url: origin + "/", logo: origin + "/images/xenix/app-icon.svg", ...(contact && { email: contact }) };
  const graph: object[] = [organization];
  const faq = faqEntry(path);
  if (path === "/") {
    graph.push(
      { "@type": "WebSite", "@id": origin + "/#website", name: "择析 Xenix", alternateName: ["择析", "Xenix"], url: origin + "/", inLanguage: "zh-CN" },
      { "@type": "SoftwareApplication", "@id": origin + "/#software", name: "择析 Xenix", alternateName: ["择析", "Xenix"], description,
        applicationCategory: "BusinessApplication", operatingSystem: "Windows, macOS", url: origin + "/",
        image: origin + "/gallery/desktop/distribution.png", publisher: { "@id": organization["@id"] } },
    );
  } else {
    const crumbs: Crumb[] = [{ name: "择析 Xenix", path: "/" },
      ...(path.startsWith("/faq/") && path !== "/faq/" ? [{ name: "常见问题", path: "/faq/" }] : []), ...(faq ? [faq.parent] : []), { name: plainText(html.match(/<h1[^>]*>([^<]+)/)![1]), path }];
    graph.push({ "@type": "BreadcrumbList", itemListElement: crumbs.map((crumb, index) =>
      ({ "@type": "ListItem", position: index + 1, name: crumb.name, item: origin + crumb.path })) });
  }
  if (path === "/experts/") {
    graph.push({ "@type": "Service", name: "择析专家顾问", serviceType: "数据分析咨询", description, url: origin + path,
      provider: { "@id": organization["@id"] } });
  }
  const questions = faq ? [faq] : questionsIn(html);
  if (questions.length) {
    graph.push({ "@type": "FAQPage", mainEntity: questions.map(({ question, answer }) =>
      ({ "@type": "Question", name: question, acceptedAnswer: { "@type": "Answer", text: answer } })) });
  }
  const json = JSON.stringify({ "@context": "https://schema.org", "@graph": graph }).replaceAll("<", "\\u003c");
  return `<script type="application/ld+json">${json}</script>`;
}

export function questionsIn(html: string) {
  return [...html.matchAll(/<div class="qa">\s*<h3>([^<]+)<\/h3>([\s\S]*?)<\/div>/g)]
    .map(([, question, answer]) => ({ question, answer: plainText(answer) }));
}

const sections = [["/#work", "功能"], ["/experts/", "专家顾问"], ["/enterprise/", "企业版"], ["/gallery/", "软件截图"], ["/faq/", "常见问题"]];
export function header(path: string) {
  const links = sections.map(([href, label]) => `<a href="${href}"${path.startsWith(href) ? ' aria-current="page"' : ""}>${label}</a>`);
  const download = path === "/"
    ? '<button type="button" class="primary small" data-choose data-download aria-haspopup="dialog">下载择析</button>'
    : '<a class="primary small" href="/#download">下载择析</a>';
  return `<a class="skip" href="#main">跳到正文</a>
    <header class="wrap mast">
      <a href="/" class="brand"><img width="36" height="36" src="/images/xenix/app-icon.svg" alt="" />择析 Xenix</a>
      <nav id="navigation" aria-label="网站导航">${links.join("")}</nav>
      ${download}
      <button type="button" class="menu" aria-controls="navigation" aria-expanded="false" aria-label="打开导航"></button>
    </header>`;
}

export function footer() {
  const groups: [string, string[][]][] = [
    ["产品", [["/#work", "功能"], ["/gallery/", "软件截图"], ["/#download", "下载"]]],
    ["服务", [["/experts/", "专家顾问"], ["/enterprise/", "企业版"], ["/faq/", "常见问题"]]],
  ];
  if (legal) groups.push(
    ["购买与账号", [["/legal/credits/", "购买须知"], ["/legal/refund/", "退款政策"], ["/legal/account/", "账号注销"]]],
    ["条款", [["/legal/terms/", "服务条款"], ["/legal/privacy/", "隐私说明"], ["/legal/", "联系售后"]]],
  );
  const columns = groups.map(([title, links]) =>
    `<div><h2>${title}</h2>${links.map(([href, label]) => `<a href="${href}">${label}</a>`).join("")}</div>`);
  const identity = [provider && escapeHtml(provider), contact && `<a href="mailto:${contact}">${contact}</a>`].filter(Boolean);
  return `<footer>
      <div class="wrap">
        <div class="identity">
          <a href="/" class="brand"><img width="32" height="32" src="/images/xenix/app-icon.svg" alt="" />择析 Xenix</a>
          ${identity.map(line => `<small>${line}</small>`).join("")}
        </div>
        <nav aria-label="页脚导航">${columns.join("")}</nav>
      </div>
    </footer>`;
}

/** Without a published address there is nothing to offer, so the button is left out. */
export function consultation(service: string, label: string) {
  return contact
    ? `<div class="consult"><a class="primary" data-track="consult" data-track-service="${service}" href="mailto:${contact}?subject=${encodeURIComponent("择析" + service + "咨询")}">${label}</a><small>${contact}</small></div>`
    : "";
}

export const showLegalLinks = (html: string) => legal ? html.replaceAll(" data-legal hidden", "") : html;
