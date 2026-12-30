import "./viewer";
import { mountDownloads } from "./download";
import { mountShowcase } from "./showcase";

const legal = Boolean(import.meta.env.VITE_LEGAL_EDITION);
document.querySelectorAll<HTMLElement>("[data-legal]").forEach((element) => element.hidden = !legal);
declare const __CLOUD_CLIENT__: boolean;
if (!__CLOUD_CLIENT__) {
  document.querySelector<HTMLElement>("#download-hint")!.textContent =
    "公开版目前仅提供本地功能。";
}

void mountDownloads();
mountShowcase();

const menu = document.querySelector<HTMLButtonElement>(".menu")!;
const mast = document.querySelector("header")!;
function showMenu(open: boolean) {
  menu.setAttribute("aria-expanded", String(open));
  menu.setAttribute("aria-label", open ? "关闭导航" : "打开导航");
  mast.classList.toggle("expanded", open);
}
menu.addEventListener("click", () => showMenu(!mast.classList.contains("expanded")));
document.addEventListener("click", (event) => {
  if (!menu.contains(event.target as Node)) showMenu(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && mast.classList.contains("expanded")) {
    showMenu(false);
    menu.focus();
  }
});
