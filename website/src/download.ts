import { editions, type DownloadTarget, type Edition } from "./lib/download";
import { recommendedEdition } from "./lib/platform";

declare const __INSTALLERS__: Partial<Record<Edition, DownloadTarget>>;

const names: Record<Edition, string> = {
  consumer: "Windows x64",
  "consumer-macos-arm64": "Mac（Apple 芯片）",
  "consumer-macos-x86_64": "Mac（Intel 芯片）",
};

function addOpeningGuide(note: HTMLElement) {
  const guide = document.querySelector<HTMLAnchorElement>("#mac-help .open-guide")!;
  const link = document.createElement("a");
  link.href = guide.href;
  link.target = guide.target;
  link.rel = guide.rel;
  link.textContent = "查看图解";
  note.appendChild(link);
}

function link(edition: Edition, target: DownloadTarget, place: "hero" | "header" | "picker" | "section") {
  const anchor = document.createElement("a");
  anchor.href = target.url;
  anchor.download = "";
  Object.assign(anchor.dataset, { edition, track: "download", trackEdition: edition, trackPlace: place });
  anchor.textContent = names[edition];
  return anchor;
}

function installerList(copyLinks: boolean) {
  const list = document.createElement("div");
  list.className = "installers";
  const feedback = document.createElement("small");
  feedback.setAttribute("role", "status");
  for (const edition of editions) {
    const target = __INSTALLERS__[edition];
    if (!target) continue;
    const row = document.createElement("div");
    const anchor = link(edition, target, copyLinks ? "picker" : "section");
    if (target.preview) {
      const badge = document.createElement("small");
      badge.textContent = edition === "consumer-macos-arm64" ? "macOS 14+" : "macOS 15+";
      anchor.appendChild(badge);
    }
    row.appendChild(anchor);
    if (copyLinks && navigator.clipboard) {
      const copy = document.createElement("button");
      copy.className = "copy";
      copy.type = "button";
      copy.title = "复制" + names[edition] + "下载链接";
      copy.setAttribute("aria-label", copy.title);
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(anchor.href);
          feedback.textContent = names[edition] + "下载链接已复制";
        } catch {
          feedback.textContent = "请长按或右键点按版本名称，选择复制链接。";
        }
      });
      row.appendChild(copy);
    }
    list.appendChild(row);
  }
  if (!list.childElementCount) feedback.textContent = "暂无可下载的版本。";
  list.appendChild(feedback);
  if (editions.some((id) => __INSTALLERS__[id]?.preview)) {
    const note = document.createElement("small");
    note.textContent = "Mac 预览版尚未通过 Apple 公证。";
    addOpeningGuide(note);
    list.appendChild(note);
  }
  return list;
}

export async function mountDownloads() {
  const picker = document.querySelector<HTMLDialogElement>("#platforms")!;
  picker.appendChild(installerList(true));
  document.querySelector("#delivery")!.appendChild(installerList(false));
  for (const button of document.querySelectorAll<HTMLButtonElement>("[data-choose]")) {
    button.addEventListener("click", () => picker.showModal());
  }
  const edition = await recommendedEdition(navigator);
  const target = edition && __INSTALLERS__[edition];
  if (!edition || !target) return;
  for (const button of document.querySelectorAll<HTMLButtonElement>("[data-download]")) {
    const anchor = link(edition, target, button.closest("header") ? "header" : "hero");
    anchor.className = button.className;
    anchor.textContent = button.closest("header") ? "下载择析" : edition === "consumer" ? "下载 Windows 版" : "下载 Mac 版";
    anchor.title = names[edition] + (target.preview ? "预览版" : "");
    anchor.setAttribute("aria-label", "下载 " + anchor.title);
    button.replaceWith(anchor);
  }
  document.querySelector<HTMLElement>(".versions")!.hidden = false;
  const note = document.querySelector<HTMLElement>("#platform-note")!;
  note.textContent = names[edition] + (target.preview ? "预览版，尚未通过 Apple 公证。" : "");
  if (target.preview) addOpeningGuide(note);
}
