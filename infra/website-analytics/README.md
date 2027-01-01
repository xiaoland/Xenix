# 官网统计

官网用 [Umami](https://github.com/umami-software/umami)（MIT 许可，自行部署）统计访问和按钮点击，不使用 Cookie。未配置时官网不加载任何统计脚本，隐私说明也不出现对应条目。

## 启用

1. 在本目录的 `.env` 中填写 `POSTGRES_PASSWORD`、`APP_SECRET` 和 `TWO_FACTOR_ENCRYPTION_KEY`，三个值分别用 `openssl rand -hex 32` 生成，不提交到仓库。
2. 运行 `docker compose up -d`。服务只监听本机 3000 端口，由 HTTPS 反向代理对外提供。
3. 首次登录后立即修改默认密码，添加站点 `xenix.cn`，取得网站 ID。
4. 在 GitHub 的 production 环境设置变量 `XENIX_ANALYTICS_URL`（脚本地址，以 `.js` 结尾）和 `XENIX_ANALYTICS_SITE_ID`，下次发布官网时生效。两个变量缺一个会让构建失败。

## 事件

| 事件 | 含义 | 属性 |
| --- | --- | --- |
| `download` | 点击安装包 | `edition` 版本，`place` 所在位置 |
| `consult` | 点击咨询邮箱 | `service` 专家顾问或企业版 |
| `experts` | 从其他页面进入专家顾问 | `place` 来源页面 |

点击安装包不等于下载完成，点击邮箱也不等于发出邮件。渠道链接可以带 `utm_source` 等参数。给元素加上 `data-track` 和 `data-track-*` 即可新增事件，实现见 [analytics.ts](../../website/src/analytics.ts)。
