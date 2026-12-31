"""Compare review images and format the two CI contributions to one PR comment."""

import io
import re
from itertools import batched

from PIL import Image, ImageChops

PAGE = re.compile(r"(home|gallery|enterprise|legal-[a-z]+)-([0-9]+)\.png")
PAGES = {
    "home": "首页", "enterprise": "企业版", "gallery": "软件截图",
    "legal-terms": "服务条款", "legal-credits": "积分商品与计费", "legal-refund": "退款政策",
    "legal-privacy": "隐私说明", "legal-account": "账号注销",
}


def visible_change(previous, current):
    # Check rendered frames, ignoring encoding, small cursor blinks and changing clock digits.
    with Image.open(io.BytesIO(previous), formats=("PNG",)) as a, Image.open(io.BytesIO(current), formats=("PNG",)) as b:
        if a.size != b.size or a.n_frames != b.n_frames:
            return True
        for index in range(a.n_frames):
            a.seek(index)
            b.seek(index)
            delta = ImageChops.difference(a.convert("RGBA"), b.convert("RGBA"))
            strongest = max(sum(channel.histogram()[24:]) for channel in delta.split())
            if strongest > a.width * a.height * 0.0005:
                return True
    return False


def label(name):
    if page := PAGE.fullmatch(name):
        return f"{PAGES.get(page[1], page[1])} {page[2]} px"
    return f"`{name.removesuffix('.png')}`"


def image(origin, name, data=None):
    # GitHub links inline images to the original. Keep tall sidebars and pages compact.
    portrait = bool(PAGE.fullmatch(name))
    if data:
        with Image.open(io.BytesIO(data), formats=("PNG",)) as png:
            portrait = png.height > png.width
    dimension = 'height="224"' if portrait else 'width="256"'
    return f'<img src="{origin}/{name}" alt="{name}" {dimension}>'


def table(columns, rows):
    def row(cells):
        return "| " + " | ".join(cells) + " |"

    return "\n".join([row(columns), row([":---:"] * len(columns)), *map(row, rows)])


def comparisons(before, after, changes, files):
    rows = []
    for name, status in sorted(changes, key=lambda item: item[1] != "M"):
        previous = image(before, name, files.get(name)) if status != "A" else "首次收录"
        current = image(after, name, files[name]) if status != "D" else "已移除"
        rows.append((label(name), previous, current))
    columns = ("画面", "基准", "本次")
    preview = table(columns, rows[:4])
    if remaining := rows[4:]:
        preview += f"\n\n<details><summary>另有 {len(remaining)} 项变化</summary>\n\n{table(columns, remaining)}\n\n</details>"
    return preview


def gallery(origin, files, native):
    groups = []

    def add(title, names):
        if not names:
            return
        if PAGE.fullmatch(names[0]):
            widths = sorted({int(PAGE.fullmatch(name)[2]) for name in names}, reverse=True)
            pages = sorted({PAGE.fullmatch(name)[1] for name in names})
            rows = []
            for page in pages:
                cells = [PAGES.get(page, page)]
                for width in widths:
                    name = f"{page}-{width}.png"
                    cells.append(image(origin, name, files[name]) if name in files else "—")
                rows.append(cells)
            content = table(["页面", *(f"{width} px" for width in widths)], rows)
        else:
            rows = []
            for pair in batched(names, 2, strict=False):
                padding = [""] * (2 - len(pair))
                rows.append([label(name) for name in pair] + padding)
                rows.append([image(origin, name, files[name]) for name in pair] + padding)
            content = table(rows[0], rows[1:])
        groups.append(f"<details><summary>{title}（{len(names)}）</summary>\n\n{content}\n\n</details>")

    names = sorted(files)
    if native:
        add("桌面场景", names)
    else:
        pages = [f for f in names if PAGE.fullmatch(f)]
        add("首页、企业版与软件截图", [f for f in pages if not f.startswith("legal-")])
        add("条款与隐私", [f for f in pages if f.startswith("legal-")])
        add("客户端录屏", [f for f in names if f.endswith("-motion.png")])
        add("客户端截图", [f for f in names if f not in pages and not f.endswith("-motion.png")])
    return "\n\n".join(groups)


def comment(heading, old, source, changes, full):
    # Keep the other workflow's contribution only when it reviewed the same revision.
    parts = {}
    if old.startswith(heading):
        for section, name, text in re.findall(r"<!-- (changes|all)-(web|native) -->\n(.*?)\n<!-- end -->", old, re.S):
            parts[section, name] = text
    parts["changes", source] = changes
    parts["all", source] = full
    blocks = [heading]
    for kind, title in (("changes", "本次变化"), ("all", "全部截图与录屏")):
        blocks.append(f"### {title}")
        for name in ("native", "web"):
            if text := parts.get((kind, name)):
                blocks.append(f"<!-- {kind}-{name} -->\n{text}\n<!-- end -->")
    return "\n\n".join(blocks)
