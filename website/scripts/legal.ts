import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { requireEnv } from "./env";

const edition = process.env.VITE_LEGAL_EDITION;
if (process.env.VITE_CONSUMER_LIVE === "true" && !/^\d{4}-\d{2}-\d{2}$/.test(edition ?? "")) {
  throw new Error("Commercial downloads require dated, approved terms.");
}
if (edition) {
  if (edition !== "draft" && !/^\d{4}-\d{2}-\d{2}$/.test(edition)) throw new Error("Invalid terms edition");
  const contact = requireEnv("LEGAL_CONTACT");
  if (!/^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}$/.test(contact)) throw new Error("Invalid contact");
  const trial = Boolean(process.env.VITE_PREVIEW_DOWNLOADS);
  const prices = trial ? JSON.parse(requireEnv("LEGAL_PRICES_FEN")) : [1000, 2899, 4688];
  if (!Array.isArray(prices) || prices.length !== 3 ||
      !prices.every((fen) => Number.isSafeInteger(fen) && fen > 0)) throw new Error("Expected three pack prices in fen");
  const yuan = (fen: number) => (fen / 100).toFixed(2);
  const values: Record<string, string> = {
    BASE: yuan(prices[0]), STANDARD: yuan(prices[1]), PLUS: yuan(prices[2]),
    HALF: yuan(Math.round(prices[1] / 2)),
    TRIAL: trial
      ? "本页为内部试用说明。微信支付会真实扣款，试用账号、积分和订单不自动迁入正式版。试用无需充值。退款方案仍在审阅中，如有付款问题请联系上方邮箱。"
      : "",
    PROVIDER: requireEnv("LEGAL_PROVIDER"),
    ADDRESS: requireEnv("LEGAL_ADDRESS"),
    CONTACT: contact,
    NOTICE: edition === "draft" ? "内部审阅稿 · 尚未生效" : "生效日期 " + edition,
  };
  const text = readFileSync("legal/consumer.html", "utf8").replace(/@@([A-Z]+)@@/g, (_, name) =>
    values[name].replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"));
  for (const id of ["terms", "credits", "refund", "privacy", "account"]) {
    if (!text.includes('id="' + id + '"')) throw new Error("Missing policy section " + id);
  }
  mkdirSync("dist/legal", { recursive: true });
  writeFileSync("dist/legal/index.html", text);
}
