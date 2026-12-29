import { mountDownload } from "./download";
import { mountExample } from "./example";

const preview = import.meta.env.VITE_PREVIEW_DOWNLOADS;
const trial = Boolean(preview);
const legal = Boolean(import.meta.env.VITE_LEGAL_EDITION);
const cloud = trial || import.meta.env.VITE_CONSUMER_LIVE === "true";

document.querySelectorAll<HTMLElement>("[data-legal]").forEach((element) => element.hidden = !legal);
document.querySelectorAll<HTMLElement>("[data-preview]").forEach((element) => element.hidden = !trial);
const delivery = document.querySelector<HTMLElement>("#delivery")!;
const hint = document.querySelector<HTMLElement>("#download-hint")!;
const offer = document.querySelector<HTMLElement>("#offer")!;

if (trial) {
  document.title = "内部试用 · " + document.title;
  offer.textContent = "首次注册赠送 100 积分，14 天内有效。先用赠额体验分析，账户里可以查看每笔用量和到期时间。";
  hint.textContent = "这是内部试用版。请使用脱敏数据。微信支付会真实扣款，试用时无需购买，账号和积分不自动转入正式版。";
  const links: Record<string, string> = JSON.parse(preview);
  const names = { windows: "Windows", "macos-arm64": "Mac · Apple 芯片", "macos-x86_64": "Mac · Intel" };
  for (const [platform, label] of Object.entries(names)) {
    if (!links[platform]) continue;
    const anchor = document.createElement("a");
    anchor.href = links[platform];
    anchor.textContent = label;
    anchor.className = "installer";
    delivery.appendChild(anchor);
  }
  const note = document.createElement("small");
  note.textContent = "Mac 版暂未通过 Apple 公证。Apple 芯片需 macOS 14 或以上，Intel 需 macOS 15 或以上。预演版更新请回到本页重新下载。";
  delivery.appendChild(note);
} else {
  if (!cloud) {
    hint.textContent = "当前下载版可在本地使用。账号登录、购买和云端模型服务暂未开放。";
    offer.textContent = "以下是消费版云端服务的计费说明。当前下载版尚未开放云端服务和购买。";
  }
  mountDownload(delivery);
}

mountExample();
const dialog = document.querySelector("dialog")!;
const large = dialog.querySelector("img")!;
for (const link of document.querySelectorAll<HTMLAnchorElement>(".shot")) {
  link.addEventListener("click", (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    large.src = link.href;
    large.alt = link.querySelector("img")!.alt;
    dialog.showModal();
  });
}
dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close();
});
