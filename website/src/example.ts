const stores = [
  { name: "天河店", october: 86000, november: 98900 },
  { name: "越秀店", october: 76000, november: 73720 },
  { name: "海珠店", october: 67000, november: 72360 },
  { name: "番禺店", october: 50000, november: 62000 },
];

export function mountExample() {
  const figure = document.querySelector<HTMLElement>("#example figure")!;
  const list = figure.querySelector("ol")!;
  const rate = figure.querySelector<HTMLInputElement>("[value=rate]")!;
  const rows = stores.map(({ name, october, november }) => {
    const row = document.createElement("li");
    row.innerHTML = `<span>${name}</span><span class="track" aria-hidden="true"><i></i></span><strong></strong>`;
    const amount = november - october;
    return { row, amount, rate: amount / october };
  });

  function rank() {
    figure.classList.remove("entered");
    const metric = rate.checked ? "rate" : "amount";
    const format = new Intl.NumberFormat("zh-CN", {
      style: rate.checked ? "percent" : "decimal", signDisplay: "exceptZero",
    });
    const animate = list.childElementCount && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    const before = rows.map(({ row }) => ({
      top: row.offsetTop, share: row.style.getPropertyValue("--share"),
    }));
    const sorted = [...rows].sort((a, b) => b[metric] - a[metric]);
    const max = sorted[0][metric];
    for (const item of sorted) {
      const value = item[metric];
      item.row.style.setProperty("--share", String(value / max));
      item.row.querySelector("strong")!.textContent = format.format(value) + (rate.checked ? "" : " 元");
      list.appendChild(item.row);
    }
    if (!animate) return;
    const motion = { duration: 480, easing: "cubic-bezier(.22,1,.36,1)" };
    rows.forEach(({ row }, i) => {
      const delta = before[i].top - row.offsetTop;
      if (delta) row.animate({ transform: [`translateY(${delta}px)`, "none"] }, motion);
      row.querySelector("i")!.animate([{ transform: `scaleX(${before[i].share})` }, {}], motion);
    });
  }
  rank();
  figure.addEventListener("change", rank);

  const reveal = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    reveal.disconnect();
    figure.classList.add("entered");
  }, { threshold: .35 });
  reveal.observe(figure);

  const csv = ["门店,10月销售额,11月销售额", ...stores.map(s => `${s.name},${s.october},${s.november}`)];
  document.querySelector<HTMLAnchorElement>("#example a[download]")!.href =
    "data:text/csv;charset=utf-8," + encodeURIComponent("\ufeff" + csv.join("\r\n") + "\r\n");
}
