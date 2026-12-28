import "./styles.css";
import { apiUrl } from "./lib/config";
import {
  editions, type DownloadRequest, type DownloadResponse, type Edition, type EditionsResponse,
} from "./lib/download";

const screenshots = [
  {
    src: "/images/xenix/PixPin_2026-06-11_21-36-46.png",
    alt: "Xenix 软件截图 1",
  },
  {
    src: "/images/xenix/PixPin_2026-06-11_21-37-43.png",
    alt: "Xenix 软件截图 2",
  },
  {
    src: "/images/xenix/PixPin_2026-06-11_21-38-12.png",
    alt: "Xenix 软件截图 3",
  },
];

const features = [
  {
    icon: "message",
    title: "自然语言提问",
    description: "直接用日常语言描述分析需求，不需要编写 SQL 或公式。",
  },
  {
    icon: "chart",
    title: "自动生成分析结果",
    description: "从数据中提取关键信息，并辅助生成更容易理解的图表与结论。",
  },
  {
    icon: "team",
    title: "面向非技术人员",
    description: "降低数据分析门槛，让业务、运营和管理场景也能快速使用 AI 分析数据。",
  },
];

const app = document.querySelector<HTMLDivElement>("#app");
if (!app) {
  throw new Error("Missing #app root");
}

app.innerHTML = `
  <article class="xenix-page">
    <header class="hero">
      <div class="hero-copy">
        <p class="eyebrow">Xenix Native</p>
        <h1>Xenix</h1>
        <p class="hero-lead">面向非技术人员的 AI 数据分析软件。</p>
      </div>
    </header>

    <section class="screenshot-panel" aria-label="Xenix 软件截图">
      <div class="carousel-frame">
        <div class="carousel-track">
          ${screenshots
            .map(
              (screenshot, index) => `
                <figure class="carousel-slide" aria-label="Xenix 软件截图 ${index + 1} / ${screenshots.length}">
                  <img
                    src="${screenshot.src}"
                    alt="${screenshot.alt}"
                    loading="${index === 0 ? "eager" : "lazy"}"
                    decoding="async"
                  />
                </figure>
              `,
            )
            .join("")}
        </div>
        <button class="carousel-control previous" type="button" aria-label="查看上一张截图">
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M15.5 5 8.5 12l7 7" /></svg>
        </button>
        <button class="carousel-control next" type="button" aria-label="查看下一张截图">
          <svg aria-hidden="true" viewBox="0 0 24 24"><path d="m8.5 5 7 7-7 7" /></svg>
        </button>
      </div>
      <div class="carousel-dots" aria-label="截图导航">
        ${screenshots
          .map(
            (_, index) => `
              <button class="carousel-dot" type="button" aria-label="查看第 ${index + 1} 张 Xenix 截图"></button>
            `,
          )
          .join("")}
      </div>
    </section>

    <section class="features" aria-labelledby="features-title">
      <div class="section-header">
        <p class="eyebrow">Features</p>
        <h2 id="features-title">为快速理解数据而设计</h2>
      </div>
      <ul class="feature-list">
        ${features
          .map(
            (feature) => `
              <li class="feature-item">
                <span class="feature-icon ${feature.icon}" aria-hidden="true"></span>
                <div>
                  <h3>${feature.title}</h3>
                  <p>${feature.description}</p>
                </div>
              </li>
            `,
          )
          .join("")}
      </ul>
    </section>

    <section class="download" aria-labelledby="download-title">
      <div class="download-copy">
        <h2 id="download-title">获取软件</h2>
        <p id="download-platforms" aria-live="polite">正在查询可下载的版本…</p>
        ${import.meta.env.VITE_CONSUMER_LIVE === "true"
            ? "<p>登录后可使用云端模型。按量消耗积分，购买积分不自动续费。</p>"
            : "<p>当前版本可在本地使用。账号登录、购买和云端模型服务暂未开放。</p>"}
        <div class="mac-guide" hidden>
          <p>Mac 预览版尚未通过 Apple 公证，首次打开可能需要手动允许。安装后，应用会自动检查更新。</p>
          <details>
            <summary>首次打开时被拦截怎么办？</summary>
            <ol>
              <li>打开 DMG，将 Xenix Consumer 拖入「应用程序」，再从那里打开一次。</li>
              <li>若提示无法验证开发者，请先确认安装包来自 Xenix 官网。前往「系统设置 → 隐私与安全性」，找到 Xenix，点按「仍要打开」并确认。</li>
            </ol>
            <p>若系统提示应用已损坏或含有恶意软件，请停止安装。</p>
            <a href="https://support.apple.com/zh-cn/102445" target="_blank" rel="noopener noreferrer">查看 Apple 的安全说明 ↗</a>
          </details>
        </div>
      </div>

      <form class="download-form" novalidate>
        <div id="xenix-edition-picker" hidden>
          <label for="xenix-edition">操作系统与芯片</label>
          <select id="xenix-edition" name="edition"></select>
        </div>
        <label for="xenix-contact">邮箱或手机号</label>
        <div class="form-row">
          <input
            id="xenix-contact"
            name="contact"
            type="text"
            inputmode="email"
            autocomplete="email"
            placeholder="you@example.com / 13800000000"
            required
          />
          <button type="submit" disabled>下载</button>
        </div>
        <p class="form-status" aria-live="polite"></p>
      </form>
    </section>
    ${import.meta.env.VITE_LEGAL_EDITION ? `
      <footer class="legal-links" aria-label="服务及购买条款">
        <a href="/legal/#terms">服务协议</a>
        <a href="/legal/#credits">积分商品与计费</a>
        <a href="/legal/#refund">退款政策</a>
        <a href="/legal/#privacy">隐私说明</a>
        <a href="/legal/#account">账号注销</a>
      </footer>` : ""}
  </article>
`;

