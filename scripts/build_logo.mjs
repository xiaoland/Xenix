// Regenerate the committed artwork. Packaging only reads the resulting files.
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../src/xenix/resources/logo/", import.meta.url));
const source = name => readFileSync(join(root, "source", name), "utf8");
const { ink, white, orange } = JSON.parse(source("palette.json"));
const colors = {
  "on-light": [ink, orange],
  "on-dark": [white, orange],
  "mono-ink": [ink, ink],
  "mono-white": [white, white],
};

function render(template, body, accent) {
  return source(template + ".svg.in").replaceAll("{{ink}}", body).replaceAll("{{accent}}", accent);
}

mkdirSync(join(root, "png"), { recursive: true });
mkdirSync(join(root, "small"), { recursive: true });
for (const [name, [body, accent]] of Object.entries(colors)) {
  for (const [template, folder] of [["standard", ""], ["small", "small"]]) {
    const svg = render(template, body, accent);
    writeFileSync(join(root, folder, name + ".svg"), svg);
    for (const size of folder ? [16, 24] : [32, 48, 64, 128, 256, 1024]) {
      const output = join(root, "png", name + "-" + size + ".png");
      execFileSync("rsvg-convert", ["-w", String(size), "-o", output], { input: svg });
    }
  }
}

// ICO embeds the exact PNGs above. A zero dimension represents 256 pixels.
const sizes = [16, 24, 32, 48, 64, 128, 256];
const directory = Buffer.alloc(6 + 16 * sizes.length);
directory.writeUInt16LE(1, 2);
directory.writeUInt16LE(sizes.length, 4);
let offset = directory.length;
const frames = sizes.map((size, index) => {
  const png = readFileSync(join(root, "png", "on-light-" + size + ".png"));
  const entry = 6 + 16 * index;
  directory[entry] = directory[entry + 1] = size % 256;
  directory.writeUInt16LE(1, entry + 4);
  directory.writeUInt16LE(32, entry + 6);
  directory.writeUInt32LE(png.length, entry + 8);
  directory.writeUInt32LE(offset, entry + 12);
  offset += png.length;
  return png;
});
writeFileSync(join(root, "Xenix.ico"), Buffer.concat([directory, ...frames]));
execFileSync("sh", [fileURLToPath(new URL("build_macos_icon.sh", import.meta.url))]);

// These illustrations must also render standalone (GitHub and the offline Mac guide).
// Keep their existing layout and local paint styles while sharing the mark's geometry.
for (const [path, body, accent] of [
  ["macos-first-open.svg", ink, orange],
  ["../docs/assets/readme-hero.svg", "#70616a", "url(#accent)"],
]) {
  const file = new URL(path, import.meta.url);
  const artwork = readFileSync(file, "utf8");
  const group = /^( *)<g id="xenix-logo" [^>]+>[\s\S]*?^\1<\/g>/m;
  if (!group.test(artwork)) throw new Error("Missing xenix-logo in " + path);
  const shapes = render("standard", body, accent).trim().split("\n").slice(1, -1);
  writeFileSync(file, artwork.replace(group, (original, indent) => [
    original.split("\n")[0],
    ...shapes.map(shape => indent + "  " + shape),
    indent + "</g>",
  ].join("\n")));
}
