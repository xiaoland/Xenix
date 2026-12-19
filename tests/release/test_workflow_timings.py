from __future__ import annotations

from pathlib import Path

import pytest

from scripts import report_native_workflow_timings as timings


def _job(name: str, start: str, end: str) -> dict:
    return {"name": name, "conclusion": "success", "started_at": start, "completed_at": end}


def _run(**overrides: object) -> dict:
    return {
        "databaseId": 30263473671,
        "url": "https://github.com/xiaoland/Xenix/actions/runs/30263473671",
        "attempt": 1,
        "createdAt": "2026-07-27T11:50:34Z",
        "startedAt": "2026-07-27T11:50:34Z",
        "updatedAt": "2026-12-12T08:10:08Z",
        **overrides,
    }


def test_metadata_update_months_later_does_not_extend_the_run() -> None:
    jobs = [
        _job("Release Identity", "2026-07-27T11:50:37Z", "2026-07-27T11:50:54Z"),
        _job("Build, Verify, Publish", "2026-07-27T11:50:58Z", "2026-07-27T12:54:11Z"),
    ]
    result = timings.run_timing(_run(), jobs)
    assert result.controlled_minutes == 63.5
    assert result.calendar_minutes == pytest.approx(3817 / 60)
    assert result.queue_minutes == pytest.approx(7 / 60)


def test_retry_excludes_reused_job_even_when_github_labels_it_with_current_attempt() -> None:
    run = _run(attempt=4, createdAt="2026-08-17T14:05:49Z", startedAt="2026-08-18T03:58:08Z")
    jobs = [
        _job("Build, Verify, Publish", "2026-08-18T03:58:16Z", "2026-08-18T04:47:11Z"),
        _job("Release Identity", "2026-08-17T14:05:52Z", "2026-08-17T14:06:11Z"),
    ]
    result = timings.run_timing(run, [dict(job, run_attempt=4) for job in jobs])
    assert result.attempt == 4
    assert result.controlled_minutes == pytest.approx(2935 / 60)
    assert result.calendar_minutes == pytest.approx(2943 / 60)
    assert result.queue_minutes == pytest.approx(8 / 60)


def test_overlapping_jobs_count_once_and_idle_intervals_count_as_queue() -> None:
    run = _run(createdAt="2026-07-27T11:48:00Z", startedAt="2026-07-27T11:50:00Z")
    jobs = [
        _job("Native CI", "2026-07-27T12:00:00Z", "2026-07-27T12:01:00Z"),
        _job("Test B", "2026-07-27T11:52:00Z", "2026-07-27T11:55:00Z"),
        _job("Test A", "2026-07-27T11:51:00Z", "2026-07-27T11:54:00Z"),
        {"name": "Skipped", "conclusion": "skipped", "started_at": None, "completed_at": None},
    ]
    result = timings.run_timing(run, jobs)
    assert result.controlled_minutes == 5
    assert result.calendar_minutes == 13
    assert result.queue_minutes == 8


@pytest.mark.parametrize(
    ("durations", "median_budget", "maximum_budget"),
    [
        ([12, 12, 12.001, 13, 14], 12, 15),
        ([10, 10, 10, 10, 15.001], 12, 15),
        ([10, 10, 10, 10], 12, 15),
        ([90.001], None, 90),
    ],
)
def test_strict_budgets_reject_short_samples_and_tiny_overruns_before_rounding(
    durations: list[float], median_budget: int | None, maximum_budget: int
) -> None:
    runs = [
        timings.RunTiming(index, 1, "run-url", minutes, minutes, 0)
        for index, minutes in enumerate(durations, 1)
    ]
    report = timings.summarize(
        runs, required_samples=5 if median_budget else 1,
        median_budget=median_budget, maximum_budget=maximum_budget,
    )
    assert not report["within_budget"]


@pytest.mark.parametrize("problem", ["missing", "invalid", "truncated", "no-current-jobs"])
def test_incomplete_job_evidence_fails_the_affected_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, problem: str
) -> None:
    def query(root: Path, args: list[str]) -> object:
        if args[:2] == ["run", "list"]:
            return [_run(attempt=2)] if "native-release.yml" in args else []
        job = _job("Build, Verify, Publish", "2026-07-27T11:50:58Z", "2026-07-27T12:54:11Z")
        if problem == "missing":
            del job["completed_at"]
        elif problem == "invalid":
            job["started_at"] = "invalid"
        elif problem == "no-current-jobs":
            job.update(started_at="2026-07-26T11:50:58Z", completed_at="2026-07-26T12:54:11Z")
        return {"total_count": 2 if problem == "truncated" else 1, "jobs": [job]}

    monkeypatch.setattr(timings, "_gh_json", query)
    report = timings.build_report(tmp_path, repository="xiaoland/Xenix", limit=10)
    assert "native_release" in report["unavailable"]
    assert not report["native_release"]["within_budget"]


def test_report_queries_only_the_successful_attempt_and_keeps_budget_thresholds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    queries = []

    def query(root: Path, args: list[str]) -> object:
        queries.append(args)
        if args[:2] == ["run", "list"]:
            if "native-ci.yml" in args:
                return [_run(databaseId=i) for i in range(1, 7)]
            return [_run(databaseId=7, attempt=4)]
        name = "Native CI"
        if "/6/attempts/" in args[1]:
            name = "Other"
        elif "/7/attempts/4/jobs" in args[1]:
            name = "Build, Verify, Publish"
        jobs = [_job(name, "2026-07-27T11:51:00Z", "2026-07-27T12:03:00Z")]
        return {"total_count": len(jobs), "jobs": jobs}

    monkeypatch.setattr(timings, "_gh_json", query)
    report = timings.build_report(tmp_path, repository="xiaoland/Xenix", limit=10)
    assert len(queries) == 9
    assert any("/7/attempts/4/jobs" in args[1] for args in queries)
    assert report["unavailable"] == {}
    assert report["promotion_ci"]["sample_count"] == 5
    assert report["promotion_ci"]["within_budget"]
    assert report["native_release"]["runs"][0]["attempt"] == 4
    assert report["native_release"]["within_budget"]
    assert report["native_release"]["maximum_budget_minutes"] == 90
    assert report["promotion_ci"]["median_budget_minutes"] == 12
    assert report["promotion_ci"]["maximum_budget_minutes"] == 15
