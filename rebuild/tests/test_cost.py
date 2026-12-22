from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta
import json
from pathlib import Path

import pytest
import yaml

from scripts.cost import (
    COST_LOG_ENV,
    Usage,
    calculate_cost,
    check_budget,
    cost_log_path,
    log_cost,
    read_cost_summary,
    read_entries,
)


@pytest.fixture
def pricing_config(tmp_path):
    path = tmp_path / "model_config.yaml"
    path.write_text(
        yaml.safe_dump({
            "model_pricing": {
                "test-model": {
                    "last_verified": "2026-12-21",
                    "cache_hit_per_mtok_usd": 0.10,
                    "cache_miss_per_mtok_usd": 0.50,
                    "output_per_mtok_usd": 2.00,
                    "peak_multiplier": 3,
                },
                "legacy-model": {
                    "last_verified": "2026-12-21",
                    "cache_hit_per_mtok_usd": 0.05,
                    "cache_miss_per_mtok_usd": 0.25,
                    "output_per_mtok_usd": 1.00,
                    "peak_multiplier": 2,
                },
            },
            "legacy_pricing_model": "legacy-model",
        }),
        encoding="utf-8",
    )
    return path


def test_usage_is_frozen():
    usage = Usage("deepseek", "test-model", 10, 20, 30)
    with pytest.raises(FrozenInstanceError):
        usage.model = "other"


def test_calculate_cost_hit_miss_output_and_peak(pricing_config):
    usage = Usage("deepseek", "test-model", 2_000_000, 1_000_000, 500_000)

    assert calculate_cost(usage, config_path=str(pricing_config)) == pytest.approx(1.70)
    assert calculate_cost(usage, peak=True, config_path=str(pricing_config)) == pytest.approx(5.10)


def test_calculate_cost_zero_tokens(pricing_config):
    usage = Usage("deepseek", "test-model", 0, 0, 0)

    assert calculate_cost(usage, config_path=str(pricing_config)) == 0.0
    assert calculate_cost(usage, peak=True, config_path=str(pricing_config)) == 0.0


@pytest.mark.parametrize(
    "usage",
    [
        Usage("deepseek", "test-model", None, 100, 50),
        Usage("deepseek", "test-model", 100, None, 50),
        Usage("deepseek", "test-model", 100, 50, None),
        Usage("deepseek", "unknown-model", 100, 50, 25),
    ],
)
def test_calculate_cost_returns_none_for_unknown_model_or_none_tokens(pricing_config, usage):
    assert calculate_cost(usage, config_path=str(pricing_config)) is None


def test_calculate_cost_missing_config(tmp_path):
    usage = Usage("deepseek", "test-model", 1, 1, 1)
    with pytest.raises(FileNotFoundError):
        calculate_cost(usage, config_path=str(tmp_path / "nope.yaml"))


def test_log_cost_creates_parents_appends_and_writes_all_v2_keys(tmp_path, pricing_config):
    log_path = tmp_path / "sub" / "nested" / "cost_log.jsonl"

    first = log_cost(
        "task-a",
        Usage("deepseek", "test-model", 2_000_000, 1_000_000, 500_000),
        "sha-aaa",
        peak=None,
        log_path=str(log_path),
        config_path=str(pricing_config),
    )
    second = log_cost(
        "task-b",
        Usage("deepseek", "test-model", 2_000_000, 1_000_000, 500_000),
        "sha-bbb",
        peak=True,
        log_path=str(log_path),
        config_path=str(pricing_config),
    )

    assert log_path.exists()
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2

    expected_keys = {
        "v",
        "task_id",
        "provider",
        "model",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "output_tokens",
        "peak",
        "cost_usd",
        "response_sha",
        "timestamp",
    }
    row_a = json.loads(lines[0])
    assert set(row_a) == expected_keys
    assert row_a == first
    assert row_a["v"] == 2
    assert row_a["task_id"] == "task-a"
    assert row_a["provider"] == "deepseek"
    assert row_a["model"] == "test-model"
    assert row_a["cache_hit_tokens"] == 2_000_000
    assert row_a["cache_miss_tokens"] == 1_000_000
    assert row_a["output_tokens"] == 500_000
    assert row_a["peak"] is None
    assert row_a["cost_usd"] == pytest.approx(1.70)
    assert row_a["response_sha"] == "sha-aaa"
    parsed_ts = datetime.fromisoformat(row_a["timestamp"].replace("Z", "+00:00"))
    assert parsed_ts.tzinfo is not None
    assert parsed_ts.utcoffset() == timedelta(0)

    row_b = json.loads(lines[1])
    assert row_b == second
    assert row_b["peak"] is True
    assert row_b["cost_usd"] == pytest.approx(5.10)


