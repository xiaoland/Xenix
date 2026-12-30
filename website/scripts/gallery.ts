import { readFileSync } from "node:fs";

// One editorial selection for both pages. The desktop files are rendered by ui-record.
const desktop = [
  ["distribution", "客户群体分布", "从客户数量、城市和会员等级看到人均消费"],
  ["results", "查看图表来源", "在对话旁逐一打开图表和来源数据"],
  ["steps", "展开工作过程", "查看三次数据汇总和查询详情"],
] as const;
const conversations = [
  ["churn", "流失预测", "用留出的 1,409 位客户对比三个模型"],
  ["value", "客户价值分析", "查看客户价值数据的字段和分析方向"],
  ["query", "核对计算步骤", "查看分组汇总使用的 SQL 和参数"],
] as const;
const answers = [
  ["budget", "调整预算，试算毛利", "调整采购预算，查看毛利曲线、采购额和预计毛利"],
  ["sales", "切换指标，看门店排名", "从增幅切到增收，排名第一的门店从番禺店变为天河店"],
  ["month", "点选区域，核对退款", "选中不同区域，查看退款编号和净回款变动原因"],
] as const;
const panels = [
  ["cities", "城市等级分布", "成果面板中的城市分布和数据来源"],
  ["members", "会员等级分布", "成果面板中的会员分布和数据来源"],
  ["spend", "人均消费", "各客户群体平均消费金额对比和数据来源"],
] as const;

const groups = { desktop, conversations, answers, panels };
type Group = keyof typeof groups;
type Capture = { file: string; viewport: [number, number] };
function render(group: Group, onHome: boolean, sizes: Map<string,string>) {
  const clip = group === "desktop" || group === "answers";
  const answer = group === "answers";
  const panel = group === "panels";
  return groups[group].map(([key, title, alt], i) => {
    const base = `/gallery/desktop/${answer ? "answer-" : ""}${key}`;
    const href = clip ? base + "-motion.png" : base + ".png";
    const priority = onHome && group === "desktop" && !i ? 'fetchpriority="high"' : 'loading="lazy"';
    const image = `<img ${priority} src="${base}.png" ${sizes.get(base + ".png")} alt="${alt}" />`;
    const picture = answer ? `<picture><source media="(max-width: 520px)" srcset="${base}-narrow.png" data-motion="${base}-narrow-motion.png" ${sizes.get(base + "-narrow.png")} />${image}</picture>` : image;
    const hidden = onHome && clip && i ? " hidden" : "";
    const selected = onHome && panel && !i ? " selected" : "";
    const link = `<a href="${href}" class="shot${selected}" data-label="${title}"${hidden}>${picture}${clip ? '<canvas hidden aria-hidden="true"></canvas>' : ""}</a>`;
    if (onHome) return link;
    return `<figure class="sample-${group}" data-kind="${clip ? "motion" : "still"}">
      ${link}
      <figcaption><span>${title}</span><small>${clip ? "录屏" : "截图"}</small></figcaption>
    </figure>`;
  }).join("\n");
}

export function galleryHtml(html: string) {
  const { files }: { files: Capture[] } = JSON.parse(readFileSync("public/gallery/desktop/manifest.json", "utf8"));
  const sizes = new Map(files.map(({file, viewport: [w, h]}) => ["/gallery/desktop/" + file, `width="${w}" height="${h}"`]));
  return html.replace(/<!-- gallery:(desktop|answers|panels|all) -->/g, (_, key: Group | "all") =>
    key === "all" ? (["desktop","conversations","answers","panels"] as const).map(group => render(group, false, sizes)).join("\n") : render(key, true, sizes));
}
