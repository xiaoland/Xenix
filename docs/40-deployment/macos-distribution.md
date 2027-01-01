# macOS 桌面版

在 Mac 上为 Apple 芯片（`arm64`）和 Intel（`x86_64`）分别构建。Apple 芯片版的部署目标为 macOS 14，Intel 版因 pikepdf 的 x86_64 wheel 要求 macOS 15。构建架构由运行打包脚本的 Python 决定。Apple 芯片的 Mac 可以通过 Rosetta 构建和运行 Intel 包，交付前还应在实体 Intel Mac 复核启动和训练。

## 准备环境

安装 Xcode 命令行工具、uv 和项目指定的 PDM。在仓库根目录运行以下命令。只构建一个架构时，仅创建对应的虚拟环境。准备脚本会同步所选环境并删除多余包，使用独立的项目虚拟环境。

```sh
uv python install cpython-3.14.2-macos-aarch64-none cpython-3.14.2-macos-x86_64-none
uv venv --python cpython-3.14.2-macos-aarch64-none .venv
uv venv --python cpython-3.14.2-macos-x86_64-none .venv-intel
.venv/bin/python scripts/prepare_macos.py --dev
.venv-intel/bin/python scripts/prepare_macos.py --dev
```

准备脚本校验 PDM 锁，按哈希安装桌面依赖，生成技能目录与翻译。Intel 通过 [macos-intel.txt](../../scripts/macos-intel.txt) 覆盖缺少对应 wheel 的 LanceDB 与 cryptography 版本。Intel 的 NumPy 和 SciPy 使用锁文件内同版本的 OpenBLAS 构建，以保持 Holt-Winters 的预测可复现。更新依赖后需在两种架构上验证实际的向量写入和检索，并在原生 Intel 运行器复核预测和区间摘要。仅构建时可以去掉 `--dev`。

PySide6 和 shiboken6 6.11.1 的 Python 绑定标记为 macOS 15。Apple 芯片版在 PyInstaller 签名前用 vtool 将绑定副本的最低版本调整到 14，保留 SDK 版本和虚拟环境原件。升级绑定时，先核对 arm64 的 Mach-O 最低版本和系统导入符号，再决定是否保留这一步。交付前在最低版本系统上复核启动、OCR、检索和训练。

XGBoost、LightGBM 和 scikit-learn 共用随虚拟环境安装的 LLVM OpenMP。直接从源码运行时，将对应环境的库目录交给动态链接器。打包时脚本会自动设置该路径，安装后的应用不依赖 Homebrew 或环境变量。

```sh
v=.venv
DYLD_LIBRARY_PATH="$PWD/$v/share/xenix" "$v/bin/python" scripts/run_dev.py --smoke-test --isolated
DYLD_LIBRARY_PATH="$PWD/$v/share/xenix" "$v/bin/python" scripts/run_consumer.py --smoke-test --isolated
DYLD_LIBRARY_PATH="$PWD/$v/share/xenix" XENIX_APP_HOME="$PWD/.runtime/dev" XENIX_ENV=development "$v/bin/python" scripts/run_dev.py
```

macOS 的 `--smoke-test` 默认使用 Qt 的 offscreen 平台，验证时不会弹出窗口。仅在手动验收时启动可见的开发窗口。

## 应用图标

修改[共享标志](../../src/xenix/resources/logo/README.md)后，在装有 librsvg 和 Node.js 的 Mac 上运行 `node scripts/build_logo.mjs`，同时提交生成的 `Xenix.icns` 等导出。常规打包直接使用这套十档图标。开发模式用 Qt 加载同一份 ICNS，安装版由 macOS 从应用包读取，避免启动后用通用 PNG 覆盖 Dock 图标。

## 生成和验证安装镜像

以下命令在本机构建队列中运行。其他构建机可直接运行对应的 Python 命令。每次打包从当前工作树复制私有快照，版本取自项目配置，提交号取自 Git。向外分发前使用已提交的干净版本。

```sh
for v in .venv .venv-intel; do
    arch=$("$v/bin/python" -c 'import platform; print(platform.machine())')
    agent-build "$v/bin/python" scripts/package_app.py
    agent-build "$v/bin/python" scripts/package_dmg.py "dist/macos-$arch/Xenix.app"
done
```

