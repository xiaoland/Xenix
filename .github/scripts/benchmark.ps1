param([ValidateSet("service", "prepare", "run", "qualify", "cleanup")][string]$Step)
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

switch ($Step) {
    "service" {
        if ($env:SERVICE_SELECTOR.Contains('..') -or $env:SERVICE_SELECTOR -notmatch '^tests/[A-Za-z0-9_./-]+\.py(?:::[A-Za-z0-9_]+)?$') {
          throw "service_selector must name one test module or test node under tests/."
        }
        pdm run pytest --direct $env:SERVICE_SELECTOR -q
    }
    "prepare" {
        if ([string]::IsNullOrWhiteSpace($env:SUBJECT_SETTINGS_JSON)) {
          throw "XENIX_AGENT_BENCHMARK_LLM_SETTINGS_JSON is required."
        }
        $utf8 = [System.Text.UTF8Encoding]::new($false)
        $subjectPath = Join-Path $env:RUNNER_TEMP "agent-subject-settings.json"
        [System.IO.File]::WriteAllText($subjectPath, $env:SUBJECT_SETTINGS_JSON, $utf8)
        "AGENT_SUBJECT_SETTINGS_PATH=$subjectPath" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
        if (-not [string]::IsNullOrWhiteSpace($env:EMBEDDING_SETTINGS_JSON)) {
          $embeddingPath = Join-Path $env:RUNNER_TEMP "agent-embedding-settings.json"
          [System.IO.File]::WriteAllText($embeddingPath, $env:EMBEDDING_SETTINGS_JSON, $utf8)
          "AGENT_EMBEDDING_SETTINGS_PATH=$embeddingPath" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
        }
        if (-not [string]::IsNullOrWhiteSpace($env:JUDGE_SETTINGS_JSON)) {
          $judgePath = Join-Path $env:RUNNER_TEMP "agent-judge-settings.json"
          [System.IO.File]::WriteAllText($judgePath, $env:JUDGE_SETTINGS_JSON, $utf8)
          "AGENT_JUDGE_SETTINGS_PATH=$judgePath" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
        }
        $reportDirectory = Join-Path $env:RUNNER_TEMP "agent-harness-reports"
        New-Item -ItemType Directory -Path $reportDirectory | Out-Null
        "AGENT_REPORT_DIRECTORY=$reportDirectory" | Out-File -FilePath $env:GITHUB_ENV -Append -Encoding utf8
    }
    "run" {
        if ($env:BENCHMARK_SELECTOR -notmatch '^tests/e2e/agent_harness/test_[A-Za-z0-9_]+\.py(?:::[A-Za-z0-9_]+)?$') {
          throw "benchmark_selector must name one Agent benchmark module or test node."
        }
        if ($env:HARNESS_VARIANT -notmatch '^[A-Za-z0-9_.-]{1,96}$') {
          throw "harness_variant is invalid."
        }
        $benchmarkArgs = @(
          $env:BENCHMARK_SELECTOR,
          "--llm-settings", $env:AGENT_SUBJECT_SETTINGS_PATH,
          "--output-dir", $env:AGENT_REPORT_DIRECTORY,
          "--harness-variant", $env:HARNESS_VARIANT,
          "-q"
        )
        if (-not [string]::IsNullOrWhiteSpace($env:SUBJECT_MODEL)) {
          $benchmarkArgs += @("--model", $env:SUBJECT_MODEL)
        }
        if (-not [string]::IsNullOrWhiteSpace($env:AGENT_EMBEDDING_SETTINGS_PATH)) {
          $benchmarkArgs += @("--embedding-settings", $env:AGENT_EMBEDDING_SETTINGS_PATH)
        }
        if (-not [string]::IsNullOrWhiteSpace($env:AGENT_JUDGE_SETTINGS_PATH)) {
          $benchmarkArgs += @("--judge-llm-settings", $env:AGENT_JUDGE_SETTINGS_PATH)
        }
        pdm run benchmark-agent-harness -- @benchmarkArgs
    }
    "qualify" {
        $reports = @(Get-ChildItem -LiteralPath $env:AGENT_REPORT_DIRECTORY -Filter "*.json" -File)
        if ($reports.Count -ne 1) {
          throw "A one-cell characterization must persist exactly one report."
        }
        $decisionPath = Join-Path $env:AGENT_REPORT_DIRECTORY "characterization-decision.json"
        pdm run benchmark-agent-harness-evaluate -- characterize $reports[0].FullName --output $decisionPath
    }
    "cleanup" {
        Remove-Item -LiteralPath (Join-Path $env:RUNNER_TEMP "agent-subject-settings.json") -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $env:RUNNER_TEMP "agent-embedding-settings.json") -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Join-Path $env:RUNNER_TEMP "agent-judge-settings.json") -Force -ErrorAction SilentlyContinue
    }
}
