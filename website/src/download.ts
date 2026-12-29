import { apiUrl } from "./lib/config";
import {
  editions, type DownloadRequest, type DownloadResponse, type Edition, type EditionsResponse,
} from "./lib/download";

export function mountDownload(app: HTMLElement) {
  app.innerHTML = `
      <p id="download-platforms" aria-live="polite">正在查询可下载的版本…</p>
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
  `;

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
}
