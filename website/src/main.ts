import { mountDownloads } from "./download";
import { mountShowcase } from "./showcase";
import { mountExample } from "./example";

const legal = Boolean(import.meta.env.VITE_LEGAL_EDITION);
document.querySelectorAll<HTMLElement>("[data-legal]").forEach((element) => element.hidden = !legal);
declare const __CLOUD_CLIENT__: boolean;
if (!__CLOUD_CLIENT__) {
  document.querySelector<HTMLElement>("#download-hint")!.textContent =
    "公开版目前仅提供本地功能。";
}

void mountDownloads();
mountExample();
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

const viewer = document.querySelector<HTMLDialogElement>("#viewer")!;
const zoom = viewer.querySelector<HTMLButtonElement>(".magnify")!;
const viewport = viewer.querySelector<HTMLElement>(".enlarged")!;
const large = viewport.querySelector("img")!;

function setZoom(enabled: boolean, x = .5, y = .5) {
  zoom.setAttribute("aria-pressed", String(enabled));
  zoom.textContent = enabled ? "查看全图" : "放大图片";
  viewer.classList.toggle("zoomed", enabled);
  viewport.scrollLeft = viewport.scrollWidth * x - viewport.clientWidth / 2;
  viewport.scrollTop = viewport.scrollHeight * y - viewport.clientHeight / 2;
}
zoom.addEventListener("click", () => setZoom(!viewer.classList.contains("zoomed")));
viewport.addEventListener("click", (event) => {
  setZoom(!viewer.classList.contains("zoomed"), event.offsetX / viewport.scrollWidth, event.offsetY / viewport.scrollHeight);
});
for (const link of document.querySelectorAll<HTMLAnchorElement>(".shot")) {
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const image = link.querySelector("img")!;
    large.src = image.src;
    large.alt = image.alt;
    const canvas = link.querySelector("canvas");
    const play = link.closest("figure")?.querySelector<HTMLButtonElement>(".playback");
    if (canvas && play) {
      const controls = play.parentElement!;
      const next = play.nextSibling;
      viewport.appendChild(canvas);
      zoom.parentElement!.insertBefore(play, zoom.nextSibling);
      viewer.addEventListener("close", () => {
        link.appendChild(canvas);
        controls.insertBefore(play, next);
      }, { once: true });
    }
    viewer.showModal();
    setZoom(false);
  });
}
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
