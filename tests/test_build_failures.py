"""Tests for the failures view builder (scripts/build_failures.py)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_failures import (
    build_payload,
    run_date,
    scan_backfilled,
)


class TestRunDate:
    def test_utc_to_schedule_tz(self):
        # 16:43 UTC -> 09:43 America/Vancouver (UTC-7) same day
        assert run_date("2026-10-04T16:43:36Z", -7) == "2026-10-04"

    def test_late_utc_crosses_day(self):
        # 02:00 UTC -> 19:00 previous day in UTC-7
        assert run_date("2026-10-05T02:00:00Z", -7) == "2026-10-04"

    def test_bad_input(self):
        assert run_date("", -7) is None
        assert run_date("not-a-date", -7) is None


class TestScanBackfilled:
    def test_detects_flag(self, tmp_path):
        d = tmp_path / "_posts"
        d.mkdir()
        (d / "2026-09-14-daily-brief.md").write_text(
            "---\nlayout: post\nbackfilled: true\n---\n\nbody\n"
        )
        (d / "2026-09-15-daily-brief.md").write_text(
            "---\nlayout: post\n---\n\nbody\n"
        )
        out = scan_backfilled(d)
        assert "2026-09-14" in out
        assert "2026-09-15" not in out

    def test_missing_dir(self, tmp_path):
        assert scan_backfilled(tmp_path / "nope") == {}


class TestBuildPayload:
    def _commit(self, path):
        return {"hash": "abc12345", "short": "abc12345", "message": "Daily brief", "date": "", "url": "u"}

    def test_counts_and_linking(self):
        failed_runs = {
            "2026-10-04": {"url": "https://x/runs/1", "databaseId": 1, "createdAt": "2026-10-04T16:00:00Z"},
            "2026-10-03": {"url": "https://x/runs/2", "databaseId": 2, "createdAt": "2026-10-03T16:00:00Z"},
        }
        records = {
            "2026-10-04": {"status": "failed", "failed_stages": ["summarize"], "errors": ["boom"]},
        }
        backfilled = {"2026-10-04": ["docs/_posts/2026-10-04-daily-brief.md"]}
        payload = build_payload(
            failed_runs, records, backfilled,
            commit_lookup=self._commit,
            fix_lookup=lambda d: [{"hash": "fix", "short": "fix", "message": "fix " + d, "date": "", "url": "u"}],
        )
        assert payload["counts"]["failed"] == 2
        assert payload["counts"]["backfilled"] == 1
        assert payload["counts"]["failed_and_backfilled"] == 1
        assert payload["counts"]["failed_not_backfilled"] == ["2026-10-03"]

        day4 = next(d for d in payload["failed_dates"] if d["date"] == "2026-10-04")
        assert day4["backfilled"] is True
        assert day4["backfill_commit"]["short"] == "abc12345"
        assert day4["fix_commits"][0]["message"] == "fix 2026-10-04"
        assert day4["run_url"] == "https://x/runs/1"

        day3 = next(d for d in payload["failed_dates"] if d["date"] == "2026-10-03")
        assert day3["backfilled"] is False
        assert day3["backfill_commit"] is None
        assert day3["fix_commits"] == []

    def test_record_failed_without_github_run(self):
        payload = build_payload(
            {}, {"2026-10-05": {"status": "failed", "failed_stages": ["publish"]}}, {},
            commit_lookup=self._commit, fix_lookup=lambda d: [],
        )
        assert payload["counts"]["failed"] == 1
        assert payload["failed_dates"][0]["run_url"] is None


class TestBuildProblems:
    def test_failed_recovered_degraded_and_gh_only(self):
        from scripts.build_failures import build_problems

        records = [
            # Failed, then a later regular run the same day succeeded.
            {"target_date": "2026-12-07", "run_id": "2026-12-07-024303", "status": "failed",
             "failed_stages": ["summarize"], "errors": ["boom"]},
            {"target_date": "2026-12-07", "run_id": "2026-12-07-112352", "status": "success"},
            # Failed, only a later backfill run succeeded: still a failed day.
            {"target_date": "2026-11-26", "run_id": "2026-11-26-151612", "status": "failed",
             "failed_stages": ["translate_fa"]},
            {"target_date": "2026-11-26", "run_id": "2026-11-27-090000", "status": "success",
             "backfill": True},
            {"target_date": "2026-11-23", "run_id": "2026-11-23-100000", "status": "degraded",
             "degraded_stages": ["editorial"]},
            {"target_date": "2026-11-22", "run_id": "2026-11-22-100000", "status": "success"},
        ]
        failed_dates = [{"date": "2026-11-26", "backfilled": True, "backfill_commit": {"short": "abc"}}]
        gh = {
            "2026-11-26": {"url": "u1", "createdAt": "2026-11-26T22:16:12Z"},
            # No record at all (aborted before recording).
            "2026-10-05": {"url": "u2", "createdAt": "2026-10-05T16:00:00Z"},
        }
        rows = build_problems(failed_dates, gh, records)
        assert [(r["date"], r["kind"]) for r in rows] == [
            ("2026-12-07", "recovered"),
            ("2026-11-26", "failed"),
            ("2026-11-23", "degraded"),
            ("2026-10-05", "failed"),
        ]
        assert rows[0]["stages"] == ["summarize"] and rows[0]["errors"] == ["boom"]
        assert rows[1]["run_url"] == "u1" and rows[1]["backfilled"] is True
        assert rows[1]["backfill_commit"] == {"short": "abc"}
        assert rows[2]["stages"] == ["editorial"]
        assert rows[3]["run_url"] == "u2" and rows[3]["run_id"] == "2026-10-05-090000"

    def test_gh_only_failure_recovered_by_later_run(self):
        from scripts.build_failures import build_problems

        records = [{"target_date": "2026-10-05", "run_id": "2026-10-05-120000", "status": "success"}]
        gh = {"2026-10-05": {"url": "u", "createdAt": "2026-10-05T16:00:00Z"}}
        rows = build_problems([], gh, records)
        assert [r["kind"] for r in rows] == ["recovered"]