def test_log_cost_unpriced_stores_none_cost(tmp_path, pricing_config):
    log_path = tmp_path / "cost_log.jsonl"
    entry = log_cost(
        "task-unpriced",
        Usage("deepseek", "test-model", None, 100, 50),
        "sha-none",
        peak=False,
        log_path=str(log_path),
        config_path=str(pricing_config),
    )

    assert entry["peak"] is False
    assert entry["cost_usd"] is None


def test_stored_cost_immutable_after_config_price_change(tmp_path, pricing_config):
    log_path = tmp_path / "cost_log.jsonl"
    log_cost(
        "task-locked",
        Usage("deepseek", "test-model", 2_000_000, 1_000_000, 500_000),
        "sha-locked",
        log_path=str(log_path),
        config_path=str(pricing_config),
    )

    pricing_config.write_text(
        yaml.safe_dump({
            "model_pricing": {
                "test-model": {
                    "last_verified": "2026-12-22",
                    "cache_hit_per_mtok_usd": 10.0,
                    "cache_miss_per_mtok_usd": 50.0,
                    "output_per_mtok_usd": 200.0,
                    "peak_multiplier": 5,
                },
            },
            "legacy_pricing_model": "test-model",
        }),
        encoding="utf-8",
    )

    entries, skipped = read_entries(log_path=str(log_path), config_path=str(pricing_config))
    assert skipped == 0
    assert len(entries) == 1
    assert entries[0]["cost_usd"] == pytest.approx(1.70)

    summary = read_cost_summary(log_path=str(log_path), config_path=str(pricing_config))
    assert summary["total_cost_usd"] == pytest.approx(1.70)


def test_cost_log_path_defaults_to_tmp_path_under_fixture(tmp_path):
    assert cost_log_path().is_relative_to(tmp_path)


def test_cost_log_path_env_var_and_explicit_override(tmp_path, monkeypatch, pricing_config):
    env_log = tmp_path / "env_cost_log.jsonl"
    monkeypatch.setenv(COST_LOG_ENV, str(env_log))

    log_cost(
        "task-1",
        Usage("deepseek", "test-model", 40, 60, 50),
        "sha-1",
        config_path=str(pricing_config),
    )
    assert env_log.exists()
    assert not (tmp_path / "cost_log.jsonl").exists()

    env_summary = read_cost_summary(config_path=str(pricing_config))
    assert env_summary["entry_count"] == 1
    assert env_summary["total_input_tokens"] == 100
    assert env_summary["total_output_tokens"] == 50

    explicit_log = tmp_path / "explicit_cost_log.jsonl"
    log_cost(
        "task-2",
        Usage("deepseek", "test-model", 50, 150, 75),
        "sha-2",
        log_path=explicit_log,
        config_path=str(pricing_config),
    )
    assert explicit_log.exists()

    assert read_cost_summary(config_path=str(pricing_config))["entry_count"] == 1

    explicit_summary = read_cost_summary(log_path=explicit_log, config_path=str(pricing_config))
    assert explicit_summary["entry_count"] == 1
    assert explicit_summary["total_input_tokens"] == 200
    assert explicit_summary["total_output_tokens"] == 75


def test_read_entries_missing_and_empty(tmp_path, pricing_config):
    assert read_entries(log_path=str(tmp_path / "missing.jsonl"), config_path=str(pricing_config)) == ([], 0)

    empty_log = tmp_path / "empty.jsonl"
    empty_log.write_text("", encoding="utf-8")
    assert read_entries(log_path=str(empty_log), config_path=str(pricing_config)) == ([], 0)


