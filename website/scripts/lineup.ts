import { lineup } from "../experts/lineup";
import { escapeHtml } from "./site";

export function advisers() {
  if (!lineup.length) return "";
  const cards = lineup.map((person) => `<li>
            ${person.portrait ? `<img src="${escapeHtml(person.portrait)}" alt="${escapeHtml(person.name)}" loading="lazy" />` : ""}
            <h3>${escapeHtml(person.name)}</h3>
            <p class="post">${escapeHtml(person.institution)} ${escapeHtml(person.title)}</p>
            <p>${escapeHtml(person.fields)}</p>
            <ul>${person.credentials.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
          </li>`);
  return `<section class="wrap" aria-labelledby="lineup-title">
        <h2 id="lineup-title">专家阵容</h2>
        <ul class="lineup">${cards.join("")}</ul>
      </section>`;
}
