import json

import pytest

from scripts import report


def _row(**overrides: object) -> dict:
    row = {
        "task_id": "task-1",
        "provider": "openai",
        "model": "gpt-4o",
        "cache_hit_tokens": 10,
        "cache_miss_tokens": 90,
        "output_tokens": 50,
        "cost_usd": 0.25,
        "response_sha": "sha-1",
        "timestamp": "2026-03-01T12:00:00Z",
        "legacy": False,
    }
    row.update(overrides)
    return row


def _disk_row(**overrides: object) -> dict:
    row = _row(**overrides)
    row.pop("legacy", None)
    row["v"] = 2
    row["peak"] = False
    return row


def _outcome(response_sha: str = "sha-1", outcome: str = "applied", **overrides: object) -> dict:
    entry = {
        "response_sha": response_sha,
        "target": "src/app.py",
        "outcome": outcome,
        "reason": "",
        "counts": {},
        "timestamp": "2026-03-01T12:05:00Z",
    }
    entry.update(overrides)
    return entry


def _write_jsonl(path, items: list[str | dict]) -> None:
    lines = [item if isinstance(item, str) else json.dumps(item) for item in items]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_read_outcomes_missing_file(tmp_path):
    assert report.read_outcomes(tmp_path / "missing.jsonl") == ([], 0)


def test_read_outcomes_bad_lines_and_invalid_utf8(tmp_path):
    path = tmp_path / "outcomes.jsonl"
    raw_lines = [
        b"",
        b"   ",
        json.dumps(_outcome("s1", "applied")).encode("utf-8"),
        b"{not json",
        b"[1, 2]",
        json.dumps({"response_sha": 123, "outcome": "applied"}).encode("utf-8"),
        json.dumps({"response_sha": "s2", "outcome": 99}).encode("utf-8"),
        json.dumps({"response_sha": "s3", "outcome": "pending"}).encode("utf-8"),
        b"\xff\xfe\x80",
        json.dumps(_outcome("s4", "rolled_back")).encode("utf-8"),
        json.dumps(_outcome("s5", "refused")).encode("utf-8"),
    ]
    path.write_bytes(b"\n".join(raw_lines) + b"\n")

    rows, skipped = report.read_outcomes(path)
    assert skipped == 6
    assert [(r["response_sha"], r["outcome"]) for r in rows] == [
        ("s1", "applied"),
        ("s4", "rolled_back"),
        ("s5", "refused"),
    ]


def test_build_report_empty():
    res = report.build_report([], [])
    assert res["totals"] == {
        "calls": 0,
        "input_tokens": 0,
        "cache_hit_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0.0,
        "unpriced": 0,
    }
    assert res["by_day"] == {}
    assert res["by_model"] == {}
    assert res["by_task"] == {}
    assert res["effectiveness"] == {
        "accepted": 0,
        "rejected": 0,
        "no_outcome": 0,
        "accept_rate": None,
        "rejected_cost_usd": 0.0,
        "cost_per_applied_usd": None,
    }
    assert res["retries"] == {}


