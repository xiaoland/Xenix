type Animation = { play(): void; pause(): void };

// Autoplay only a visible figure. A manual pause survives scrolling away and back.
function playback(figure: HTMLElement, label: string, animation: Animation) {
  const button = figure.querySelector<HTMLButtonElement>(".playback")!;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let enabled = !reduced.matches;
  let visible = false;
  function update() {
    button.setAttribute("aria-label", (enabled ? "暂停" : "播放") + label);
    button.classList.toggle("paused", !enabled);
    if (visible && enabled && !document.hidden) animation.play();
    else animation.pause();
  }
  function setEnabled(value: boolean) {
    enabled = value;
    update();
  }
  button.addEventListener("click", () => setEnabled(!enabled));
  reduced.addEventListener("change", () => setEnabled(!reduced.matches));
  document.addEventListener("visibilitychange", update);
  new IntersectionObserver(([entry]) => {
    visible = entry.intersectionRatio >= .2;
    update();
  }, { threshold: .2 }).observe(figure);
  update();
  return () => setEnabled(false);
}

export function mountGallery() {
  const gallery = document.querySelector<HTMLElement>(".gallery")!;
  const slides = [...gallery.querySelectorAll<HTMLAnchorElement>(".shot")];
  const title = gallery.querySelector<HTMLElement>(".slide-title")!;
  let index = 0;
  let timer: number | undefined;
  function show(next: number) {
    slides[index].hidden = true;
    index = (next + slides.length) % slides.length;
    const slide = slides[index];
    slide.hidden = false;
    title.textContent = slide.dataset.label!;
    slide.setAttribute("aria-label", `放大截图，${title.textContent}，第 ${index + 1} 张，共 ${slides.length} 张`);
  }
  show(0);
  const pause = playback(gallery, "轮播", {
    play() {
      title.setAttribute("aria-live", "off");
      timer ??= window.setInterval(() => show(index + 1), 6500);
    },
    pause() { clearInterval(timer); timer = undefined; },
  });
  function step(delta: number) {
    pause();
    title.setAttribute("aria-live", "polite");
    show(index + delta);
  }
  gallery.querySelector(".previous")!.addEventListener("click", () => step(-1));
  gallery.querySelector(".next")!.addEventListener("click", () => step(1));
  const stage = gallery.querySelector<HTMLElement>(".slides")!;
  stage.addEventListener("focusin", pause);
  let start = 0;
  stage.addEventListener("touchstart", (event) => { start = event.touches[0].clientX; }, { passive: true });
  stage.addEventListener("touchend", (event) => {
    const distance = event.changedTouches[0].clientX - start;
    if (Math.abs(distance) > 45) step(distance < 0 ? 1 : -1);
  });
}

// Decode the recording on first play, without making the initial page pay for every frame.
export function mountDemo() {
  const demo = document.querySelector<HTMLElement>("#walkthrough")!;
  const link = demo.querySelector("a")!;
  const canvas = demo.querySelector("canvas")!;
  const button = demo.querySelector<HTMLButtonElement>(".playback")!;
  let player: Animation | undefined;
  let playing = false;
  let loading = false;

  async function load() {
    loading = true;
    button.setAttribute("aria-busy", "true");
    try {
      const [{ default: parse }, response] = await Promise.all([import("apng-js"), fetch(link.href)]);
      if (!response.ok) throw new Error("Recording unavailable");
      const recording = parse(await response.arrayBuffer());
      if (recording instanceof Error) throw recording;
      canvas.width = recording.width;
      canvas.height = recording.height;
      player = await recording.getPlayer(canvas.getContext("2d")!);
      canvas.hidden = false;
      if (playing) player.play();
    } catch {
      button.hidden = true;
      demo.querySelector("figcaption span")!.textContent = "添加月报，输入问题";
    } finally {
      button.removeAttribute("aria-busy");
    }
  }
  playback(demo, "演示", {
    play() {
      playing = true;
      if (player) player.play();
      else if (!loading) void load();
    },
    pause() { playing = false; player?.pause(); },
  });
}
