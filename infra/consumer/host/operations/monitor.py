"""Periodic one-shot job. Read the local OTLP spool and send only diagnostic fields to SLS."""
import json
import traceback
from pathlib import Path
import subprocess
import time

STATE = Path('/var/lib/xenix-monitor')
SPOOL = Path('/var/lib/xenix-otel')


def read(command):
    return subprocess.check_output(command, text=True, timeout=12).strip()


def query(sql):
    return read(['runuser', '-u', 'postgres', '--', 'psql', '-XAtq', '-v', 'ON_ERROR_STOP=1',
                 '-d', 'xenix', '-c', "SET TIME ZONE 'Asia/Shanghai'; SET statement_timeout='5s'; " + sql])


def healthy(unit, seconds):
    # A oneshot clears ExecMainExitTimestamp when its next process starts.
    # InactiveEnterTimestamp retains the last completion throughout that run.
    details = read(['systemctl', 'show', unit, '-p', 'InactiveEnterTimestampMonotonic', '-p', 'Result', '-p', 'ActiveState'])
    state = dict(line.split('=', 1) for line in details.splitlines())
    last = int(state['InactiveEnterTimestampMonotonic']) / 1e6
    age = time.monotonic() - last if last else None
    if state['Result'] == 'success' and age is not None and age < seconds:
        return True
    print('Unhealthy oneshot', unit, state, 'ageSeconds', age, 'limitSeconds', seconds)
    return False


def status():
    from cloud import cfg

    reader = not healthy('xenix-jsj@settle', 360)
    if Path('/var/lib/xenix-jsj-view/login-required').exists():
        print('Reader paused: login required')
        reader = True
    for retry in Path('/run').glob('xenix-jsj-retry-*'):
        print('Reader retry:', retry.name)
        reader = True
    # The latest base backup remains valid across host restarts.
    latest = read(['systemctl', 'show', 'xenix-basebackup.timer', '-p', 'LastTriggerUSec', '--value'])
    backup_ok = healthy('xenix-basebackup', 26 * 3600) or (
        bool(latest) and int(read(['date', '-d', latest, '+%s'])) > time.time() - 26 * 3600
        and read(['systemctl', 'show', 'xenix-basebackup', '-p', 'Result', '--value']) == 'success')
    ledger, archive, sms, cost, balance, stale = query("""
      SELECT
        EXISTS (SELECT FROM orders WHERE status='paid' AND "paidAt" < now()-interval '5 minutes')
        OR EXISTS (SELECT FROM reconciliation_items WHERE status='open')
        OR EXISTS (SELECT FROM ai_requests WHERE state='reserved' AND deadline < now()-interval '2 minutes')
        OR EXISTS (SELECT FROM ai_requests WHERE "finishedAt" > now()-interval '1 hour' AND
                     ("billingBasis" IN ('estimated','precharge') OR ("gatewayCharge" IS NOT NULL AND charged<>"gatewayCharge"))),
        current_setting('archive_mode') <> 'on' OR EXISTS (
           SELECT FROM pg_stat_archiver WHERE last_failed_time > coalesce(last_archived_time, '-infinity')),
        coalesce((SELECT attempts FROM provider_calls WHERE provider='sms' AND day=current_date::text),0),
        (SELECT coalesce(sum("providerCost"),0) FROM ai_requests WHERE "acceptedAt">=current_date),
        (SELECT min(amount) FROM (SELECT DISTINCT ON(provider) amount FROM ai_cost_snapshots
          WHERE scope='account' AND currency='CNY' AND "observedAt">now()-interval '3 hours' ORDER BY provider,"observedAt" DESC) b),
        NOT EXISTS (SELECT FROM ai_cost_snapshots WHERE scope='account' AND "observedAt">now()-interval '3 hours')
    """).split('|')
    return dict(Reader=reader, Ledger=ledger == 't', Archive=not backup_ok or archive == 't',
                Spend=int(sms) >= cfg['smsWarningDaily'] or float(cost) >= cfg['inferenceWarningDailyCny'],
                Provider=stale == 't' or bool(balance and float(balance) < cfg['balanceWarningCny']))