消费版改用 `scripts/package_app.py --edition consumer` 和 `"dist/macos-$arch/Xenix Consumer.app"`。构建前按[消费版目标清单](product-editions.md#预演自动更新)同时注入业务、网关和官网地址。缺省地址 `http://127.0.0.1:8788` 仅用于本地联调，安装后不能用环境变量更换服务。两个版本有各自的应用标识和数据目录。

`package_dmg.py` 从主程序读取架构，检查应用签名，在临时数据目录中启动两次并验证离线检索、文档导入、表格处理和模型训练。验证通过后，它在应用旁生成含「应用程序」快捷方式的压缩 DMG 并检验镜像。挂载后将应用拖入「应用程序」，首次打开时检查启动画面和主窗口，再用 ⌘K 搜索、⌘, 打开设置。

## 本地 OCR 与更新

两种版本都用 Apple Vision 在本地识别 JPEG、PNG 和需要识别的 PDF 页面。准备脚本用系统 SDK 编译对应架构的辅助程序。更新该程序后，用对应解释器重新运行 `scripts/macos_native.py`。冒烟测试导入一张测试图片和一份纯图片 PDF，检查知识库检索结果和识别引擎记录。向量检索依赖随应用分发。消费版按后端地址将登录凭据存入当前用户的钥匙串。

默认的本地包没有更新源。配置 `XENIX_SPARKLE_PUBLIC_KEY` 和 `RELEASES_OSS_PUBLIC_URL` 后，打包脚本校验并嵌入 [Sparkle](https://sparkle-project.org/documentation/)，在正常启动时自动检查更新，也可在「设置 → 关于」中手动检查。用户确认后由 Sparkle 安装并重启。隔离运行和冒烟验证不会启动更新检查。Windows 的 Velopack 和 PaddleOCR 下载源独立运行。

## 未公证的 Mac 消费版

预览版通过 [Native Release](../../.github/workflows/native-release.yml) 的版本标签和主线检查。应用使用临时签名，Sparkle 用长期 Ed25519 密钥验证更新源和镜像。未公证的 DMG 在应用旁附带和官网相同的[首次打开图解](../../website/public/images/xenix/macos-first-open.png)，说明如何在「系统设置 → 隐私与安全性」中选择「仍要打开」。公证版不附带此图。下载页提供 [Apple 安全说明](https://support.apple.com/zh-cn/102445)。出现损坏或恶意软件警告时应停止安装。

图解取自 macOS 15 的访达、系统拦截提示和隐私与安全性设置。替换图片时只截取相关窗口，检查不含账户和设备信息，再在仓库根目录用 `rsvg-convert -z 2 scripts/macos-first-open.svg -o website/public/images/xenix/macos-first-open.png` 更新共用图片。

1. 在受保护的 `native-release` 环境中配置 `RELEASES_OSS_PUBLIC_URL`、OSS 凭据、`XENIX_SPARKLE_PUBLIC_KEY` 和 Secret `XENIX_SPARKLE_PRIVATE_KEY`。密钥生成和备份见下节。禁止使用日常 CI 的一次性密钥。此处描述正式渠道的未公证包，业务地址由 `CONSUMER_RELEASE_TARGET` 选择。内部试用走[预演自动更新](product-editions.md#预演自动更新)。
2. 消费版正式发布需同时开启 `CONSUMER_PRODUCTION_READY` 和 `XENIX_CONSUMER_RELEASE_ENABLED`。未公证包另设仓库变量 `XENIX_MAC_PREVIEW_ENABLED=true`。同时启用 `XENIX_MAC_RELEASE_ENABLED` 时只执行正式发布。两个架构都要通过原生测试、打包冒烟和离线重启。
3. [发布脚本](../../scripts/publish_macos.py) 的 `--preview` 只接受两个消费版镜像。它只读挂载并验证应用标识、签名、版本、架构、更新源和内置公钥，签署并校验 DMG 和 appcast，验证已有更新源的签名后依次发布不可变镜像、下载别名、更新源。挂载使用系统默认临时目录，避免将 `TMPDIR` 指向拒绝挂载的外置卷。已公证的更新源不能被预览包覆盖。
4. 使用作业摘要中的 `XENIX_CONSUMER_MAC_PREVIEW_URL` 配置网站，指向 `RELEASES_OSS_PUBLIC_URL` 下的 `macos/consumer` 目录。部署网站后，后续升级沿用同一地址。设备按自己的架构获取 `<arch>/appcast.xml`。
5. 取得 Developer ID 后，沿用原有 Sparkle 密钥、Bundle ID 和源地址，以更高版本发布公证包。验证预览版能升级后，启用正式下载地址并移除网站预览变量，关闭预览发布开关。

## 签名、公证和发布

没有 Apple Developer Program 团队的 [Developer ID Application 证书](https://developer.apple.com/help/glossary/developer-id-certificate/) 时，可选择上面的预览版分发流程。临时签名不能保证从网页下载后通过 Gatekeeper。请保留系统安全设置。正式版还需要 [Apple 公证](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)。首次打开仍可能出现系统确认框。

[macOS CI](../../.github/workflows/macos.yml) 在原生 Apple 芯片和 Intel 运行器上验证改动，制作两种版本并检查首次启动和离线再启动。手动触发时保存七天内部镜像，使用一次性更新公钥和无效域名，不对外分发。

经公证的正式发布沿用 [Native Release](../../.github/workflows/native-release.yml) 的主线提升和版本标签检查。首次启用时完成以下配置。

1. 为 GitHub 环境 `macos-release` 设置部署保护，仅允许受保护的 `v*` 标签，限制签名凭据的访问。使用仓库或该环境已有的 OSS 和试用配置。
2. 首次分发前，在可信 Mac 上用打包脚本校验过的 Sparkle 工具 `bin/generate_keys` 生成长期密钥，使用 `-p` 读取公钥，使用 `-x` 导出私钥并离线备份。将导出文件中的 Base64 文本原样存入 Secret。从预览版切换时复用已有密钥。已有用户安装后必须保留密钥，丢失会影响后续升级。
3. 按下表设置变量与 Secret。核对消费版生产 API、更新域名与 OSS 前缀。最后将仓库变量 `XENIX_MAC_RELEASE_ENABLED` 设为 `true`。默认关闭时 Windows 发布照常进行。

| 类型 | 配置 |
| --- | --- |
| 变量 | `XENIX_MAC_SIGN_IDENTITY` 为完整的 Developer ID Application 身份，`XENIX_SPARKLE_PUBLIC_KEY` 为更新公钥 |
| 变量 | `CONSUMER_RELEASE_TARGET` 选择正式目标，`RELEASES_OSS_PUBLIC_URL` 使用映射 OSS `published/` 的 HTTPS 地址 |
| 变量 | `OSS_ENDPOINT`、`OSS_BUCKET`、`XENIX_TRIAL_LOCK_DAYS`、`XENIX_TRIAL_PURCHASE_URL` |
| Secret | `MAC_CERT_P12_BASE64` 为含私钥的证书包的 Base64，`MAC_CERT_PASSWORD` 为导出密码 |
| Secret | App Store Connect 团队 API 密钥的 `MAC_NOTARY_KEY_BASE64`（.p8 的 Base64）、`MAC_NOTARY_KEY_ID`、`MAC_NOTARY_ISSUER` |
| Secret | `XENIX_SPARKLE_PRIVATE_KEY`、`ALIYUN_ACCESS_KEY_ID`、`ALIYUN_ACCESS_KEY_SECRET`、`XENIX_TRIAL_LOCK_STATE_SECRET` |

[签名脚本](../../scripts/sign_macos.sh) 只在一次性的 macOS 运行器中使用。它向临时钥匙串导入证书，分别公证和装订应用与 DMG，并执行 Gatekeeper 检查。任一包失败会阻止 Mac 发布。查看公证失败详情时，使用提交 ID 和相同的公证凭据运行 `xcrun notarytool log`。

[发布脚本](../../scripts/publish_macos.py) 校验四份公证镜像，签署 DMG 与更新源，核对公私钥。先上传带版本号的不可变镜像并校验公网哈希与 Range 响应，再更新下载别名和签名的 `appcast.xml`。别名和更新源必须允许重新验证缓存。切换多个对象期间若中断，保留同次构建的四份镜像并重试发布作业，避免重建导致同版本内容冲突。已发布的版本有误时，用更高版本向前修复。

## 官网下载

官网只公开消费版。首次发布后从公网逐个检查下表路径，再配置网站工作流的变量并部署 Worker。路径均相对于 `RELEASES_OSS_PUBLIC_URL`。未配置的选项不会显示。

| 下载变量 | 路径 |
| --- | --- |
| `XENIX_CONSUMER_MAC_PREVIEW_URL` | `macos/consumer` |
| `XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL` | `macos/consumer/arm64/Xenix.dmg` |
| `XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL` | `macos/consumer/x86_64/Xenix.dmg` |

在干净设备上用浏览器下载，以保留系统的来源标记。确认能从「应用程序」直接启动、离线识别图片、从旧版检查并安装该渠道的新版本、重启后保留原数据。Apple 芯片和 Intel 都需要验收。下载或更新出现问题时可先移除对应网站变量并重新部署，保留已发布的不可变文件。
