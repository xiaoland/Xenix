# 择析 Xenix 标志

在浏览器中打开 [尺寸与配色预览](index.html)，可并排查看四种配色和小尺寸效果。所有图形导出均为透明底，Mac 应用图标另带系统风格底板。

| 使用场合 | 标准 SVG | 小尺寸 SVG |
| --- | --- | --- |
| 浅底，深墨配橙 | [on-light](on-light.svg) | [small/on-light](small/on-light.svg) |
| 深底，品牌白配橙 | [on-dark](on-dark.svg) | [small/on-dark](small/on-dark.svg) |
| 单色印刷或浅底 | [mono-ink](mono-ink.svg) | [small/mono-ink](small/mono-ink.svg) |
| 深底单色 | [mono-white](mono-white.svg) | [small/mono-white](small/mono-white.svg) |

按**显示尺寸**选稿。16 到 24 像素用加粗笔画、放宽中心留白的小尺寸稿，32 像素起用标准稿。16 点图标即便在两倍屏上占 32 个物理像素，仍使用小尺寸稿。需要这种高密度输出时优先使用小尺寸 SVG。

- [透明 PNG](png/) 按单倍显示尺寸命名，每款有 16、24、32、48、64、128、256、1024 像素。
- [Windows ICO](Xenix.ico) 含 16 至 256 像素的七档图标，供可执行文件与安装器使用。运行时任务栏随系统明暗切换，浅色窗口标题栏使用小尺寸浅底稿。
- [macOS ICNS](Xenix.icns) 含 16、32、128、256、512 点各一倍及两倍图标。
- 官网构建时从这里复制页头标志和明暗两份网站图标。应用和官网都不单独维护源稿。

## 修改标志

只编辑 [标准源稿](source/standard.svg.in)、[小尺寸源稿](source/small.svg.in) 和 [色板](source/palette.json)。深墨为 `#242429`，品牌白为 `#F2F2F3`，橙色为 `#ED6609`。两个源稿的 `{{ink}}` 和 `{{accent}}` 分别代表主体与右上色块。

在装有 Node.js 和 librsvg 的 Mac 上，从仓库根目录运行 `node scripts/build_logo.mjs`，检查预览并提交生成的文件。脚本还会同步 README 封面和 Mac 首次打开指南 SVG 内的标志，保留各自的排版与配色。指南图形变更时，按其 SVG 开头的命令重导官网 PNG。常规打包直接使用已提交的导出。
