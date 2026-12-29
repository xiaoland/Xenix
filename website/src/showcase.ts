import type { APNG } from "apng-js";

type Player = Awaited<ReturnType<APNG["getPlayer"]>>;

// Keep just the visible recording decoded. The still is also the reduced-motion fallback.
function mountPlayer(figure: HTMLElement) {
  const slides = [...figure.querySelectorAll<HTMLAnchorElement>(".shot")];
  const canvases = slides.map((slide) => slide.querySelector("canvas")!);
  const button = figure.querySelector<HTMLButtonElement>(".playback")!;
  const title = figure.querySelector<HTMLElement>(".slide-title");
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const carousel = slides.length > 1;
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
    try {
      const [{ default: parse }, response] = await Promise.all([
        import("apng-js"), fetch(slide.href, { signal: request.signal }),
      ]);
      if (!response.ok) throw new Error("Recording unavailable");
      const recording = parse(await response.arrayBuffer());
      if (recording instanceof Error) throw recording;
      if (carousel) recording.numPlays = 1;
      if (request.signal.aborted) return;
      canvas.width = recording.width;
      canvas.height = recording.height;
      const decoded = await recording.getPlayer(canvas.getContext("2d")!);
      if (request.signal.aborted) return;
      player = decoded;
      if (carousel) player.on("end", queueNext);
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
    const label = carousel ? "轮播" : "演示";
    button.setAttribute("aria-label", (enabled ? "暂停" : "播放") + label);
    button.classList.toggle("paused", !enabled);
    if (title) title.setAttribute("aria-live", enabled ? "off" : "polite");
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
    if (title) {
      title.textContent = slide.dataset.label!;
      slide.setAttribute("aria-label", `放大演示，${title.textContent}，第 ${index + 1} 段，共 ${slides.length} 段`);
    }
    update();
  }

  button.addEventListener("click", () => { enabled = !enabled; update(); });
  reduced.addEventListener("change", () => { enabled = !reduced.matches; update(); });
  document.addEventListener("visibilitychange", update);
  new IntersectionObserver(([entry]) => {
    visible = entry.intersectionRatio >= .2;
    update();
  }, { threshold: .2 }).observe(figure);

  const stage = figure.querySelector<HTMLElement>(".slides");
  if (stage) {
    figure.querySelector(".previous")!.addEventListener("click", () => select(index - 1));
    figure.querySelector(".next")!.addEventListener("click", () => select(index + 1));
    let start = 0;
    stage.addEventListener("touchstart", (event) => { start = event.touches[0].clientX; }, { passive: true });
    stage.addEventListener("touchend", (event) => {
      const distance = event.changedTouches[0].clientX - start;
      if (Math.abs(distance) > 45) select(index + (distance < 0 ? 1 : -1));
    });
  }
  select(0);
}

export function mountShowcase() {
  for (const figure of document.querySelectorAll<HTMLElement>(".gallery, #walkthrough")) mountPlayer(figure);
}
