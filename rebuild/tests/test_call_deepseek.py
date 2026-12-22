import hashlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import call_deepseek
from scripts.cost import Usage


@pytest.fixture(autouse=True)
def _no_holiday_refresh():
    with patch(
        "scripts.call_deepseek.holiday_calendar.refresh_if_stale",
        return_value=[],
    ):
        yield


def test_main_falls_back_to_agy_during_peak_hours(tmp_path, monkeypatch, capsys):
    system_file = tmp_path / "system.md"
    system_file.write_text("placeholder system prompt")

    monkeypatch.setattr("sys.argv", ["call_deepseek.py", "--system-file", str(system_file)])
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    fallback_usage = Usage("agy", "gemini-4-hydrogen-high", None, None, None)

    with patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours", return_value=True
    ), patch(
        "scripts.call_deepseek.llm_client.load_model_config",
        return_value={"deepseek": {"peak_fallback": {"model": "gemini-4-hydrogen-high", "effort": "high"}}},
    ), patch(
        "scripts.call_deepseek.cost.check_budget",
        side_effect=AssertionError("should not be called"),
    ) as check_budget, patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        return_value=("fallback response", fallback_usage),
    ) as execute_agy, patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        side_effect=AssertionError("should not be called"),
    ) as execute_deepseek:
        result = call_deepseek.main()

    assert result == 0
    check_budget.assert_not_called()
    execute_deepseek.assert_not_called()
    execute_agy.assert_called_once()
    assert execute_agy.call_args.kwargs == {"model": "gemini-4-hydrogen-high", "effort": "high"}
    captured = capsys.readouterr()
    assert "fallback response" in captured.out
    assert "gemini-4-hydrogen-high" in captured.err
    assert "cost_usd=n/a" in captured.err

    log_lines = Path(os.environ["COST_LOG_PATH"]).read_text().splitlines()
    assert len(log_lines) == 1
    row = json.loads(log_lines[0])
    assert row["provider"] == "agy"
    assert row["model"] == fallback_usage.model
    assert row["cache_hit_tokens"] == fallback_usage.cache_hit_tokens
    assert row["cache_miss_tokens"] == fallback_usage.cache_miss_tokens
    assert row["output_tokens"] == fallback_usage.output_tokens
    assert row["peak"] is True
    assert row["cost_usd"] is None
    assert row["response_sha"] == hashlib.sha256(b"fallback response").hexdigest()


def test_main_blocked_during_peak_hours_with_no_fallback(tmp_path, monkeypatch, capsys):
    system_file = tmp_path / "system.md"
    system_file.write_text("placeholder system prompt")

    monkeypatch.setattr(
        "sys.argv",
        ["call_deepseek.py", "--no-fallback", "--system-file", str(system_file)],
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    with patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours", return_value=True
    ), patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.cost.check_budget",
        side_effect=AssertionError("should not be called"),
    ):
        result = call_deepseek.main()

    assert result == 1
    captured = capsys.readouterr()
    assert "[BLOCKED]" in captured.err
    assert "fallback disabled" in captured.err


def test_main_calls_refresh_if_stale_before_peak_check(tmp_path, monkeypatch, capsys):
    system_file = tmp_path / "system.md"
    system_file.write_text("placeholder system prompt")

    monkeypatch.setattr("sys.argv", ["call_deepseek.py", "--system-file", str(system_file)])
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    cfg = {"deepseek": {"peak_fallback": {"model": "gemini-4-hydrogen-high", "effort": "high"}}}
    fallback_usage = Usage("agy", "gemini-4-hydrogen-high", None, None, None)
    order = []

    def refresh_side_effect(cfg_arg, today):
        order.append("refresh")
        return []

    def peak_side_effect():
        order.append("peak")
        return True

    with patch(
        "scripts.call_deepseek.holiday_calendar.refresh_if_stale",
        side_effect=refresh_side_effect,
    ) as refresh_mock, patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours",
        side_effect=peak_side_effect,
    ), patch(
        "scripts.call_deepseek.llm_client.load_model_config",
        return_value=cfg,
    ), patch(
        "scripts.call_deepseek.cost.check_budget",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        return_value={"open_router_api_key": "fake-key"},
    ), patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        return_value=("fallback response", fallback_usage),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        side_effect=AssertionError("should not be called"),
    ):
        call_deepseek.main()

    assert order == ["refresh", "peak"]
    refresh_mock.assert_called_once()
    assert refresh_mock.call_args[0][0] is cfg


