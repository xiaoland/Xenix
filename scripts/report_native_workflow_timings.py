from __future__ import annotations

import argparse
import json
import statistics
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunTiming:
    run_id: int
    attempt: int
    url: str
    controlled_minutes: float
    calendar_minutes: float
    queue_minutes: float


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise RuntimeError("GitHub workflow timestamp is missing.")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise RuntimeError(f"Invalid GitHub workflow timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise RuntimeError("GitHub workflow timestamp is missing its timezone.")
    return parsed


def run_timing(record: dict[str, Any], jobs: list[dict[str, Any]]) -> RunTiming:
    created = _timestamp(record.get("createdAt"))
    started = _timestamp(record.get("startedAt"))
    run_id = record["databaseId"]
    attempt = record["attempt"]
    url = record.get("url")
    if not isinstance(url, str) or started < created:
        raise RuntimeError("GitHub workflow timing record is invalid.")

    # GitHub reuses completed jobs on a partial rerun, even on the attempt-specific
    # endpoint. Their run_attempt can be the new attempt but their times are old.
    intervals = []
    for job in jobs:
        if job["conclusion"] == "skipped":
            continue
        begin = _timestamp(job.get("started_at"))
        end = _timestamp(job.get("completed_at"))
        if end < begin:
            raise RuntimeError(f"Run {run_id} has a job ending before it started.")
        if attempt > 1 and end <= started:
            continue
        if begin < started:
            raise RuntimeError(f"Run {run_id} has a job straddling the attempt boundary.")
        intervals.append((begin, end))
    if not intervals:
        raise RuntimeError(f"Run {run_id} has no job times for attempt {attempt}.")

    # Parallel jobs count once. Initial and between-job waits remain visible as queue time.
    controlled = timedelta()
    last_end = started
    for begin, end in sorted(intervals):
        if end > last_end:
            controlled += end - max(begin, last_end)
            last_end = end
    calendar = last_end - (created if attempt == 1 else started)
    return RunTiming(
        run_id=run_id,
        attempt=attempt,
        url=url,
        controlled_minutes=controlled.total_seconds() / 60,
        calendar_minutes=calendar.total_seconds() / 60,
        queue_minutes=(calendar - controlled).total_seconds() / 60,
    )


def summarize(
    timings: list[RunTiming],
    *,
    required_samples: int,
    median_budget: float | None,
    maximum_budget: float,
) -> dict[str, Any]:
    controlled = [item.controlled_minutes for item in timings]
    sample_count = len(controlled)
    median = statistics.median(controlled) if controlled else None
    maximum = max(controlled) if controlled else None
    enough_samples = sample_count >= required_samples
    within_budget = (
        enough_samples
        and maximum is not None
        and maximum <= maximum_budget
        and (median_budget is None or (median is not None and median <= median_budget))
    )
    return {
        "sample_count": sample_count,
        "required_samples": required_samples,
        "median_controlled_minutes": round(median, 2) if median is not None else None,
        "maximum_controlled_minutes": round(maximum, 2) if maximum is not None else None,
        "median_budget_minutes": median_budget,
        "maximum_budget_minutes": maximum_budget,
        "enough_samples": enough_samples,
        "within_budget": within_budget,
        "runs": [
            {
                key: round(value, 2) if isinstance(value, float) else value
                for key, value in asdict(item).items()
            }
            for item in timings
        ],
    }


def _gh_json(root: Path, arguments: list[str]) -> Any:
    completed = subprocess.run(
        ["gh", *arguments],
        cwd=root,
        check=False,
        capture_output=True,
        encoding="utf-8",
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or f"exit code {completed.returncode}"
        raise RuntimeError(f"GitHub timing query failed: {detail}")
    return json.loads(completed.stdout)


def _successful_runs(
    root: Path,
    *,
    repository: str,
    workflow: str,
    limit: int,
    required_jobs: set[str] | None = None,
) -> list[RunTiming]:
    records = _gh_json(
        root,
        [
            "run",
            "list",
            "--repo",
            repository,
            "--workflow",
            workflow,
            "--all",
            "--status",
            "success",
            "--limit",
            str(limit),
            "--json",
            "databaseId,attempt,createdAt,startedAt,url",
        ],
    )
    if not isinstance(records, list):
        raise RuntimeError("GitHub workflow run response is invalid.")
    qualified = []
    for record in records:
        if not isinstance(record, dict):
            raise RuntimeError("GitHub workflow run record is invalid.")
        run_id = record.get("databaseId")
        attempt = record.get("attempt")
        if type(run_id) is not int or run_id < 1 or type(attempt) is not int or attempt < 1:
            raise RuntimeError("GitHub workflow run or attempt number is invalid.")
        # Pin the listed attempt and fetch all of our workflow's jobs in a single request.
        detail = _gh_json(
            root,
            [
                "api",
                f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
            ],
        )
        jobs = detail.get("jobs") if isinstance(detail, dict) else None
        if (
            not isinstance(jobs, list)
            or not jobs
            or len(jobs) != detail.get("total_count")
            or any(
                not isinstance(job, dict)
                or not isinstance(job.get("name"), str)
                or not isinstance(job.get("conclusion"), str)
                for job in jobs
            )
        ):
            raise RuntimeError(f"Run {run_id} attempt {attempt} has incomplete job data.")
        successful_names = {job["name"] for job in jobs if job["conclusion"] == "success"}
        if not required_jobs or required_jobs <= successful_names:
            qualified.append(run_timing(record, jobs))
    return qualified


def build_report(
    root: Path,
    *,
    repository: str,
    limit: int,
) -> dict[str, Any]:
    unavailable: dict[str, str] = {}
    try:
        promotion_runs = _successful_runs(
            root,
            repository=repository,
            workflow="native-ci.yml",
            limit=limit,
            required_jobs={"Native CI"},
        )
    except RuntimeError as exc:
        promotion_runs = []
        unavailable["promotion_ci"] = str(exc)
    try:
        release_runs = _successful_runs(
            root,
            repository=repository,
            workflow="native-release.yml",
            limit=limit,
        )
    except RuntimeError as exc:
        release_runs = []
        unavailable["native_release"] = str(exc)
    return {
        "schema_version": 2,
        "generated_at": datetime.now(UTC).isoformat(),
        "repository": repository,
        "definitions": {
            "controlled": "Union of job execution intervals in the successful attempt, excluding skipped and reused jobs.",
            "calendar": "From run creation (retry: attempt start) through the last job completion in that attempt.",
            "queue": "Calendar minus controlled time, including initial and between-job waits.",
        },
        "promotion_ci": summarize(
            promotion_runs,
            required_samples=5,
            median_budget=12,
            maximum_budget=15,
        ),
        "native_release": summarize(
            release_runs,
            required_samples=1,
            median_budget=None,
            maximum_budget=90,
        ),
        "unavailable": unavailable,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    if args.limit < 1 or args.limit > 100:
        raise RuntimeError("--limit must be between 1 and 100.")
    report = build_report(
        Path(__file__).resolve().parents[1],
        repository=args.repository,
        limit=args.limit,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.strict:
        accepted = (
            not report["unavailable"]
            and report["promotion_ci"]["within_budget"]
            and report["native_release"]["within_budget"]
        )
        return 0 if accepted else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
