import type { APNG } from "apng-js";

type Player = Awaited<ReturnType<APNG["getPlayer"]>>;

// Keep just the visible recording decoded. The still is also the reduced-motion fallback.
function mountPlayer(figure: HTMLElement) {
  const slides = [...figure.querySelectorAll<HTMLAnchorElement>(".shot")];
  const canvases = slides.map((slide) => slide.querySelector("canvas")!);
  const button = figure.querySelector<HTMLButtonElement>(".playback")!;
  const title = figure.querySelector<HTMLElement>(".slide-title");
  const choices = [...figure.querySelectorAll<HTMLButtonElement>(".subjects button")];
  const variant = figure.querySelector<HTMLSourceElement>("source[data-motion]");
  const narrow = variant && matchMedia(variant.media);
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let enabled = !reduced.matches;
  let visible = false;
  let index = 0;
  let player: Player | undefined;
  let pending: AbortController | undefined;
  let advance: number | undefined;

  function shouldPlay() {
    return enabled && visible && !document.hidden;
  }

  function queueNext() {
    // Keep the result readable. Inside the zoom viewer repeat the selected recording.
    advance = window.setTimeout(() => {
      if (!shouldPlay()) return;
      if (figure.contains(button)) select(index + 1);
      else player?.play();
    }, 1500);
  }

  async function load() {
    const request = new AbortController();
    pending = request;
    button.setAttribute("aria-busy", "true");
    const slide = slides[index];
    const canvas = canvases[index];
    const url = narrow?.matches ? slide.querySelector<HTMLSourceElement>("source")!.dataset.motion! : slide.href;
    try {
      const decoded = await decode(url, canvas, request.signal, 1);
      if (request.signal.aborted) return;
      player = decoded;
      player.on("end", queueNext);
      canvas.hidden = false;
      if (shouldPlay()) player.play();
    } catch {
      if (request.signal.aborted) return;
      // Keep the poster and let the visitor retry or choose a different recording.
      enabled = false;
      update();
    } finally {
      if (pending === request) {
        pending = undefined;
        button.removeAttribute("aria-busy");
      }
    }
  }

  function update() {
    button.setAttribute("aria-label", enabled ? "暂停轮播" : "播放轮播");
    button.classList.toggle("paused", !enabled);
    title?.setAttribute("aria-live", enabled ? "off" : "polite");
    clearTimeout(advance);
    if (!shouldPlay()) player?.pause();
    else if (player?.ended) queueNext();
    else if (player) player.play();
    else if (!pending) void load();
  }

  function select(next: number) {
    pending?.abort();
    pending = undefined;
    button.removeAttribute("aria-busy");
    player?.pause();
    player = undefined;
    const old = slides[index];
    old.hidden = true;
    const canvas = canvases[index];
    canvas.hidden = true;
    canvas.width = 0;
    index = (next + slides.length) % slides.length;
    const slide = slides[index];
    slide.hidden = false;
    const label = slide.dataset.label!;
    if (title) title.textContent = label;
    choices.forEach((choice, i) => choice.setAttribute("aria-pressed", String(i === index)));
    slide.setAttribute("aria-label", `放大演示，${label}，第 ${index + 1} 段，共 ${slides.length} 段`);
    update();
  }

  choices.forEach((choice, i) => choice.addEventListener("click", () => select(i)));
  narrow?.addEventListener("change", () => select(index));
  button.addEventListener("click", () => { enabled = !enabled; update(); });
  reduced.addEventListener("change", () => { enabled = !reduced.matches; update(); });
  document.addEventListener("visibilitychange", update);
  new IntersectionObserver(([entry]) => {
    visible = entry.intersectionRatio >= .2;
    update();
  }, { threshold: .2 }).observe(figure);

  const stage = figure.querySelector<HTMLElement>(".slides")!;
  figure.querySelector(".previous")?.addEventListener("click", () => select(index - 1));
  figure.querySelector(".next")?.addEventListener("click", () => select(index + 1));
  let start = 0;
  stage.addEventListener("touchstart", (event) => { start = event.touches[0].clientX; }, { passive: true });
  stage.addEventListener("touchend", (event) => {
    const distance = event.changedTouches[0].clientX - start;
    if (Math.abs(distance) > 45) select(index + (distance < 0 ? 1 : -1));
  });
  select(0);
}

export function mountShowcase() {
  document.querySelectorAll<HTMLElement>(".gallery, .answers").forEach(mountPlayer);

  const panels = document.querySelectorAll<HTMLElement>(".evidence .shot");
  const choices = document.querySelectorAll<HTMLButtonElement>(".inspector .subjects button");
  choices.forEach((choice, index) => choice.addEventListener("click", () => {
    choices.forEach((button, i) => button.setAttribute("aria-pressed", String(i === index)));
    panels.forEach((panel, i) => panel.classList.toggle("selected", i === index));
  }));
}

export async function decode(url: string, canvas: HTMLCanvasElement, signal: AbortSignal, plays = 0) {
  const [{ default: parse }, response] = await Promise.all([import("apng-js"), fetch(url, { signal })]);
  if (!response.ok) throw new Error("Recording unavailable");
  const recording = parse(await response.arrayBuffer());
  if (recording instanceof Error) throw recording;
  recording.numPlays = plays;
  signal.throwIfAborted();
  canvas.width = recording.width;
  canvas.height = recording.height;
  return recording.getPlayer(canvas.getContext("2d")!);
}