def test_main_stderr_holiday_line(tmp_path, monkeypatch, capsys):
    system_file = tmp_path / "system.md"
    system_file.write_text("placeholder system prompt")

    monkeypatch.setattr("sys.argv", ["call_deepseek.py", "--system-file", str(system_file)])
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    cfg = {"deepseek": {"peak_fallback": {"model": "gemini-4-hydrogen-high", "effort": "high"}}}
    fallback_usage = Usage("agy", "gemini-4-hydrogen-high", None, None, None)

    with patch(
        "scripts.call_deepseek.holiday_calendar.refresh_if_stale",
        return_value=[2027],
    ), patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours",
        return_value=True,
    ), patch(
        "scripts.call_deepseek.llm_client.load_model_config",
        return_value=cfg,
    ), patch(
        "scripts.call_deepseek.cost.check_budget",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        return_value={"open_router_api_key": "fake-key"},
    ), patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        return_value=("fallback response", fallback_usage),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        side_effect=AssertionError("should not be called"),
    ):
        call_deepseek.main()

    captured = capsys.readouterr()
    assert "[HOLIDAYS]" in captured.err
    assert "2027" in captured.err

    with patch(
        "scripts.call_deepseek.holiday_calendar.refresh_if_stale",
        return_value=[],
    ), patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours",
        return_value=True,
    ), patch(
        "scripts.call_deepseek.llm_client.load_model_config",
        return_value=cfg,
    ), patch(
        "scripts.call_deepseek.cost.check_budget",
        side_effect=AssertionError("should not be called"),
    ), patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        return_value={"open_router_api_key": "fake-key"},
    ), patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        return_value=("fallback response", fallback_usage),
    ), patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        side_effect=AssertionError("should not be called"),
    ):
        call_deepseek.main()

    captured = capsys.readouterr()
    assert "[HOLIDAYS]" not in captured.err


def test_main_runs_deepseek_off_peak(tmp_path, monkeypatch, capsys):
    system_file = tmp_path / "system.md"
    system_file.write_text("placeholder system prompt")

    monkeypatch.setattr("sys.argv", ["call_deepseek.py", "--system-file", str(system_file)])
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    usage = Usage("deepseek", "deepseek-flash", 1_000_000, 1_000_000, 1_000_000)

    with patch(
        "scripts.call_deepseek.llm_client.is_deepseek_peak_hours", return_value=False
    ), patch(
        "scripts.call_deepseek.cost.check_budget", return_value={"under_limit": True}
    ), patch(
        "scripts.call_deepseek.secrets_loader.load_secrets",
        return_value={"deepseek_api_key": "k"},
    ), patch(
        "scripts.call_deepseek.llm_client.load_model_config",
        return_value={"deepseek": {"spend_limit_usd": 5.0}},
    ), patch(
        "scripts.call_deepseek.llm_client.execute_deepseek",
        return_value=("code", usage),
    ) as execute_deepseek, patch(
        "scripts.call_deepseek.llm_client.execute_agy",
        side_effect=AssertionError("should not be called"),
    ) as execute_agy:
        result = call_deepseek.main()

    assert result == 0
    execute_agy.assert_not_called()
    execute_deepseek.assert_called_once()
    captured = capsys.readouterr()
    assert "code" in captured.out
    assert "cost_usd=0.753000" in captured.err

    log_lines = Path(os.environ["COST_LOG_PATH"]).read_text().splitlines()
    assert len(log_lines) == 1
    row = json.loads(log_lines[0])
    assert row["provider"] == "deepseek"
    assert row["model"] == "deepseek-flash"
    assert row["cache_hit_tokens"] == 1_000_000
    assert row["cache_miss_tokens"] == 1_000_000
    assert row["output_tokens"] == 1_000_000
    assert row["peak"] is False
    assert row["cost_usd"] == pytest.approx(0.753)
    assert row["response_sha"] == hashlib.sha256(b"code").hexdigest()
