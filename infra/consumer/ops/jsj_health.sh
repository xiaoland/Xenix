#!/bin/bash
# Send to ops/remote.py. No browser activation, credentials, raw transaction data or user IDs.
set -euo pipefail
grep -Fqx 'AUTH_PUBLIC_ORIGIN=https://@@API_DOMAIN@@' /etc/xenix/backend.env
faults=0
warn() { echo "WARN $*"; faults=1; }
systemctl is-active --quiet xenix-jsj.timer || warn '查单定时器未运行'
systemctl is-active --quiet xenix-jsj-viewer.socket || warn '浏览器本地连接未就绪'
[[ ! -e /var/lib/xenix-jsj-view/login-required ]] || warn '查单已暂停，检查授权或访问限制'
if compgen -G '/run/xenix-jsj-retry-*' >/dev/null;then warn '有表单正在退避重试';fi
last=$(systemctl show xenix-jsj@settle -p InactiveEnterTimestamp --value)
result=$(systemctl show xenix-jsj@settle -p Result --value)
echo "查单最近结束时间 $last  结果 $result"
if [[ -z $last || $result != success ]];then
  warn '最近一次查单未成功或尚无记录'
elif (( EPOCHSECONDS - $(date -d "$last" +%s) >= 360 ));then
  warn '超过 6 分钟没有完成新一轮本地订单检查'
fi
systemctl show xenix-jsj-viewer -p MainPID -p ActiveState -p NRestarts -p MemoryCurrent -p MemoryHigh -p MemoryMax -p TasksCurrent -p TasksMax
group=$(systemctl show xenix-jsj-viewer -p ControlGroup --value)
if [[ -n "$group" && -r "/sys/fs/cgroup$group/memory.pressure" ]]; then
  echo "浏览器内存等待占比（最近 10、60、300 秒）"
  cat "/sys/fs/cgroup$group/memory.pressure"
  grep -E '^(high|max|oom_kill) ' "/sys/fs/cgroup$group/memory.events"
fi
awk '/^MemAvailable:/ {printf "主机可用内存 %.0f MiB\n", $2/1024}' /proc/meminfo
journalctl -u xenix-jsj-viewer -u xenix-jsj@settle -u xenix-jsj@verify --since '-1 hour' --no-pager -o cat |
  awk '/^JSJ_BROWSER ready/{starts++} /^JSJ_PAGE action=open/{opened++} /^JSJ_PAGE action=(button|reload)/{refreshed++}
       /^JSJ settle recent=unchanged/{skips++} /^JSJ_ALERT/{alerts++}
       END {printf "近一小时，含复核任务：启动 %d 次，打开 %d 次，原页刷新 %d 次，跳过深扫 %d 次，告警 %d 次\n",starts,opened,refreshed,skips,alerts}'
stats=$(runuser -u xenix -- psql -XAtq -d xenix -v ON_ERROR_STOP=1 <<'SQL'
BEGIN READ ONLY;
SELECT count(*) FILTER (WHERE status IN ('pending_payment','closing')),
       count(*) FILTER (WHERE status='closed' AND "nextCheck"<=now()),
       count(*) FILTER (WHERE status='paid'),
       (SELECT count(*) FROM reconciliation_items WHERE channel='jinshuju' AND status='open'),
       count(*) FILTER (WHERE status='fulfilled' AND (SELECT count(*) FROM credit_lots l
         WHERE l."sourceType"='order' AND l."sourceRef"=o.id::text AND l."accountId"=o."accountId" AND l.bucket='purchase')<>1)
FROM orders o WHERE channel='jinshuju';
COMMIT;
SQL
)
IFS='|' read -r pending old unfulfilled issues mismatch <<< "$stats"
echo "待收款或关闭中 $pending  到期复核 $old  实付未履约 $unfulfilled  未结差异 $issues  积分批次异常 $mismatch"
if (( unfulfilled + issues + mismatch ));then warn '存在账务异常，按订单快照核对，勿直接补发';fi
exit "$faults"
