# 官网统计

官网用 [Counterscale](https://github.com/benvinegar/counterscale)（MIT 许可）统计访问，运行在 Cloudflare Workers 上，数据写入 Analytics Engine，不使用 Cookie，不保存 IP 地址。服务地址是 https://stats.xenix.cn 。

没有选 Umami、Rybbit、OpenPanel 和 tinytraffic：它们需要常驻服务器，前三者还要另配 PostgreSQL 或 ClickHouse。

## 部署

在本目录运行 `pnpm install` 和 `pnpm run deploy`。Worker、域名和存储桶写在 [wrangler.json](wrangler.json)。密钥用 `wrangler secret put` 写入：

| 密钥 | 用途 |
| --- | --- |
| `CF_ACCOUNT_ID` | 查询数据的账号 |
| `CF_PASSWORD_HASH` | 看板密码的 bcrypt 摘要 |
| `CF_JWT_SECRET` | 看板登录状态签名 |
| `CF_BEARER_TOKEN` | 看板读取数据，只需 Account Analytics 的读取权限，在 Cloudflare 控制台创建 |

没有 `CF_BEARER_TOKEN` 时照常采集，但看板读不到数据。Analytics Engine 只保留 90 天。写入该密钥后，将 `CF_STORAGE_ENABLED` 改为 `true` 再部署，每日汇总会长期存入 R2。

官网按 GitHub 环境变量 `XENIX_ANALYTICS_URL` 启用统计，值为服务地址，不带路径。未设置时不加载脚本，隐私说明也不出现对应条目。

## 看数据

每个域名是一个站点。点击记录在另一个站点 `<域名>-clicks`，不计入访问量，路径表示点了什么：

| 路径 | 含义 |
| --- | --- |
| `/download/<版本>/<位置>` | 点击安装包 |
| `/faq/<问题>` | 从常见问题前往下载 |
| `/experts/<来源页>` | 进入专家顾问 |
| `/consult/<服务>` | 点击咨询邮箱 |

点击安装包不等于下载完成。给元素加上 `data-track` 和 `data-track-*` 即可新增记录，实现见 [analytics.ts](../../website/src/analytics.ts)。
