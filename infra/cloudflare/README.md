# Xenix 的 Cloudflare 权威区

这里管理已有的 `xenix.cn` Zone。DNS 记录、Pages、Worker、邮件、域名注册和续费各自保留原有管理方式。不要再次创建 Zone，注册商侧 NS 不需要更换。

2026-12-27 从 Homelab 的 Cloudflare 状态迁入。独立的本地 backend 保留在管理机上，目录为 `~/.local/state/xenix/terraform/cloudflare/dns/`。其他机器先取得该受保护状态，不能初始化一份空状态后执行 apply。仓库不保存状态、真实 Zone ID 或令牌。

在本目录用有 Zone Read 权限的账号检查。写操作另需匹配的区域权限。不要启用 shell 跟踪或记录凭据。

```bash
(
  set -eo pipefail
  state_dir="$HOME/.local/state/xenix/terraform/cloudflare/dns"
  test -s "$state_dir/terraform.tfstate"
  token=$(wrangler auth token --json | python3 -c 'import json, sys; print(json.load(sys.stdin)["token"])')
  export CLOUDFLARE_API_TOKEN="$token"
  terraform init -input=false -backend-config="$state_dir/backend.hcl" -lockfile=readonly
  terraform validate
  terraform plan -detailed-exitcode -var-file="$state_dir/zone.tfvars.json"
)
```

预期计划无变化。若出现创建、替换或删除，先核对状态、账号及 Zone ID。迁移只使用导入和旧状态解绑，不执行远端资源删除。
