export const viewer = document.querySelector<HTMLDialogElement>("#viewer")!;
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
    large.src = image.currentSrc || image.src;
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
    viewer.dispatchEvent(new CustomEvent("preview", {detail:link}));
    setZoom(false);
  });
}
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
