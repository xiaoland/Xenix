"""Update the application alarms through CMS's custom-metrics API."""
import json
import subprocess

from target import target, region


def configure():
    service = 'xenix-' + target['name']
    config = target['alerts']
    for group in ('Reader', 'Ledger', 'Delivery', 'Archive', 'Provider', 'Spend'):
        rule = service + '-' + group
        resources = json.dumps([{'groupId': 0, 'dimension': 'service=' + service}], separators=(',', ':'))
        params = dict(RuleId=rule, RuleName=rule, MetricName='Xenix' + group, GroupId=0,
                      ContactGroups=','.join(config['contactGroups']), Resources=resources,
                      Period=60, Statistics='Average', EvaluationCount=1, Level='INFO',
                      ComparisonOperator='>', Threshold=0, SilenceTime=config['silenceSeconds'])
        args = [item for key, value in params.items() for item in ('--' + key, str(value))]
        result = subprocess.check_output(['aliyun', 'cms', 'PutCustomMetricRule', '--region', region, *args])
        if str(json.loads(result)['Code']) != '200':
            raise RuntimeError('Cannot configure ' + rule)
        print(rule)


if __name__ == '__main__':
    configure()
