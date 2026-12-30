"""Publish application alarms and a missing-data alarm for the monitor itself."""
import json
import subprocess

from target import target, region


def put(action, group, **settings):
    service = 'xenix-' + target['name']
    config = target['alerts']
    rule = service + '-' + group
    resources = json.dumps([{'groupId': '0', 'dimension': 'service=' + service}], separators=(',', ':'))
    params = dict(RuleId=rule, RuleName=rule, MetricName='Xenix' + group, Resources=resources,
                  ContactGroups=','.join(config['contactGroups']), SilenceTime=config['silenceSeconds'], **settings)
    args = [item for key, value in params.items() for item in ('--' + key, str(value))]
    result = subprocess.check_output(['aliyun', 'cms', action, '--region', region, *args])
    if str(json.loads(result)['Code']) != '200':
        raise RuntimeError('Cannot configure ' + rule)
    print(rule)


def heartbeat():
    # PutCustomMetricRule does not expose NoDataPolicy.
    identity = json.loads(subprocess.check_output(['aliyun', 'sts', 'GetCallerIdentity', '--region', region]))
    put('PutResourceMetricRule', 'Heartbeat', Namespace='acs_customMetric_' + identity['AccountId'],
        Period=300, Interval=300, NoDataPolicy='INSUFFICIENT_DATA', **{
            'Escalations.Info.Statistics': 'Average', 'Escalations.Info.Times': 1,
            'Escalations.Info.ComparisonOperator': 'LessThanThreshold', 'Escalations.Info.Threshold': 1,
        })


def configure():
    for group in ('Reader', 'Ledger', 'Delivery', 'Archive', 'Provider', 'Spend'):
        put('PutCustomMetricRule', group, GroupId=0, Period=60, Statistics='Average',
            EvaluationCount=1, Level='INFO', ComparisonOperator='>', Threshold=0)
    heartbeat()


if __name__ == '__main__':
    configure()
