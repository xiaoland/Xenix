import { mountDownloads } from "./download";
import { mountGallery, mountDemo } from "./showcase";
import { mountExample } from "./example";

const legal = Boolean(import.meta.env.VITE_LEGAL_EDITION);
document.querySelectorAll<HTMLElement>("[data-legal]").forEach((element) => element.hidden = !legal);
if (import.meta.env.VITE_CONSUMER_LIVE !== "true") {
  document.querySelector<HTMLElement>("#download-hint")!.textContent =
    "公开版目前仅提供本地功能。";
}

void mountDownloads();
mountExample();
mountGallery();
mountDemo();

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
const demo = document.querySelector<HTMLAnchorElement>("#walkthrough .shot")!;
const canvas = demo.querySelector("canvas")!;
const play = document.querySelector<HTMLButtonElement>("#walkthrough .playback")!;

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
    if (link === demo) {
      viewport.appendChild(canvas);
      zoom.parentElement!.insertBefore(play, zoom.nextSibling);
    }
    viewer.showModal();
    setZoom(false);
  });
}
viewer.addEventListener("close", () => {
  if (viewport.contains(canvas)) {
    demo.appendChild(canvas);
    document.querySelector("#walkthrough figcaption")!.appendChild(play);
  }
});
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