def test_read_entries_legacy_and_mixed_rows(tmp_path, pricing_config):
    log_path = tmp_path / "cost_log.jsonl"
    log_cost(
        "v2-first",
        Usage("deepseek", "test-model", 1_000_000, 1_000_000, 500_000),
        "sha-v2-1",
        peak=False,
        log_path=str(log_path),
        config_path=str(pricing_config),
    )
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({
                "task_id": "leg-1",
                "input_tokens": 2_000_000,
                "output_tokens": 500_000,
                "timestamp": "2026-01-01T00:00:00+00:00",
            })
            + "\n"
        )
    log_cost(
        "v2-second",
        Usage("deepseek", "test-model", 0, 1_000_000, 0),
        "sha-v2-2",
        peak=True,
        log_path=str(log_path),
        config_path=str(pricing_config),
    )

    entries, skipped = read_entries(log_path=str(log_path), config_path=str(pricing_config))
    assert skipped == 0
    assert [e["task_id"] for e in entries] == ["v2-first", "leg-1", "v2-second"]

    assert entries[0]["legacy"] is False
    assert entries[0]["cost_usd"] == pytest.approx(1.60)

    legacy = entries[1]
    assert legacy == {
        "v": 2,
        "task_id": "leg-1",
        "provider": "deepseek",
        "model": "legacy-model",
        "cache_hit_tokens": 0,
        "cache_miss_tokens": 2_000_000,
        "output_tokens": 500_000,
        "peak": None,
        "cost_usd": pytest.approx(1.00),
        "response_sha": None,
        "timestamp": "2026-01-01T00:00:00+00:00",
        "legacy": True,
    }

    assert entries[2]["legacy"] is False
    assert entries[2]["cost_usd"] == pytest.approx(1.50)


def test_read_entries_skips_bad_lines_and_preserves_good_rows(tmp_path, pricing_config):
    log_path = tmp_path / "mixed.jsonl"
    valid_v2 = {
        "v": 2,
        "task_id": "good-1",
        "provider": "deepseek",
        "model": "test-model",
        "cache_hit_tokens": 100,
        "cache_miss_tokens": 200,
        "output_tokens": 50,
        "peak": False,
        "cost_usd": 0.00021,
        "response_sha": "sha-1",
        "timestamp": "2026-12-21T00:00:00+00:00",
    }
    valid_legacy = {
        "task_id": "good-leg",
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "timestamp": "2026-01-01T00:00:00+00:00",
    }
    lines = [
        "",
        json.dumps(valid_v2),
        "   ",
        "{not valid json",
        "[1, 2, 3]",
        "42",
        json.dumps({"v": 2, "task_id": "missing-v2-fields"}),
        json.dumps({**valid_v2, "task_id": "bad-str-token", "cache_hit_tokens": "100"}),
        json.dumps({**valid_v2, "task_id": "bad-float-token", "output_tokens": 1.5}),
        json.dumps({**valid_v2, "task_id": "bad-cost-type", "cost_usd": "0.5"}),
        json.dumps(valid_legacy),
        "\t",
        json.dumps({"task_id": "missing-legacy-fields", "input_tokens": 10}),
        json.dumps({
            "task_id": "bad-legacy-token",
            "input_tokens": "10",
            "output_tokens": 5,
            "timestamp": "2026-01-01T00:00:00+00:00",
        }),
        json.dumps({**valid_v2, "task_id": "good-2"}),
    ]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    entries, skipped = read_entries(log_path=str(log_path), config_path=str(pricing_config))
    assert skipped == 9
    assert [e["task_id"] for e in entries] == ["good-1", "good-leg", "good-2"]
    assert entries[0]["legacy"] is False
    assert entries[1]["legacy"] is True
    assert entries[2]["legacy"] is False


def test_read_entries_parses_config_at_most_once_for_many_rows(tmp_path, monkeypatch, pricing_config):
    log_path = tmp_path / "many_legacy.jsonl"
    row = json.dumps({
        "task_id": "leg",
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "timestamp": "2026-01-01T00:00:00+00:00",
    })
    log_path.write_text("\n".join([row] * 50) + "\n", encoding="utf-8")

    real_safe_load = yaml.safe_load
    load_calls = 0

    def counting_safe_load(stream):
        nonlocal load_calls
        load_calls += 1
        return real_safe_load(stream)

    monkeypatch.setattr(yaml, "safe_load", counting_safe_load)

    entries, skipped = read_entries(log_path=str(log_path), config_path=str(pricing_config))
    assert len(entries) == 50
    assert skipped == 0
    assert load_calls <= 1


