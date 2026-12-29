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
  const values: Record<string, string> = {
    PROVIDER: requireEnv("LEGAL_PROVIDER"),
    ADDRESS: requireEnv("LEGAL_ADDRESS"),
    CONTACT: contact,
    NOTICE: edition === "draft" ? "内部审阅稿，尚未生效" : "生效日期 " + edition,
  };
  const text = readFileSync("legal/consumer.html", "utf8")
    .replace("@@TOKENS@@", readFileSync("src/variables.css", "utf8"))
    .replace(/@@([A-Z]+)@@/g, (_, name) =>
    values[name].replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"));
  for (const id of ["terms", "credits", "refund", "privacy", "account"]) {
    if (!text.includes('id="' + id + '"')) throw new Error("Missing policy section " + id);
  }
  mkdirSync("dist/legal", { recursive: true });
  writeFileSync("dist/legal/index.html", text);
}
