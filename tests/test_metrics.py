"""Tests for the dashboard metrics stage and backfill inputs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import stages.metrics as metrics_module
from stages.source_stats import read_source_stats
from stages.metrics import (
    append_run_record,
    build_run_record,
    count_entries,
    count_links,
    day_status,
    latest_by_date,
    load_run_records,
    read_audit,
    read_bias_counts,
    recompute_totals,
    run_metrics,
)

POST = """\
**Key development:** Something happened.

<details markdown="block">
<summary markdown="span">**One.** Why. *(BBC)*</summary>

Sources: [BBC](https://b.co) \\| [NPR](https://n.co)

</details>

<details markdown="block">
<summary markdown="span">**Two.** Why. *(AJ)*</summary>

Sources: [AJ](https://a.co)

</details>
"""


class TestCounting:
    def test_count_entries(self):
        assert count_entries(POST) == 2
        assert count_entries("No significant developments reported today.") == 0

    def test_count_links_unique(self):
        # b.co, n.co, a.co -> 3 unique
        assert count_links(POST) == 3


class TestDayStatus:
    def test_success(self):
        meta = {"stages": {"summarize": {"status": "completed"}}}
        assert day_status(meta) == ("success", [], [])

    def test_failed_critical(self):
        meta = {"stages": {"publish": {"status": "failed"}}}
        status, failed, degraded = day_status(meta)
        assert status == "failed" and failed == ["publish"]

    def test_degraded_non_critical(self):
        meta = {"stages": {"editorial": {"status": "failed"}}}
        status, failed, degraded = day_status(meta)
        assert status == "degraded" and failed == ["editorial"]

    def test_degraded_flag(self):
        meta = {"stages": {"editorial": {"status": "completed", "degraded": True}}}
        status, _, degraded = day_status(meta)
        assert status == "degraded" and degraded == ["editorial"]


class TestTotals:
    def _day(self, date, posted=1, links=1, en=True, fa=True, subs=None, recipients=None, status="success"):
        emails = {
            "en": {"sent": True, "recipients": recipients},
            "fa": {"sent": True, "recipients": None},
        }
        return {
            "date": date, "posted": posted, "posted_en": posted, "posted_fa": 0,
            "links": links, "processed": None, "included": None,
            "en": en, "fa": fa, "emails": emails, "subscribers": subs,
            "status": status, "empty": False,
        }

    def test_sums_and_nulls(self):
        days = [
            self._day("2026-10-01", posted=2, links=4, subs=10),
            self._day("2026-10-02", posted=3, links=5, subs=12, recipients=10),
        ]
        totals = recompute_totals(days, joins={"distinct_emails": 99})
        assert totals["days_running"] == 2
        assert totals["posted"] == 5
        assert totals["links"] == 9
        assert totals["processed"] is None  # no known values
        assert totals["subscribers_current"] == 12
        assert totals["subscribers_peak"] == 12
        assert totals["subscribers_total_ever"] == 99
        assert totals["deliveries"] == 10
        assert totals["emails_total"] == 4

    def test_days_running_spans_gaps(self):
        days = [self._day("2026-09-01"), self._day("2026-09-10")]
        assert recompute_totals(days, None)["days_running"] == 10

    def test_rates(self):
        days = [self._day("2026-10-01", posted=2), self._day("2026-10-02", posted=4)]
        totals = recompute_totals(days, None)
        assert totals["rates"]["posted"]["per_day"] == 3.0
        assert totals["rates"]["posted"]["per_week"] == 21.0
        assert totals["rates"]["posted"]["per_month"] == round(3.0 * 30.44, 1)
        assert totals["rates"]["processed"]["per_day"] is None

    def test_entries_per_brief(self):
        totals = recompute_totals([self._day("2026-10-01", posted=2)], None)
        assert totals["entries_per_brief_en"] == 2.0


class TestRunMetrics:
    def _setup(self, tmp_path, sample_config):
        date = "2026-10-06"
        run_dir = tmp_path / f"{date}-090000"
        (run_dir / "audit").mkdir(parents=True)
        (run_dir / "run_meta.json").write_text(json.dumps({
            "run_id": f"{date}-090000",
            "items_fetched": 292,
            "items_included": 33,
            "total_duration_s": 120.0,
            "models_used": ["longcat-2.5-preview-free"],
            "stages": {"summarize": {"status": "completed"}},
        }))
        site = tmp_path / "site"
        (site / "_posts").mkdir(parents=True)
        (site / "_fa_posts").mkdir(parents=True)
        (site / "_posts" / f"{date}-daily-brief.md").write_text(POST)
        (site / "_fa_posts" / f"{date}-daily-brief.md").write_text(POST)

        ledger = tmp_path / "ledger.json"
        ledger.write_text(json.dumps({
            date: {"en": {"broadcast_id": "x", "recipients": 42}}
        }))
        streak = tmp_path / "streak.json"
        streak.write_text(json.dumps({"history": [{"date": date, "empty": False}]}))

        config = sample_config.model_copy(deep=True)
        config.publish["site_dir"] = str(site)
        config.mailer["sent_state_file"] = str(ledger)
        config.empty_brief["state_file"] = str(streak)
        config.metrics["dashboard_file"] = str(tmp_path / "dashboard.json")
        config.metrics["db_file"] = str(tmp_path / "run_metrics.jsonl")
        return date, run_dir, config

    def test_writes_dashboard(self, tmp_path, monkeypatch, sample_config):
        date, run_dir, config = self._setup(tmp_path, sample_config)
        monkeypatch.setattr(metrics_module, "_git_commit_file", lambda *a, **k: None)
        monkeypatch.setattr(metrics_module, "audience_count", lambda *a, **k: 42)
        monkeypatch.setattr(metrics_module, "subscribe_joins", lambda *a, **k: {"distinct_emails": 500})

        result = run_metrics(str(run_dir), config, None, None)

        assert result["status"] == "completed"
        data = json.loads((tmp_path / "dashboard.json").read_text())
        assert len(data["days"]) == 1
        day = data["days"][0]
        assert day["date"] == date
        assert day["posted"] == 2  # English only; FA is a translation
        assert day["posted_en"] == 2 and day["posted_fa"] == 2
        assert day["processed"] == 292
        assert day["emails"]["en"]["recipients"] == 42
        assert data["totals"]["subscribers_current"] == 84  # 42 + 42
        assert data["totals"]["subscribers_total_ever"] == 500

    def test_rerun_is_idempotent(self, tmp_path, monkeypatch, sample_config):
        _, run_dir, config = self._setup(tmp_path, sample_config)
        monkeypatch.setattr(metrics_module, "_git_commit_file", lambda *a, **k: None)
        monkeypatch.setattr(metrics_module, "audience_count", lambda *a, **k: None)
        monkeypatch.setattr(metrics_module, "subscribe_joins", lambda *a, **k: None)

        run_metrics(str(run_dir), config, None, None)
        run_metrics(str(run_dir), config, None, None)

        data = json.loads((tmp_path / "dashboard.json").read_text())
        assert len(data["days"]) == 1

    def test_disabled_skips(self, tmp_path, sample_config):
        _, run_dir, config = self._setup(tmp_path, sample_config)
        config.metrics["enabled"] = False
        assert run_metrics(str(run_dir), config, None, None) == {"status": "skipped"}


class TestAuditTokens:
    def test_aggregates_by_stage(self, tmp_path):
        run_dir = tmp_path / "run"
        (run_dir / "audit").mkdir(parents=True)
        lines = [
            {"stage": "filter", "tokens_in": 100, "tokens_out": 20, "tokens_thinking": 5, "model": "m1"},
            {"stage": "filter", "tokens_in": 50, "tokens_out": 10, "tokens_thinking": 0, "model": "m1"},
            {"stage": "summarize", "tokens_in": 200, "tokens_out": 80, "model": "m2"},
        ]
        (run_dir / "audit" / "llm_calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in lines) + "\n"
        )
        audit = read_audit(str(run_dir))
        assert audit["by_stage"]["filter"] == {
            "input": 150, "output": 30, "thinking": 5, "calls": 2, "cost_usd": 0.0
        }
        assert audit["total"] == {
            "input": 350, "output": 110, "thinking": 5, "calls": 3, "cost_usd": 0.0
        }
        assert set(audit["models"]) == {"m1", "m2"}

    def test_missing_file(self, tmp_path):
        assert read_audit(str(tmp_path / "run"))["total"]["calls"] == 0

    def test_aggregates_cost_by_stage_and_model(self, tmp_path):
        run_dir = tmp_path / "run"
        (run_dir / "audit").mkdir(parents=True)
        lines = [
            {"stage": "filter", "tokens_in": 100, "tokens_out": 20, "tokens_thinking": 0,
             "model": "deepseek-v4.1-flash", "cost_usd": 0.02},
            {"stage": "filter", "tokens_in": 50, "tokens_out": 10, "tokens_thinking": 0,
             "model": "deepseek-v4.1-flash", "cost_usd": 0.01},
            {"stage": "summarize", "tokens_in": 200, "tokens_out": 80,
             "model": "longcat-2.5-preview-free", "cost_usd": 0.0},
        ]
        (run_dir / "audit" / "llm_calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in lines) + "\n"
        )
        audit = read_audit(str(run_dir))
        assert audit["cost_by_stage"]["filter"] == pytest.approx(0.03)
        assert audit["cost_by_model"]["deepseek-v4.1-flash"] == pytest.approx(0.03)
        assert audit["total_cost"] == pytest.approx(0.03)
        assert audit["by_stage"]["filter"]["cost_usd"] == pytest.approx(0.03)

    def test_read_audit_tolerates_missing_cost(self, tmp_path):
        run_dir = tmp_path / "run"
        (run_dir / "audit").mkdir(parents=True)
        (run_dir / "audit" / "llm_calls.jsonl").write_text(
            json.dumps({"stage": "filter", "tokens_in": 1, "tokens_out": 1, "model": "m"}) + "\n"
        )
        audit = read_audit(str(run_dir))
        assert audit["total_cost"] == 0.0
        assert "filter" in audit["cost_by_stage"]

    def test_aggregates_failovers(self, tmp_path):
        run_dir = tmp_path / "run"
        (run_dir / "audit").mkdir(parents=True)
        lines = [
            {"stage": "filter", "tokens_in": 1, "tokens_out": 1, "model": "m2",
             "failed_over_from": ["m1"]},
            {"stage": "filter", "tokens_in": 1, "tokens_out": 1, "model": "m2",
             "failed_over_from": ["m1"]},
        ]
        (run_dir / "audit" / "llm_calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in lines) + "\n"
        )
        assert read_audit(str(run_dir))["failovers"] == {"m1": 2}


class TestRunRecord:
    def test_builds_funnel_and_tokens(self):
        meta = {
            "run_id": "2026-10-06-090000",
            "items_fetched": 292,
            "items_included": 33,
            "total_duration_s": 120.0,
            "stages": {
                "fetch": {"status": "completed", "duration_s": 10},
                "summarize": {"status": "completed", "duration_s": 5},
                "publish": {"status": "failed", "error": "boom"},
            },
        }
        audit = {"by_stage": {"summarize": {"input": 1, "output": 2, "thinking": 0, "calls": 1}},
                 "models": ["m"], "total": {"input": 1, "output": 2, "thinking": 0, "calls": 1}}
        rec = build_run_record(
            "2026-10-06", run_meta=meta, en_post=POST, fa_post=None,
            ledger={}, subscribers={"en": 10, "fa": 5}, audit=audit,
        )
        assert rec["status"] == "failed"
        assert rec["funnel"]["fetched"] == 292
        assert rec["funnel"]["included"] == 33
        assert rec["posted_en"] == 2
        assert rec["subscribers"] == 15
        assert rec["tokens"]["total"]["input"] == 1
        assert [s["name"] for s in rec["stages"]] == ["fetch", "summarize", "publish"]


class TestRunDb:
    def test_append_and_replace_by_run_id(self, tmp_path):
        db = str(tmp_path / "run_metrics.jsonl")
        append_run_record(db, {"run_id": "r1", "target_date": "2026-10-01", "posted": 1})
        append_run_record(db, {"run_id": "r2", "target_date": "2026-10-02", "posted": 2})
        append_run_record(db, {"run_id": "r1", "target_date": "2026-10-01", "posted": 9})
        records = load_run_records(db)
        assert len(records) == 2
        assert next(r for r in records if r["run_id"] == "r1")["posted"] == 9

    def test_latest_by_date(self):
        records = [
            {"run_id": "2026-10-01-080000", "target_date": "2026-10-01"},
            {"run_id": "2026-10-01-200000", "target_date": "2026-10-01"},
        ]
        latest = latest_by_date(records)
        assert latest["2026-10-01"]["run_id"] == "2026-10-01-200000"

    def test_token_totals_in_recompute(self):
        days = [
            {"date": "2026-10-01", "posted": 1, "posted_en": 1, "posted_fa": 0, "links": 1,
             "en": True, "fa": False, "emails": {}, "subscribers": None, "status": "success",
             "empty": False, "processed": None, "included": None,
             "tokens": {"input": 100, "output": 20, "thinking": 5, "calls": 2}},
        ]
        totals = recompute_totals(days, None)
        assert totals["tokens_input"] == 100
        assert totals["tokens_total"] == 125
        assert totals["rates"]["tokens_total"]["per_day"] == 125.0

    def test_status_and_bias_totals(self):
        days = [{
            "date": "2026-10-01", "posted": 2, "posted_en": 2, "posted_fa": 0, "links": 2,
            "en": True, "fa": False, "emails": {}, "subscribers": None, "status": "success",
            "empty": False, "processed": None, "included": None,
            "tokens": {"input": None, "output": None, "thinking": None, "calls": None},
            "new_stories": 5, "continuations": 3, "developments": 1, "biases": 2,
        }]
        totals = recompute_totals(days, None)
        assert totals["new_stories"] == 5
        assert totals["continuations"] == 3
        assert totals["developments"] == 1
        assert totals["biases"] == 2
        assert totals["rates"]["new_stories"]["per_day"] == 5.0

    def test_average_uses_known_days_and_estimates(self):
        days = [
            {"date": "2026-10-01", "posted": 2, "posted_en": 2, "posted_fa": 0, "links": 1,
             "en": True, "fa": False, "emails": {}, "subscribers": None, "status": "success",
             "empty": False, "processed": 100, "included": 10,
             "tokens": {"input": None, "output": None, "thinking": None, "calls": None}},
            {"date": "2026-10-02", "posted": 4, "posted_en": 4, "posted_fa": 0, "links": 1,
             "en": True, "fa": False, "emails": {}, "subscribers": None, "status": "success",
             "empty": False, "processed": None, "included": None,
             "tokens": {"input": None, "output": None, "thinking": None, "calls": None}},
        ]
        totals = recompute_totals(days, None)
        # processed is known on 1 of the 2 days
        assert totals["rates"]["processed"]["days"] == 1
        assert totals["rates"]["processed"]["per_day"] == 100.0
        assert totals["rates"]["processed"]["estimated_total"] == 200
        # posted is known on both days
        assert totals["rates"]["posted"]["days"] == 2
        assert totals["rates"]["posted"]["estimated_total"] == 6


class TestCost:
    def test_run_record_carries_cost_when_calls_recorded(self):
        meta = {
            "run_id": "r",
            "stages": {},
            "total_cost_usd": 0.1234,
        }
        audit = {"by_stage": {}, "models": ["m"], "total": {"calls": 2}}
        rec = build_run_record(
            "2026-10-06", run_meta=meta, en_post=None, fa_post=None,
            ledger={}, subscribers={}, audit=audit,
        )
        assert rec["cost_usd"] == 0.1234

    def test_run_record_no_calls_has_null_cost(self):
        """A run with no LLM calls has no cost data, not a recorded $0."""
        meta = {"run_id": "r", "stages": {}, "total_cost_usd": 0.0}
        rec = build_run_record(
            "2026-10-06", run_meta=meta, en_post=None, fa_post=None,
            ledger={}, subscribers={}, audit={},
        )
        assert rec["cost_usd"] is None

    def test_zero_call_day_excluded_from_cost_days(self):
        """An aborted fetch-run must not dilute the per-cost-day average."""
        days = [
            {"date": "2026-10-01", "cost_usd": 0.4, "posted": 1, "posted_en": 1,
             "posted_fa": 0, "links": 1, "en": True, "fa": False, "emails": {},
             "subscribers": None, "status": "success", "empty": False,
             "processed": None, "included": None},
            {"date": "2026-10-02", "cost_usd": None, "posted": 0, "posted_en": 0,
             "posted_fa": 0, "links": 0, "en": True, "fa": False, "emails": {},
             "subscribers": None, "status": "failed", "empty": False,
             "processed": None, "included": None},
        ]
        totals = recompute_totals(days, None)
        # Only the priced day counts (0.4), not a diluted 0.2 average.
        assert totals["days_with_cost"] == 1
        assert totals["cost_per_day_over_cost_days"] == 0.4
        assert totals["cost_projected"] == 0.8  # 0.4/day * 2 running days

    def test_totals_sum_cost(self):
        days = [
            {"date": "2026-10-01", "cost_usd": 0.1, "posted": 1, "posted_en": 1,
             "posted_fa": 0, "links": 1, "en": True, "fa": False, "emails": {},
             "subscribers": None, "status": "success", "empty": False,
             "processed": None, "included": None},
            {"date": "2026-10-02", "cost_usd": 0.2, "posted": 1, "posted_en": 1,
             "posted_fa": 0, "links": 1, "en": True, "fa": False, "emails": {},
             "subscribers": None, "status": "success", "empty": False,
             "processed": None, "included": None},
        ]
        totals = recompute_totals(days, None)
        assert round(totals["cost_usd"], 4) == 0.3
        assert round(totals["rates"]["cost_usd"]["per_day"], 4) == 0.15

    def test_cost_estimated_total_keeps_four_decimals(self):
        """The extrapolated cost estimate is sub-dollar and must not round to 0."""
        days = [
            {"date": "2026-10-01", "cost_usd": 0.1234},
            {"date": "2026-10-02", "cost_usd": 0.2},
        ]
        totals = recompute_totals(days, None)
        # days_running = 2, per_day = 0.1617, estimate = 0.3234 (not 0).
        assert totals["rates"]["cost_usd"]["estimated_total"] == 0.3234


class TestBiasCounts:
    def test_counts_by_date(self, tmp_path):
        path = tmp_path / "source_biases.json"
        path.write_text(json.dumps({
            "src": {"biases": [
                {"date_added": "2026-10-01"},
                {"date_added": "2026-10-01"},
                {"date_added": "2026-10-02"},
            ]}
        }))
        counts = read_bias_counts(str(path))
        assert counts["2026-10-01"] == 2
        assert counts["2026-10-02"] == 1

    def test_missing_file(self, tmp_path):
        assert read_bias_counts(str(tmp_path / "nope.json")) == {}


class TestSubscriberSplit:
    def test_split_current(self):
        def day(date, total, en, fa):
            return {
                "date": date, "subscribers": total, "subscribers_en": en,
                "subscribers_fa": fa, "posted": 1, "posted_en": 1, "posted_fa": 0,
                "links": 1, "en": True, "fa": False, "emails": {},
                "status": "success", "empty": False, "processed": None, "included": None,
            }

        totals = recompute_totals(
            [day("2026-10-01", 7, 6, 1), day("2026-10-02", 9, 8, 1)], None
        )
        assert totals["subscribers_current"] == 9
        assert totals["subscribers_en_current"] == 8
        assert totals["subscribers_fa_current"] == 1


class TestCostAndSources:
    def test_run_record_carries_sources_and_cost(self, tmp_path):
        run_dir = tmp_path / "2026-10-13-090000"
        (run_dir / "audit").mkdir(parents=True)
        (run_dir / "source_stats.json").write_text(json.dumps({
            "aljazeera": {"fetched": 25, "down": False, "prefilter_passed": 1, "included": 0, "posted": 0},
            "bbc": {"fetched": 35, "down": False, "prefilter_passed": 7, "included": 5, "posted": 3},
        }))
        meta = {"run_id": "r", "stages": {}, "total_cost_usd": 0.12}
        audit = {"by_stage": {}, "models": ["m"], "total": {},
                 "cost_by_stage": {"filter": 0.02}, "cost_by_model": {"m": 0.02},
                 "total_cost": 0.02, "failovers": {"m1": 1}}
        sources = read_source_stats(str(run_dir))
        rec = build_run_record(
            "2026-10-13", run_meta=meta, en_post=None, fa_post=None,
            ledger={}, subscribers={}, audit=audit, sources=sources,
        )
        assert {s["name"] for s in rec["sources"]} == {"aljazeera", "bbc"}
        assert rec["cost"]["total"] == pytest.approx(0.12)
        assert rec["cost"]["by_stage"]["filter"] == pytest.approx(0.02)
        assert rec["failovers"] == {"m1": 1}

    def test_projection_uses_extra_runs(self):
        days = [{"date": "2026-10-13", "cost_usd": 0.10, "posted": 1, "posted_en": 1,
                 "posted_fa": 0, "links": 1, "en": True, "fa": False, "emails": {},
                 "subscribers": None, "status": "success", "empty": False,
                 "processed": None, "included": None}]
        totals = recompute_totals(days, None, extra_runs=8)
        # per_day over 1 cost day = 0.10; days_running = 1; + 8 extra runs
        assert totals["cost_projected"] == pytest.approx(0.90)

    def test_projection_null_without_cost_days(self):
        days = [{"date": "2026-10-13", "cost_usd": None, "posted": 1, "posted_en": 1,
                 "posted_fa": 0, "links": 1, "en": True, "fa": False, "emails": {},
                 "subscribers": None, "status": "success", "empty": False,
                 "processed": None, "included": None}]
        assert recompute_totals(days, None, extra_runs=8)["cost_projected"] is None



class TestSourceHistory:
    def _rec(self, date, sources):
        return {"target_date": date, "run_id": date + "-1", "sources": sources}

    def test_daily_series_per_source(self):
        from stages.metrics import build_source_history

        by_date = {
            # Before per-source prefilter counts existed: not part of the history.
            "2026-12-01": self._rec("2026-12-01", [{"name": "bbc", "fetched": 30}]),
            "2026-12-02": self._rec("2026-12-02", [
                {"name": "bbc", "fetched": 30, "prefilter_passed": 6, "included": 1},
                {"name": "reuters", "fetched": 0},
            ]),
            # 2026-12-03: no run
            "2026-12-04": self._rec("2026-12-04", [
                {"name": "bbc", "fetched": 32, "prefilter_passed": 4},
                {"name": "mee", "fetched": 20, "prefilter_passed": 10},
                {"name": "reuters", "fetched": 0},
            ]),
        }
        h = build_source_history(by_date)
        assert h["dates"] == ["2026-12-02", "2026-12-03", "2026-12-04"]
        assert [s["name"] for s in h["sources"]] == ["bbc", "mee", "reuters"]
        bbc, mee, reuters = h["sources"]
        assert bbc["related"] == [6, None, 4] and bbc["total"] == 10
        assert mee["related"] == [None, None, 10] and mee["total"] == 10
        assert reuters["related"] == [0, None, 0] and reuters["total"] == 0

    def test_none_without_per_source_counts(self):
        from stages.metrics import build_source_history

        assert build_source_history({}) is None
        assert build_source_history(
            {"2026-12-01": self._rec("2026-12-01", [{"name": "bbc", "fetched": 1}])}
        ) is None


class TestRunDuration:
    def test_from_timestamps_not_inflated_value(self):
        from stages.metrics import run_duration_s

        rec = {
            "started_at": "2026-12-08T04:48:38.250826-07:00",
            "finished_at": "2026-12-08T04:56:10.273211-07:00",
            "duration_s": 25652.27,  # old value, off by the UTC offset
        }
        assert run_duration_s(rec) == 452.02

    def test_falls_back_to_stored_value(self):
        from stages.metrics import run_duration_s

        assert run_duration_s({"duration_s": 12.5}) == 12.5
        assert run_duration_s({"total_duration_s": 3.0, "started_at": "bad"}) == 3.0
        assert run_duration_s({}) is None