def events(record):
    from aliyun.log import LogItem

    for resource in record['resourceSpans']:
        for scope in resource['scopeSpans']:
            for span in scope['spans']:
                values = {a['key']: a['value'].get('stringValue', '') for a in
                          resource['resource']['attributes'] + span.get('attributes', [])}
                fields = dict(traceId=span['traceId'], spanId=span['spanId'], stage=span['name'],
                              revision=values['service.version'], result=values.get('xenix.result', '-'),
                              credits=values.get('xenix.charged', '-'),
                              durationMs=str((int(span['endTimeUnixNano'])-int(span['startTimeUnixNano']))//1_000_000))
                for key, field in [('gen_ai.request.model', 'model'), ('http.response.status_code', 'httpStatus'),
                                   ('xenix.turn', 'turn'), ('xenix.detail', 'detail')]:
                    if key in values:
                        fields[field] = values[key]
                yield LogItem(int(span['startTimeUnixNano']) // 1000000000, list(fields.items()))


def publish(auth):
    from cloud import cfg
    from aliyun.log import LogClient, PutLogsRequest

    api = LogClient('https://' + cfg['region'] + '-intranet.log.aliyuncs.com', *auth)
    cursor = STATE / 'offsets.json'
    old = json.loads(cursor.read_text()) if cursor.exists() else {}
    changed = {}
    total = 0
    for path in sorted(SPOOL.glob('traces*.jsonl')):
        with path.open('rb') as file:
            inode = str(path.stat().st_ino)
            if old.get(inode, 0) <= path.stat().st_size:
                file.seek(old.get(inode, 0))
            changed[inode] = file.tell()
            batch = []
            while line := file.readline():
                if not line.endswith(b'\n'):
                    break
                batch.extend(events(json.loads(line)))
                changed[inode] = file.tell()
                if len(batch) >= 256:
                    api.put_logs(PutLogsRequest(cfg['project'], cfg['logStore'], logitems=batch))
                    total += len(batch)
                    batch.clear()
            if batch:
                api.put_logs(PutLogsRequest(cfg['project'], cfg['logStore'], logitems=batch))
                total += len(batch)
    if old != changed:
        tmp = cursor.with_suffix('.new')
        tmp.write_text(json.dumps(changed))
        tmp.replace(cursor)
    return total


def report(auth, values):
    from cloud import cfg
    from aliyunsdkcore.auth.credentials import StsTokenCredential
    from aliyunsdkcore.client import AcsClient
    from aliyunsdkcore.request import CommonRequest

    client = AcsClient(region_id=cfg['region'], credential=StsTokenCredential(*auth))
    request = CommonRequest()
    request.set_protocol_type('https')
    request.set_domain('metrics.' + cfg['region'] + '.aliyuncs.com')
    request.set_version('2019-01-01')
    request.set_action_name('PutCustomMetric')
    request.set_method('POST')
    request.set_accept_format('json')
    for i, (name, value) in enumerate(values.items(), 1):
        item = dict(MetricName='Xenix' + name, GroupId='0', Type='0',
                    Dimensions=json.dumps(dict(service=cfg['service'])), Values=json.dumps(dict(value=int(value))))
        for key, v in item.items():
            request.add_body_params(f'MetricList.{i}.{key}', v)
    result = json.loads(client.do_action_with_exception(request))
    if str(result.get('Code')) != '200':
        raise RuntimeError('Metric upload rejected')


def run():
    from cloud import credentials

    auth = credentials()
    try:
        values = status()
    except Exception:
        traceback.print_exc()
        values = dict(Ledger=True)
    try:
        print('Spans exported', publish(auth))
        values['Delivery'] = False
    except Exception as exc:
        print('SLS export failed', type(exc).__name__, getattr(exc, 'get_error_code', lambda: '')())
        traceback.print_exc()
        values['Delivery'] = True
    print('Active warnings', [key for key, warning in values.items() if warning])
    report(auth, values)


if __name__ == '__main__':
    try:
        run()
    except Exception as exc:
        print('Monitor failure', type(exc).__name__, getattr(exc, 'error_code', ''))
        raise