def test_read_entries_survives_invalid_utf8(tmp_path, pricing_config):
    log_path = tmp_path / "invalid_utf8.jsonl"
    row_1 = json.dumps({
        "task_id": "good-1",
        "input_tokens": 100,
        "output_tokens": 50,
        "timestamp": "2026-01-01T00:00:00+00:00",
    }).encode("utf-8")
    row_2 = json.dumps({
        "task_id": "good-2",
        "input_tokens": 200,
        "output_tokens": 75,
        "timestamp": "2026-01-01T00:01:00+00:00",
    }).encode("utf-8")
    log_path.write_bytes(row_1 + b"\n\xff\xfe\n" + row_2 + b"\n")

    entries, skipped = read_entries(log_path=str(log_path), config_path=str(pricing_config))
    assert skipped == 1
    assert [e["task_id"] for e in entries] == ["good-1", "good-2"]


def test_read_cost_summary_missing_and_empty(tmp_path, pricing_config):
    expected_zero = {
        "total_input_tokens": 0,
        "total_output_tokens": 0,
        "total_cost_usd": 0,
        "entry_count": 0,
        "legacy_count": 0,
        "unpriced_count": 0,
        "skipped_count": 0,
    }
    assert read_cost_summary(log_path=str(tmp_path / "nope.jsonl"), config_path=str(pricing_config)) == expected_zero

    empty_log = tmp_path / "empty.jsonl"
    empty_log.write_text("", encoding="utf-8")
    assert read_cost_summary(log_path=str(empty_log), config_path=str(pricing_config)) == expected_zero


def test_read_cost_summary_mixed_unpriced_legacy_and_skipped(tmp_path, pricing_config):
    log_path = tmp_path / "summary.jsonl"
    log_cost(
        "v2-priced",
        Usage("deepseek", "test-model", 1_000_000, 1_000_000, 500_000),
        "sha-1",
        log_path=str(log_path),
        config_path=str(pricing_config),
    )
    log_cost(
        "v2-unpriced",
        Usage("deepseek", "test-model", None, 200, 50),
        "sha-2",
        log_path=str(log_path),
        config_path=str(pricing_config),
    )
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps({
                "task_id": "leg-1",
                "input_tokens": 2_000_000,
                "output_tokens": 500_000,
                "timestamp": "2026-01-01T00:00:00+00:00",
            })
            + "\n"
        )
        fh.write("{bad json\n")
        fh.write(json.dumps({"v": 2, "task_id": "incomplete"}) + "\n")

    summary = read_cost_summary(log_path=str(log_path), config_path=str(pricing_config))
    assert summary["total_input_tokens"] == 4_000_200
    assert summary["total_output_tokens"] == 1_000_050
    assert summary["total_cost_usd"] == pytest.approx(2.60)
    assert summary["entry_count"] == 3
    assert summary["legacy_count"] == 1
    assert summary["unpriced_count"] == 1
    assert summary["skipped_count"] == 2


def test_check_budget_under_over_exact_and_missing(tmp_path, pricing_config):
    missing = check_budget(5.0, log_path=str(tmp_path / "nope.jsonl"), config_path=str(pricing_config))
    assert missing["under_limit"] is True
    assert missing["total_cost_usd"] == 0.0
    assert missing["remaining_usd"] == pytest.approx(5.0)

    log_path = tmp_path / "budget.jsonl"
    log_cost(
        "t",
        Usage("deepseek", "test-model", 0, 1_000_000, 500_000),
        "sha-b",
        log_path=str(log_path),
        config_path=str(pricing_config),
    )

    under = check_budget(5.0, log_path=str(log_path), config_path=str(pricing_config))
    assert under["under_limit"] is True
    assert under["total_cost_usd"] == pytest.approx(1.50)
    assert under["remaining_usd"] == pytest.approx(3.50)

    over = check_budget(1.0, log_path=str(log_path), config_path=str(pricing_config))
    assert over["under_limit"] is False
    assert over["total_cost_usd"] == pytest.approx(1.50)
    assert over["remaining_usd"] == pytest.approx(-0.50)

    exact = check_budget(1.50, log_path=str(log_path), config_path=str(pricing_config))
    assert exact["under_limit"] is True
    assert exact["total_cost_usd"] == pytest.approx(1.50)
    assert exact["remaining_usd"] == pytest.approx(0.0)


def test_real_config_models_have_pricing():
    config_path = Path(__file__).resolve().parents[1] / "config" / "model_config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    pricing = config["model_pricing"]
    assert config["deepseek"]["model"] in pricing
    assert config["legacy_pricing_model"] in pricing
