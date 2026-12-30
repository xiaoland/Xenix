# Windows Distribution

Xenix ships as an unsigned per-user Velopack Setup for Windows 10 1809 x64 or
later. `pyproject.toml` owns SemVer; `release.toml` owns release protocol,
immutable package identity, channel, runtime, and pinned release tools.
`%LOCALAPPDATA%\Xenix` remains user-state authority and is not the Velopack
installation root.

Packaging reports the exact Windows Setup size and warns at 300,000,000 bytes for both editions. The target is advisory. Publication still verifies file lengths and hashes against the manifest. Interactive answers ship with the desktop for offline use. Knowledge OCR and the semantic search engine are separate immutable artifacts. OCR is installed when the user chooses local OCR setup. The vector engine is installed for the first eligible index operation, a search requiring a matching existing index, or replay of an older Arrow-backed evaluation sample.

## 发行版隔离与官网切换

默认发布保留自托管版的更新路径。为仓库设置 `XENIX_CONSUMER_RELEASE_ENABLED=true` 后，同一标签独立构建和验证消费版。在 `native-release` 环境中配置生产 HTTPS 地址 `XENIX_CONSUMER_API_URL`，`RELEASES_OSS_PUBLIC_URL` 指向 OSS 的 `published` 目录，末尾不带斜杠。自托管版打包步骤独享试用配置。

消费版安装 ID 和更新渠道取自 [release.toml](../../release.toml)，默认数据目录为 `%LOCALAPPDATA%\XenixConsumer`。下文中的自托管版发布步骤对消费版也适用，所有对象均在 `published/consumer/` 下，包括安装包、OCR 和向量组件、清单、历史副本与 `releases.win-x64-consumer-stable.json`。发布和清理命令使用 `--edition consumer`。禁止用自托管版的安装包替代消费版或切换已安装客户端的渠道。

首次上线时先发布并验证消费版，设置网站变量 `XENIX_CONSUMER_DOWNLOAD_URL` 为 `<RELEASES_OSS_PUBLIC_URL>/consumer/Xenix-Setup.exe`，再运行 Website Deploy Production。旧的 `XENIX_DOWNLOAD_URL` 不生效。官网不展示自托管版或 Headless。

## Promotion and Release Authority

`develop` is the integration line. Promote it through a same-repository
`automation/versions -> main` pull request generated from develop. Native CI is scoped to PRs targeting `main`; its
single stable `Native CI` check is required. Do not locally merge and push `main`, and do not open feature-branch PRs directly to `main`.

The release owner approves publication by merging the Version PR. When production is enabled and the desktop version changes, the tag workflow creates an immutable `v<project-version>` tag that starts `Native Release`. Use the manual tag procedure below only for explicit recovery. The selected commit must meet these conditions.

- occur in `origin/main` first-parent history;
- contain the supported release protocol;
- declare the same project version as the tag.

The promotion PR number is recorded as best-effort provenance in the release
manifest and is not a release gate. `main` is already restricted to
merge-commit pull requests by the `main-promotion` ruleset, so first-parent
membership alone establishes the promoted state.

Promotion CI is the test authority for the reviewed source. The tag workflow
re-verifies release identity, runs repository checks, and builds and exercises the
packaged application from the exact tag commit; it does not serially repeat the
same semantic pytest shards.

GitHub resolves a push-triggered workflow from the event's tagged commit/ref.
Consequently, a historical promotion is eligible only if that commit already
contains this supported workflow/protocol. The local preflight is mandatory:
tagging a pre-protocol commit can produce no remote workflow run rather than a
remote rejection.

## 消费版服务地址

分发时由 [desktop_environment.py](../../.github/scripts/desktop_environment.py) 从同一部署清单选取业务、网关、官网和条款版本。公开安装包的业务与网关各用独立的 HTTPS 地址。本地联调使用源码启动，桌面自动化使用任务自己的临时服务。详见[消费版部署手册](../../infra/consumer/README.md)。

## One-Tag Release Procedure

### Select and review the release

Start from a clean checkout with current refs and the GitHub CLI authenticated. Read the currently visible version from the canonical Windows feed, resolve its `v<version>` tag to a commit with `git rev-parse '<published-tag>^{commit}'`, and record that baseline in the release task. Select the exact eligible promotion commit for the requested version.

```powershell
git fetch origin main:refs/remotes/origin/main --tags
git switch --detach <eligible-promotion-sha>
```