const track = app.querySelector<HTMLDivElement>(".carousel-track");
const dots = Array.from(app.querySelectorAll<HTMLButtonElement>(".carousel-dot"));
const previousButton = app.querySelector<HTMLButtonElement>(".carousel-control.previous");
const nextButton = app.querySelector<HTMLButtonElement>(".carousel-control.next");
let activeScreenshot = 0;

function setActiveScreenshot(index: number): void {
  activeScreenshot = (index + screenshots.length) % screenshots.length;
  if (track) {
    track.style.transform = `translateX(-${activeScreenshot * 100}%)`;
  }
  dots.forEach((dot, dotIndex) => {
    dot.setAttribute("aria-current", String(dotIndex === activeScreenshot));
  });
}

previousButton?.addEventListener("click", () => {
  setActiveScreenshot(activeScreenshot - 1);
});

nextButton?.addEventListener("click", () => {
  setActiveScreenshot(activeScreenshot + 1);
});

dots.forEach((dot, index) => {
  dot.addEventListener("click", () => {
    setActiveScreenshot(index);
  });
});

setActiveScreenshot(0);

const form = app.querySelector<HTMLFormElement>(".download-form");
const contactInput = app.querySelector<HTMLInputElement>("#xenix-contact");
const status = app.querySelector<HTMLParagraphElement>(".form-status");
const editionPicker = app.querySelector<HTMLDivElement>("#xenix-edition-picker");
const editionSelect = app.querySelector("select");
const editionLabels: Record<Edition, string> = {
  consumer: "Windows",
  "consumer-macos-arm64": "Mac · Apple 芯片",
  "consumer-macos-x86_64": "Mac · Intel",
};
const instructions = app.querySelector<HTMLElement>("#download-platforms")!;
const macGuide = app.querySelector<HTMLElement>(".mac-guide")!;
const submitButton = app.querySelector<HTMLButtonElement>('.download-form button[type="submit"]')!;
let availableEditions: Edition[] = [];
let previews: Edition[] = [];

function selectedEdition(): Edition | undefined {
  return availableEditions.find((edition) => edition === editionSelect?.value);
}

function updateDownload(): void {
  const edition = selectedEdition();
  const preview = !!edition && previews.includes(edition);
  showStatus("", "idle");
  macGuide.hidden = !preview;
  if (!preview) macGuide.querySelector("details")!.open = false;
  submitButton.disabled = !edition;
  submitButton.textContent = preview ? "下载预览版" : "下载";
  if (!edition || edition.includes("-macos-")) {
    instructions.textContent = "Apple 芯片版需要 macOS 14 或更高版本，Intel 版需要 macOS 15 或更高版本。在苹果菜单 →「关于本机」中查看芯片，M 系列请选择 Apple 芯片。";
    if (edition && !preview) instructions.textContent += " 下载后将 Xenix Consumer 拖入「应用程序」。";
  } else {
    instructions.textContent = "Windows 版 · 下载后双击安装程序，按提示完成安装。";
  }
}

if (editionPicker && editionSelect) {
  editionSelect.addEventListener("change", updateDownload);
  void fetch(apiUrl("/api/xenix/editions")).then(async (response) => {
    if (!response.ok) throw new Error("Download service unavailable");
    const payload = await response.json() as EditionsResponse;
    availableEditions = editions.filter((edition) => payload.editions.includes(edition));
    if (!availableEditions.length) throw new Error("No downloads");
    previews = payload.previews ?? [];
    const onMac = navigator.platform.startsWith("Mac") && navigator.maxTouchPoints < 2;
    const hasMac = availableEditions.some((edition) => edition.includes("-macos-"));
    if (onMac && hasMac && availableEditions.length > 1) {
      const placeholder = new Option("请选择 Mac 芯片或 Windows", "", true, true);
      placeholder.disabled = true;
      editionSelect.add(placeholder);
    }
    for (const edition of availableEditions) {
      const label = editionLabels[edition] + (previews.includes(edition) ? " · 预览版" : "");
      editionSelect.add(new Option(label, edition));
    }
    editionPicker.hidden = availableEditions.length < 2;
    updateDownload();
  }).catch(() => {
    instructions.textContent = "暂时无法获取下载版本，请稍后刷新页面重试。";
    submitButton.disabled = true;
  });
}

function showStatus(message: string, kind: "idle" | "success" | "error"): void {
  if (!status) {
    return;
  }
  status.textContent = message;
  status.dataset.kind = kind;
}

form?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const edition = selectedEdition();
  if (!edition || submitButton.disabled) return;
  const contact = contactInput?.value.trim() ?? "";
  if (!contact) {
    showStatus("请先填写邮箱或手机号。", "error");
    contactInput?.focus();
    return;
  }

  submitButton.disabled = true;
  if (editionSelect) editionSelect.disabled = true;
  showStatus("正在准备下载...", "idle");

  try {
    const response = await fetch(apiUrl("/api/xenix/download"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ contact, edition } satisfies DownloadRequest),
    });
    const payload = (await response.json()) as DownloadResponse;

    if (!response.ok || !payload.ok) {
      showStatus(payload.message || "暂时无法准备下载链接，请稍后再试。", "error");
      return;
    }

    showStatus(payload.message, "success");
    window.location.assign(payload.downloadUrl);
  } catch {
    showStatus("网络请求失败，请稍后再试。", "error");
  } finally {
    if (editionSelect) editionSelect.disabled = false;
    submitButton.disabled = false;
  }
});
