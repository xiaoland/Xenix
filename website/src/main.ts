import { mountDownload } from "./download";
import { mountExample } from "./example";

const legal = Boolean(import.meta.env.VITE_LEGAL_EDITION);
document.querySelectorAll<HTMLElement>("[data-legal]").forEach((element) => element.hidden = !legal);

const delivery = document.querySelector<HTMLElement>("#delivery")!;
const downloadPage = import.meta.env.VITE_DOWNLOAD_PAGE;
if (downloadPage) {
  const link = document.createElement("a");
  link.href = downloadPage;
  link.textContent = "选择下载版本 ↗";
  link.className = "primary";
  delivery.appendChild(link);
} else {
  mountDownload(delivery);
}
if (import.meta.env.VITE_CONSUMER_LIVE !== "true") {
  document.querySelector<HTMLElement>("#download-hint")!.textContent =
    "支持 Windows 和 macOS。当前公开版本仅提供本地功能。";
}

mountExample();
const dialog = document.querySelector("dialog")!;
const large = dialog.querySelector("img")!;
for (const link of document.querySelectorAll<HTMLAnchorElement>(".shot")) {
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    large.src = link.href;
    large.alt = link.querySelector("img")!.alt;
    dialog.showModal();
  });
}
dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close();
});
