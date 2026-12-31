import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { readTarget } from "./target";
import { requireEnv } from "./env";
import { previewNotice } from "./notice";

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
  const revision = createHash("sha256").update(source + "\n" + (scope ?? "")).digest("hex").slice(0, 32);
  const pages = Array.from(source.matchAll(/<section id="(\w+)">\s*<h1>([^<]+)<\/h1>[\s\S]*?<\/section>/g),
    ([body, id, title]) => ({ id, title, body: body.replace("@@SCOPE@@", scope === "environment"
      ? "本次付款会实际扣款，积分仅在当前环境使用，不会自动转入正式账号。" : "") }));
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
    const values: Record<string, string> = { ...common, NAV: nav.join(""), PAGE: page.body, TITLE: page.title };
    const dir = "dist/legal/" + page.id;
    mkdirSync(dir, { recursive: true });
    writeFileSync(dir + "/index.html", layout.replace(/@@([A-Z]+)@@/g, (_, name) => values[name]));
  }
}
