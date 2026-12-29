// Both the downloadable CSV and the interactive ranking use the figures printed on the page.
export function mountExample() {
  const table = document.querySelector("#example table")!;
  const rows = [...table.querySelectorAll("tr")].map((tr) =>
    [...tr.cells].map((cell) => cell.textContent!.replace(/[ ,]/g, "")));
  const csv = rows.map((row) => row.join(",")).join("\r\n");
  document.querySelector<HTMLAnchorElement>("#example a[download]")!.href =
    "data:text/csv;charset=utf-8," + encodeURIComponent("\ufeff" + csv + "\r\n");

  const shops = rows.slice(1).map(([name, before, after]) => {
    const amount = Number(after) - Number(before);
    return { name, amount, rate: amount / Number(before) };
  });
  const buttons = document.querySelectorAll<HTMLButtonElement>("[data-by]");
  const ranking = document.querySelector(".plot ol")!;
  const format = new Intl.NumberFormat("zh-CN", { signDisplay: "exceptZero" });
  function rank(by: "amount" | "rate") {
    for (const button of buttons) button.setAttribute("aria-pressed", String(button.dataset.by === by));
    const ordered = [...shops].sort((a, b) => b[by] - a[by]);
    const peak = Math.max(...ordered.map((shop) => Math.abs(shop[by])));
    const first = ordered[0];
    document.querySelector("#compare h2")!.textContent = by === "rate" ? "哪家店增长最快？" : "哪家店增收最多？";
    document.querySelector("#compare p")!.textContent = by === "rate"
      ? `${first.name}，环比增长 ${first.rate * 100}%。`
      : `${first.name}，多卖了 ${first.amount.toLocaleString("zh-CN")} 元。`;
    const items = ordered.map((shop) => {
      const value = shop[by];
      const line = document.createElement("li");
      const bar = document.createElement("span");
      bar.style.setProperty("--share", Math.abs(value) / peak * 100 + "%");
      bar.classList.toggle("negative", value < 0);
      const label = document.createElement("b");
      label.textContent = by === "rate" ? format.format(value * 100) + "%" : format.format(value) + " 元";
      line.textContent = shop.name;
      line.appendChild(bar);
      line.appendChild(label);
      return line;
    });
    ranking.replaceChildren(...items);
  }
  for (const button of buttons) {
    button.addEventListener("click", () => rank(button.dataset.by === "amount" ? "amount" : "rate"));
  }
  rank("amount");
}
