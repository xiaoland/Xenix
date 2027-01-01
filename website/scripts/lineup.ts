import { lineup, type Adviser } from "../experts/lineup";
import { escapeHtml } from "./site";

const gap: Adviser = { name: "专家姓名", institution: "所在大学", title: "职称", fields: "研究领域", credentials: ["代表成果或项目经历"] };

export function advisers(rehearsal = false) {
  const waiting = !lineup.length;
  if (waiting && !rehearsal) return "";
  const cards = (waiting ? Array.from({ length: 4 }, () => gap) : lineup).map((person) => `<li>
            ${person.portrait ? `<img src="${escapeHtml(person.portrait)}" alt="${escapeHtml(person.name)}" loading="lazy" />` : '<div class="portrait" aria-hidden="true"></div>'}
            <h3>${escapeHtml(person.name)}</h3>
            <p class="post">${escapeHtml(person.institution)} ${escapeHtml(person.title)}</p>
            <p>${escapeHtml(person.fields)}</p>
            <ul>${person.credentials.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
          </li>`);
  return `<section class="band" aria-labelledby="lineup-title">
        <div class="wrap">
          <h2 id="lineup-title">专家阵容</h2>
          ${waiting ? '<p class="waiting">预览占位，等待填入真实专家资料，正式站不会显示。</p>' : ""}
          <ul class="lineup">${cards.join("")}</ul>
        </div>
      </section>`;
}