Use `git diff --name-status <published-tag> <candidate-sha>` to find which [historical failures](../../CONTRIBUTING.md#regression-postmortems) apply. For each relevant case, reuse evidence from the promotion PR if it covers the selected candidate and behavior, or run a focused check. Record any remaining coverage gaps and resolve confirmed regressions through `develop` before pushing the release tag. Recheck the affected behavior if the candidate changes.

### Publish and close out

After the regression review, tag the selected commit locally, verify its identity, and push the tag.

```powershell
git tag v<version>
pdm run release-identity --require-tag --require-promotion --repository xiaoland/Xenix
git push origin refs/tags/v<version>
```

In the same release task, wait for `Native Release` to succeed and confirm the canonical Windows feed shows the intended version. Review fixes since the recorded baseline with `git log --oneline <published-tag>..<release-tag>` and the relevant PRs. Also review failures encountered during this release. Add or update a [postmortem](../../CONTRIBUTING.md#regression-postmortems) on the development line when it changes what future releases should check. Report the published tag and commit, release evidence, checks performed, and any follow-up from the review.

If the local preflight fails, correct the source/version through `develop`; an
unpushed local tag may be removed and recreated. Never move or delete a pushed
release tag. A product defect consumes that version and requires another
promotion plus a new version. A transient workflow, runner, or network failure is
retried from the unchanged tag and commit.

The tag starts the only `Native Release` workflow:

1. a secretless job verifies tag, version, commit, `main` first-parent
   membership, and release-protocol identity, and records the promotion PR
   as best-effort provenance;
2. the `native-release` Environment admits the verified `v*` ref and supplies
   release configuration and secrets;
3. the Windows job re-verifies the identity and repository checks on the tag SHA;
4. locked OCR inputs/output are restored when available, but the native runtime
   identity and self-test must pass before a cached output is trusted;
5. packaging, packaged smoke, Velopack, and manifest generation bind their
   evidence to the tag commit and promotion PR;
6. the publisher uploads and verifies immutable public objects, reconciles Setup
   projections, updates non-authoritative feeds, and writes
   `releases.win-x64-stable.json` last as the visibility commit point;
7. public SHA-256, HTTP Range, and cache metadata checks complete before success.

There is no private pre-publication prefix, copied manifest digest, second
dispatch, or second release approval.

## Publication Contract

The release manifest records schema/protocol version, SemVer, tag, commit,
promotion PR when resolvable, workflow run/attempt, toolchain, dependency-lock
hash, packaged smoke result, and every artifact's path, size, type, and
SHA-256.

The publisher is a single globally serialized writer. It:

- verifies all local artifacts before the first remote mutation;
- creates versioned package, OCR, vector engine, and manifest objects with overwrite forbidden;
- accepts an existing immutable object only if the public bytes match;
- uses multipart/resumable upload with progress for large files;
- rejects a normal release older than the live canonical feed;
- snapshots every existing mutable feed and Setup projection under
  `published/publication-history/<tag>/<run-attempt-time>/`;
- updates the generated Setup name and `Xenix-Setup.exe`, then legacy/assets
  feeds, and finally the canonical JSON feed;
- verifies public hashes and Range behavior throughout.

OSS cannot atomically replace all mutable projections. A failure before the
canonical feed update leaves the previous release authoritative, although
intended-public unreferenced files or partially updated projections can exist.
The unchanged-tag retry deterministically converges only when the package
build is reproducible; packaging pins `SOURCE_DATE_EPOCH` to the tag commit
and normalizes archive mtimes for this reason. A conflicting immutable object
fails closed. Only after the failed writer has stopped and the tag is confirmed to be newer than the canonical version, use `pdm run release-publish --cleanup-orphans <tag>` to remove the unpublished manifest and its version-specific packages. Cleanup accepts legacy schema 3 and current schema 4 and retains content-addressed components because other versions can still reference them.

The bucket stays private by default. Anonymous read exposes only `published/*`.
Routine writes to that prefix outside the release/rollback writer are prohibited.
Directly uploaded version files can be guessed before the feed changes; this is
accepted because they are intended public artifacts and contain no user document
data.

## Vector component release gate

The schema 4 manifest requires exactly one `knowledge_vector_runtime`. The embedded catalog must match `dist/knowledge-vector/vector_catalog.json`. The ZIP filename contains its full SHA-256. Publish and verify the immutable archive at the release origin before updating Setup or feeds. Retain older archives through upgrades and rollback.

Packaged smoke uses the local candidate ZIP with the same verification and activation as a download. Before activation it exercises the base bundle, including Parquet terms, Excel, charts and document retrieval. After activation it writes a vector generation and checks the first search result.

The release recipe runs `pdm run smoke-package --verify-offline-reuse`. A second process reuses the first process's application home with an unavailable component source. It must produce fresh evidence of a successful vector query without installing the engine again.

## Native OCR Release Gate

The app package embeds only the native OCR catalog. The manifest admits the OCR
archive from its approved output root as a typed artifact and fails if catalog
and archive identity disagree.

The OCR catalog names its archive by runtime ID plus the archive's complete
SHA-256. The public object key is therefore content-addressed: separate build
bytes can coexist safely, while each packaged client remains bound to one exact
catalog hash.

Packaged smoke installs the already-built locked OCR generation offline, runs its native self-test and golden-image recognition through the spawned Knowledge worker, imports the image, derives bounded Units, reaches keyword lookup, and checks the recorded runtime generation.
The frozen Knowledge worker also imports a native-text PDF, DOCX, and PPTX, and retrieves text from the resulting Knowledge Units.
Native runtime verification runs the extracted worker from a foreign working
directory after the builder PaddleOCR checkout has been made unavailable, and scans
released binaries for real builder paths. Activation or a parser-helper exercise
alone is insufficient.

## GitHub Controls

Before enabling the workflow:

- protect `main` with pull-request-only changes, deletion/force-push prevention,
  and required check `Native CI`;
- protect `refs/tags/v*` from deletion and non-fast-forward updates;
- create the `native-release` Environment with a custom deployment policy that
  admits `v*` tags only and has no second required reviewer or wait timer;
- move the release variables/secrets below to `native-release`;
- remove the superseded release Environments after confirming no workflow refers
  to them.

Audit the effective repository controls after any ruleset or Environment change:

```powershell
pdm run release-controls-audit --repository xiaoland/Xenix
```

The audit is read-only and fails if the stable gate, main/tag immutability, ref
policy, Environment, or single-workflow contract drifts.

## Credentials and Configuration

Use the dedicated RAM AccessKey only in `native-release` Environment secrets.
Never place it in repository variables, client configuration, artifacts, or logs.
Replace the bucket placeholder in `aliyun-ram-policy.example.json`. Rotate on the
owner-approved cadence and immediately after suspected disclosure.

Required values:

- Secrets include `ALIYUN_ACCESS_KEY_ID`, `ALIYUN_ACCESS_KEY_SECRET`, and `XENIX_TRIAL_LOCK_STATE_SECRET`.
- Variables include `OSS_ENDPOINT`, `OSS_BUCKET`, `RELEASES_OSS_PUBLIC_URL`, `XENIX_TRIAL_LOCK_DAYS`, and `XENIX_TRIAL_PURCHASE_URL`.
- optional `XENIX_OTEL_*`, `OTEL_SDK_DISABLED`, and `OTEL_EXPORTER_*`
  values/secrets.

`RELEASES_OSS_PUBLIC_URL` is the native HTTPS bucket URL ending in `/published`.
The client feed and stable Setup URLs derive from it. The trial lock state secret and OTLP headers embedded in the package are extractable.

## Time and Evidence Budget

Measure controlled execution using the union of successful job intervals in the selected attempt. Count overlapping intervals once. Calendar time ends at the last job completion. Waiting for runners or an Environment, including gaps between jobs, counts as queue time.

For a retry, measure from that attempt's start and exclude inherited jobs completed before it. Changes to run metadata after completion must not extend the recorded duration.

| Boundary | Acceptance budget |
| --- | --- |
| Promotion Native CI | median `<= 12 min`, no qualifying run `> 15 min`, over at least five successes; queue time reported separately |
| Cold tag release to canonical feed | `<= 90 min` |
| Direct upload plus remote verification | `<= 30 min` |
| Interrupted-upload same-tag retry | `<= 70 min` |
| Mutable projections plus final verification | `<= 5 min` after immutable verification |
| Progress | transfer heartbeat at least every `60 s`; other active steps no more than `2 min` silent |
| Operator hands-on time | `<= 5 min` |

The workflow preserves its non-secret manifest, OCR and vector catalogs, and publication timing
evidence for 30 days; Actions logs record named phase/progress output. The
publication timing file records total publisher time and the interval from
verified immutable objects through final visibility verification. Retain the run
URL, tag, commit, promotion PR, run attempt, result, duration, manifest, and
rollback-history key as release evidence.

Generate the rolling controlled/calendar/queue report with:

```powershell
pdm run release-timings --repository xiaoland/Xenix
```

After the minimum samples exist, add `--strict` to fail unless both the Promotion
CI and cold Release controlled-time budgets pass.

## Failure and Rollback Boundary

A normal release never publishes an older version over a newer canonical feed.
Rollback is an exceptional, separately authorized restoration of one verified
publication-history snapshot through the exclusive writer, with the canonical
feed restored last. It does not delete package objects, move tags, downgrade
installed clients, or restore SQLite.

Before every client update apply, Xenix creates and verifies a database backup
under `%LOCALAPPDATA%\Xenix\state\update-backups` and retains the latest three.

## Windows acceptance

For this project, the owner has permanently authorized the following three checks together as an alternative to clean Windows 10 LTSC 2019 and current Windows 11 acceptance, including for packaging or runtime changes. No per-release exception is required.

1. Build the Windows candidate locally and run packaged smoke, including the base analysis and document workflows.
2. Verify offline component reuse in a fresh process with the same application home. Use `pdm run smoke-package --verify-offline-reuse` to cover these first two checks together.
3. Confirm the promotion's GitHub Windows Native CI succeeds for the reviewed tree.

Record which checks ran and any untested conditions. Clean systems remain useful for testing installation, update, uninstall, Unknown Publisher, SmartScreen and Defender. Report only observed behavior and keep the unsigned status explicit. The tag workflow still verifies the exact release commit and its artifacts.
