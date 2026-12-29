// Download the same figures visitors can inspect on the page.
export function mountExample() {
  const table = document.querySelector("#example table")!;
  const rows = [...table.querySelectorAll("tr")].map((tr) =>
    [...tr.cells].map((cell) => cell.textContent!.replace(/[ ,]/g, "")));
  const csv = rows.map((row) => row.join(",")).join("\r\n");
  document.querySelector<HTMLAnchorElement>("#example a[download]")!.href =
    "data:text/csv;charset=utf-8," + encodeURIComponent("\ufeff" + csv + "\r\n");
}
