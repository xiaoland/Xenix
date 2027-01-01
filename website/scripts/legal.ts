import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { readTarget } from "./target";
import { requireEnv } from "./env";
import { previewNotice } from "./notice";
import { analytics, analyticsTag, origin } from "./site";

const edition = process.env.VITE_LEGAL_EDITION;
const dated = /^\d{4}-\d{2}-\d{2}$/.test(edition ?? "");
if (process.env.VITE_CONSUMER_LIVE === "true" && !dated) throw new Error("Commercial downloads require dated, approved terms.");
if (edition && !dated && edition !== "draft") throw new Error("Invalid terms edition");

const summaries: Record<string, string> = {
  terms: "服务范围、账号安全和数据使用",
  credits: "购买、积分有效期和用量结算",
  refund: "申请方式、退款金额和到账处理",
  privacy: "信息收集、可选的体验分析和个人权利",
  account: "注销前的订单、余额和本地数据处理",
};
const read = (file: string) => readFileSync(file, "utf8").replaceAll("\r\n", "\n");
const escape = (value: string) => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

if (edition) {
  const contact = requireEnv("LEGAL_CONTACT");
  if (!/^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}$/.test(contact)) throw new Error("Invalid contact");
  const target = process.env.XENIX_TARGET ? readTarget(process.env.XENIX_TARGET) : undefined;
  const scope = target?.purchaseScope;
  if ((target || dated) && !scope) throw new Error("Missing purchase scope");
  const source = read("legal/consumer.html");
  const visits = analytics()
    ? "<li>官网使用自行部署在 Cloudflare 上的开源统计工具 Counterscale，统计访问的页面、来源网站、国家或地区、浏览器和设备类型，以及下载、咨询等按钮的点击，用于改进官网。统计不使用 Cookie，不保存 IP 地址，也不与择析账号关联。浏览器开启「请勿跟踪」后不再统计。</li>" : "";
  const revision = createHash("sha256").update(source + "\n" + (scope ?? "") + (visits ? "\n" + visits : "")).digest("hex").slice(0, 32);
  const pages = Array.from(source.matchAll(/<section id="(\w+)">\s*<h1>([^<]+)<\/h1>[\s\S]*?<\/section>/g),
    ([body, id, title]) => ({ id, title, body: body.replace("@@SCOPE@@", scope === "environment"
      ? "本次付款会实际扣款，积分仅在当前环境使用，不会自动转入正式账号。" : "").replace("@@VISITS@@", visits) }));
  const title = "条款目录";
  const links = pages.map(p => `<a id="${p.id}" href="/legal/${p.id}/">${p.title}<span>${summaries[p.id]}</span></a>`);
  const entries = [{ id: "", title, body: `<h1>${title}</h1><div class="directory">${links.join("")}</div>` }, ...pages];
  const layout = read("legal/layout.html");
  const common = {
    STYLE: read("src/variables.css") + read("src/notice.css") + read("legal/style.css"),
    PREVIEW: previewNotice(target?.rehearsal), REVISION: revision,
    NOTICE: dated ? "生效日期 " + edition : "内部审阅稿，尚未生效",
    PROVIDER: escape(requireEnv("LEGAL_PROVIDER")), ADDRESS: escape(requireEnv("LEGAL_ADDRESS")), CONTACT: contact,
  };
  for (const page of entries) {
    const nav = entries.map(p => `<a href="/legal/${p.id ? p.id + "/" : ""}"${p === page ? ' aria-current="page"' : ""}>${p.title}</a>`);
    const values: Record<string, string> = { ...common, NAV: nav.join(""), PAGE: page.body, TITLE: page.title,
      DESCRIPTION: page.id ? "择析 Xenix " + page.title + "，说明" + summaries[page.id] + "。" : "择析 Xenix 的服务条款、隐私说明、购买须知、退款政策和账号注销说明。",
      URL: `${origin}/legal/${page.id && page.id + "/"}`, ANALYTICS: analyticsTag() };
    const dir = "dist/legal/" + page.id;
    mkdirSync(dir, { recursive: true });
    writeFileSync(dir + "/index.html", layout.replace(/@@([A-Z]+)@@/g, (_, name) => values[name]));
  }
}
