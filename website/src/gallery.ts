import "./site";
import { decode } from "./showcase";
import { viewer } from "./viewer";

const filters = document.querySelectorAll<HTMLButtonElement>("[data-filter]");
const entries = document.querySelectorAll<HTMLElement>("[data-kind]");
for (const filter of filters) filter.addEventListener("click", () => {
  filters.forEach(button => button.setAttribute("aria-pressed", String(button === filter)));
  entries.forEach(entry => entry.hidden = filter.dataset.filter !== "all" && entry.dataset.kind !== filter.dataset.filter);
});

const play = viewer.querySelector<HTMLButtonElement>(".playback")!;
viewer.addEventListener("preview", async event => {
  const link = (event as CustomEvent<HTMLAnchorElement>).detail;
  const canvas = link.querySelector("canvas");
  play.hidden = !canvas;
  if (!canvas) return;

  const request = new AbortController();
  const mobile = link.querySelector("source");
  const url = mobile && matchMedia(mobile.media).matches ? mobile.dataset.motion! : link.href;
  viewer.querySelector(".enlarged")!.appendChild(canvas);
  let player: Awaited<ReturnType<typeof decode>> | undefined;
  viewer.addEventListener("close", () => {
    request.abort();
    player?.pause();
    play.onclick = null;
    canvas.hidden = true;
    canvas.width = 0;
    link.appendChild(canvas);
  }, { once: true });
  let enabled = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  function update() {
    play.setAttribute("aria-label", enabled ? "暂停录屏" : "播放录屏");
    play.classList.toggle("paused", !enabled);
    if (enabled) player?.play();
    else player?.pause();
  }
  play.onclick = () => { enabled = !enabled; update(); };
  update();
  try {
    player = await decode(url, canvas, request.signal);
    if (request.signal.aborted) return;
    canvas.hidden = false;
    update();
  } catch {
    if (!request.signal.aborted) play.hidden = true;
  }
});
