import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { readTarget } from "./target";
import { requireEnv } from "./env";

const edition = process.env.VITE_LEGAL_EDITION;
if (process.env.VITE_CONSUMER_LIVE === "true" && !/^\d{4}-\d{2}-\d{2}$/.test(edition ?? "")) {
  throw new Error("Commercial downloads require dated, approved terms.");
}
if (edition) {
  if (edition !== "draft" && !/^\d{4}-\d{2}-\d{2}$/.test(edition)) throw new Error("Invalid terms edition");
  const contact = requireEnv("LEGAL_CONTACT");
  if (!/^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}$/.test(contact)) throw new Error("Invalid contact");
  const template = readFileSync("legal/consumer.html", "utf8").replaceAll("\r\n", "\n");
  const target = process.env.XENIX_TARGET ? readTarget(process.env.XENIX_TARGET) : undefined;
  const prices = target?.pricesFen;
  const scope = target?.purchaseScope;
  if ((target || edition !== "draft") && (!scope || !prices || prices.length !== 3 ||
      prices.some(n => !Number.isSafeInteger(n) || n <= 0))) throw new Error("Missing purchase terms");
  const format = (fen?: number) => fen === undefined ? "以收银台为准" : "¥" + (fen / 100).toFixed(2);
  const revision = createHash("sha256").update([template, prices?.join(","), scope].join("\n")).digest("hex").slice(0, 32);
  const values: Record<string, string> = {
    REVISION: revision,
    SCOPE: scope === "environment" ? "本次付款会实际扣款，积分仅在当前环境使用，不会自动转入正式账号。" : "",
    BASIC: format(prices?.[0]), STANDARD: format(prices?.[1]), PLUS: format(prices?.[2]),
    HALF: format(prices ? Math.round(prices[1]! / 2) : undefined),
    PROVIDER: requireEnv("LEGAL_PROVIDER"),
    ADDRESS: requireEnv("LEGAL_ADDRESS"),
    CONTACT: contact,
    NOTICE: edition === "draft" ? "内部审阅稿，尚未生效" : "生效日期 " + edition,
  };
  const text = template
    .replace("@@TOKENS@@", readFileSync("src/variables.css", "utf8"))
    .replace(/@@([A-Z]+)@@/g, (_, name) =>
    values[name].replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"));
  for (const id of ["terms", "credits", "refund", "privacy", "account"]) {
    if (!text.includes('id="' + id + '"')) throw new Error("Missing policy section " + id);
  }
  mkdirSync("dist/legal", { recursive: true });
  writeFileSync("dist/legal/index.html", text);
}