def test_build_report_grouping_unpriced_legacy_and_ordering():
    rows = [
        _row(
            task_id="t-high",
            provider="anthropic",
            model="claude-3",
            cache_hit_tokens=20,
            cache_miss_tokens=80,
            output_tokens=40,
            cost_usd=0.5,
            timestamp="2026-03-02T10:00:00Z",
        ),
        _row(
            task_id="t-tie-2",
            provider="openai",
            model="gpt-4o",
            cache_hit_tokens=10,
            cache_miss_tokens=30,
            output_tokens=20,
            cost_usd=0.25,
            timestamp="2026-03-01T08:00:00Z",
        ),
        _row(
            task_id="t-tie-2",
            provider="openai",
            model="gpt-4o",
            cache_hit_tokens=None,
            cache_miss_tokens=None,
            output_tokens=None,
            cost_usd=None,
            timestamp="2026-03-01T09:00:00Z",
        ),
        _row(
            task_id="t-tie-1",
            provider="openai",
            model="gpt-3.5",
            cache_hit_tokens=5,
            cache_miss_tokens=15,
            output_tokens=10,
            cost_usd=0.25,
            timestamp="2026-03-03T01:00:00Z",
            legacy=True,
        ),
    ]

    res = report.build_report(rows, [])
    assert res["totals"] == {
        "calls": 4,
        "input_tokens": 160,
        "cache_hit_tokens": 35,
        "output_tokens": 70,
        "cost_usd": 1.0,
        "unpriced": 1,
    }
    assert list(res["by_day"].keys()) == ["2026-03-01", "2026-03-02", "2026-03-03"]
    assert res["by_day"]["2026-03-01"] == {
        "calls": 2,
        "input_tokens": 40,
        "cache_hit_tokens": 10,
        "output_tokens": 20,
        "cost_usd": 0.25,
        "unpriced": 1,
    }
    assert list(res["by_model"].keys()) == [
        "anthropic/claude-3",
        "openai/gpt-4o",
        "legacy (priced as gpt-3.5)",
    ]
    assert list(res["by_task"].keys()) == ["t-high", "t-tie-2", "t-tie-1"]


def test_build_report_since_filters_rows_not_outcomes():
    rows = [
        _row(task_id="old", cost_usd=0.5, response_sha="sha-old", timestamp="2026-03-01T23:59:59Z"),
        _row(task_id="keep", cost_usd=0.25, response_sha="sha-keep", timestamp="2026-03-02T00:00:00Z"),
        _row(task_id="new", cost_usd=0.25, response_sha="sha-new", timestamp="2026-03-03T12:00:00Z"),
    ]
    outcomes = [
        _outcome("sha-old", "applied", timestamp="2026-03-05T00:00:00Z"),
        _outcome("sha-keep", "applied", timestamp="2026-03-01T00:00:00Z"),
    ]

    res = report.build_report(rows, outcomes, since="2026-03-02")
    assert res["totals"]["calls"] == 2
    assert res["totals"]["cost_usd"] == 0.5
    assert list(res["by_day"].keys()) == ["2026-03-02", "2026-03-03"]
    assert res["effectiveness"] == {
        "accepted": 1,
        "rejected": 0,
        "no_outcome": 1,
        "accept_rate": 1.0,
        "rejected_cost_usd": 0.0,
        "cost_per_applied_usd": 0.25,
    }


def test_build_report_effectiveness_shared_sha_and_refused_then_applied():
    rows = [
        _row(response_sha="sha-flip", cost_usd=0.25),
        _row(response_sha="sha-shared", cost_usd=0.125),
        _row(response_sha="sha-shared", cost_usd=0.375),
        _row(response_sha="sha-unpriced", cost_usd=None),
        _row(response_sha="sha-no-out", cost_usd=1.0),
        _row(response_sha=None, cost_usd=2.0),
    ]
    outcomes = [
        _outcome("sha-flip", "refused", timestamp="2026-03-01T10:00:00Z"),
        _outcome("sha-flip", "applied", timestamp="2026-03-01T10:01:00Z"),
        _outcome("sha-shared", "rolled_back"),
        _outcome("sha-unpriced", "refused"),
    ]

    eff = report.build_report(rows, outcomes)["effectiveness"]
    assert eff["accepted"] == 1
    assert eff["rejected"] == 2
    assert eff["no_outcome"] == 1
    assert eff["accept_rate"] == pytest.approx(1 / 3)
    assert eff["rejected_cost_usd"] == 0.5
    assert eff["cost_per_applied_usd"] == 0.75


def test_build_report_effectiveness_none_rates():
    no_outcomes = report.build_report(
        [_row(response_sha="s1", cost_usd=0.5), _row(response_sha=None, cost_usd=0.5)],
        [],
    )
    assert no_outcomes["effectiveness"] == {
        "accepted": 0,
        "rejected": 0,
        "no_outcome": 1,
        "accept_rate": None,
        "rejected_cost_usd": 0.0,
        "cost_per_applied_usd": None,
    }

    only_rejected = report.build_report(
        [_row(response_sha="s2", cost_usd=0.25)],
        [_outcome("s2", "refused")],
    )
    assert only_rejected["effectiveness"] == {
        "accepted": 0,
        "rejected": 1,
        "no_outcome": 0,
        "accept_rate": 0.0,
        "rejected_cost_usd": 0.25,
        "cost_per_applied_usd": None,
    }


