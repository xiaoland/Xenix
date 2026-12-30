import json
import os
choices = {
    'self-hosted': 'windows-2022',
    'consumer': 'windows-2022',
    'headless': 'ubuntu-24.04',
}
selected = os.environ['EDITION']
builds = [{'edition': name, 'os': runner} for name, runner in choices.items()
          if selected in ('all', name)]
with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
    print('builds=' + json.dumps(builds), file=output)