def test_build_report_retries_excludes_stdin_and_legacy():
    rows = [
        _row(task_id="task-a"),
        _row(task_id="task-a"),
        _row(task_id="task-a"),
        _row(task_id="task-a"),
        _row(task_id="task-b"),
        _row(task_id="task-b"),
        _row(task_id="task-single"),
        _row(task_id="stdin"),
        _row(task_id="stdin"),
        _row(task_id="stdin"),
        _row(task_id="task-legacy", legacy=True),
        _row(task_id="task-legacy", legacy=True),
        _row(task_id="task-mixed", legacy=True),
        _row(task_id="task-mixed", legacy=False),
    ]

    retries = report.build_report(rows, [])["retries"]
    assert list(retries.items()) == [("task-a", 3), ("task-b", 1)]


def test_main_both_logs_missing(capsys):
    assert report.main([]) == 0
    out = capsys.readouterr().out
    assert "0.0000" in out
    assert "n/a" in out
    last_line = [line for line in out.splitlines() if line.strip()][-1]
    assert "0" in last_line


def test_main_real_files_with_since(tmp_path, capsys):
    _write_jsonl(
        tmp_path / "cost_log.jsonl",
        [
            _disk_row(task_id="t-old", cost_usd=0.5, response_sha="s-old", timestamp="2026-03-01T12:00:00Z"),
            _disk_row(
                task_id="t-keep",
                provider="openai",
                model="gpt-4o",
                cost_usd=0.25,
                response_sha="s-a",
                timestamp="2026-03-02T10:00:00Z",
            ),
            _disk_row(
                task_id="t-keep",
                provider="openai",
                model="gpt-4o",
                cost_usd=None,
                response_sha="s-b",
                timestamp="2026-03-02T11:00:00Z",
            ),
            {
                "task_id": "t-leg",
                "input_tokens": 1_000_000,
                "output_tokens": 0,
                "timestamp": "2026-03-03T08:00:00Z",
            },
            "{bad-cost-line",
        ],
    )
    _write_jsonl(
        tmp_path / "outcomes.jsonl",
        [
            _outcome("s-a", "applied"),
            _outcome("s-b", "refused"),
            "{bad-outcome-1",
            "[1, 2]",
        ],
    )

    assert report.main(["--since", "2026-03-02"]) == 0
    out = capsys.readouterr().out
    assert "t-keep" in out
    assert "t-old" not in out
    assert "2026-03-02" in out
    assert "2026-03-03" in out
    assert "2026-03-01" not in out
    assert "openai/gpt-4o" in out
    assert "legacy (priced as deepseek-flash)" in out
    assert "0.4000" in out
    last_line = [line for line in out.splitlines() if line.strip()][-1]
    assert last_line == "Skipped lines: cost=1, outcomes=2"


def test_main_top_limits_tasks_and_retries(tmp_path, capsys):
    rows = (
        [_disk_row(task_id="task-top1", cost_usd=0.2) for _ in range(4)]
        + [_disk_row(task_id="task-top2", cost_usd=0.1) for _ in range(3)]
        + [_disk_row(task_id="task-drop3", cost_usd=0.05) for _ in range(2)]
        + [_disk_row(task_id="task-drop4", cost_usd=0.01) for _ in range(2)]
    )
    _write_jsonl(tmp_path / "cost_log.jsonl", rows)

    assert report.main(["--top", "2"]) == 0
    out = capsys.readouterr().out
    assert "task-top1" in out
    assert "task-top2" in out
    assert "task-drop3" not in out
    assert "task-drop4" not in out


@pytest.mark.parametrize("bad_date", ["not-a-date", "2026-13-01", "2026-02-30"])
def test_main_bad_since_exits_2(bad_date):
    with pytest.raises(SystemExit) as exc:
        report.main(["--since", bad_date])
    assert exc.value.code == 2
