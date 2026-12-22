import json
import types
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from scripts.cost import Usage
from scripts.llm_client import execute_agy, execute_deepseek, extract_code_block, is_deepseek_peak_hours
from scripts.llm_client import execute_planner
from scripts.openrouter_sanitizer import _PHONE_LIKE_RE
import pytest


def test_extract_code_block_exact_language():
    response = "some text\n```python\ndef f():\n    return 1\n```\nmore text"
    assert extract_code_block(response) == "def f():\n    return 1"


def test_extract_code_block_bare_fallback():
    response = "text\n```\nkey: value\n```\n"
    assert extract_code_block(response, language="yaml") == "key: value"


def test_extract_code_block_preserves_content_whitespace():
    response = "```python\n    a = 1\n\n    b = 2   \n```"
    expected = "    a = 1\n\n    b = 2   "
    assert extract_code_block(response) == expected


def test_extract_code_block_first_block_priority():
    response = "```python\nfirst = 1\n```\n```python\nsecond = 2\n```"
    assert extract_code_block(response) == "first = 1"


def test_extract_code_block_custom_language():
    response = "text\n```yaml\nkey: value\n```\n"
    assert extract_code_block(response, language="yaml") == "key: value"


def test_extract_code_block_missing_raises_value_error():
    with pytest.raises(ValueError):
        extract_code_block("no code blocks here at all")


def test_is_deepseek_peak_hours_true_first_window_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is True


def test_is_deepseek_peak_hours_true_second_window_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 9, 8, 7, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is True


def test_is_deepseek_peak_hours_false_between_windows_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 9, 8, 5, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is False


def test_is_deepseek_peak_hours_false_end_exclusive_boundaries_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    for hour in [4, 10]:
        fixed_dt = datetime(2026, 9, 8, hour, 0, tzinfo=timezone.utc)
        with patch("scripts.llm_client.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_dt
            assert is_deepseek_peak_hours(cfg) is False


def test_is_deepseek_peak_hours_true_start_inclusive_boundaries_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    for hour in [1, 6]:
        fixed_dt = datetime(2026, 9, 8, hour, 0, tzinfo=timezone.utc)
        with patch("scripts.llm_client.datetime") as mock_dt:
            mock_dt.now.return_value = fixed_dt
            assert is_deepseek_peak_hours(cfg) is True


def test_is_deepseek_peak_hours_false_saturday_inside_window():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 9, 12, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is False


def test_is_deepseek_peak_hours_false_friday_holiday_inside_window():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 9, 25, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is False


def test_is_deepseek_peak_hours_false_saturday_makeup_workday_inside_window():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]], "china_holiday_dates": ["2026-09-25"]}}
    fixed_dt = datetime(2026, 10, 10, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is False


def test_is_deepseek_peak_hours_true_missing_holiday_key_weekday():
    cfg = {"deepseek": {"peak_hours_utc": [[1, 4], [6, 10]]}}
    fixed_dt = datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is True


def test_execute_planner_sanitizes_prompt_and_system_prompt():
    cfg = {
        "planner": {
            "endpoint": "https://openrouter.ai/api/v1",
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        },
        "timeouts": {"http": 600},
    }
    fake_response = type(
        "Resp",
        (),
        {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        },
    )()
    phone = "555" + "-" + "555" + "-" + "5555"

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=fake_response
    ) as post:
        execute_planner(f"call {phone}", "system prompt", "fake-key")

    sent_payload = post.call_args.kwargs["json"]
    sent_prompt = sent_payload["messages"][1]["content"]
    assert phone not in sent_prompt
    assert _PHONE_LIKE_RE.search(sent_prompt) is None


def test_execute_planner_returns_content_and_usage():
    cfg = {
        "planner": {
            "endpoint": "https://openrouter.ai/api/v1",
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        },
        "timeouts": {"http": 600},
    }
    fake_response = type(
        "Resp",
        (),
        {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "choices": [{"message": {"content": "hello planner"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            },
        },
    )()

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=fake_response
    ) as post:
        text, in_tok, out_tok = execute_planner("prompt", "system", "fake-key")

    assert text == "hello planner"
    assert (in_tok, out_tok) == (5, 7)
    called_url = post.call_args.args[0]
    assert called_url == "https://openrouter.ai/api/v1/chat/completions"
    called_payload = post.call_args.kwargs["json"]
    assert called_payload["model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"


def test_execute_planner_uses_planner_config_model():
    cfg = {
        "planner": {
            "endpoint": "https://openrouter.ai/api/v1",
            "model": "nvidia/nemotron-planner",
        },
        "timeouts": {"http": 600},
    }
    fake_response = type(
        "Resp",
        (),
        {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        },
    )()

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=fake_response
    ) as post:
        execute_planner("prompt", "system", "fake-key")

    called_payload = post.call_args.kwargs["json"]
    assert called_payload["model"] == "nvidia/nemotron-planner"


def test_execute_planner_no_choices_raises():
    cfg = {
        "planner": {
            "endpoint": "https://openrouter.ai/api/v1",
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        },
        "timeouts": {"http": 600},
    }
    fake_response = type(
        "Resp",
        (),
        {
            "raise_for_status": lambda self: None,
            "json": lambda self: {
                "choices": [],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        },
    )()

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=fake_response
    ):
        with pytest.raises(RuntimeError):
            execute_planner("prompt", "system", "fake-key")


def test_is_deepseek_peak_hours_false_on_holiday():
    cfg = {
        "deepseek": {
            "peak_hours_utc": [[1, 4], [6, 10]],
            "china_holiday_dates": [],
        }
    }
    fixed_dt = datetime(2026, 9, 8, 2, 0, tzinfo=timezone.utc)

    with patch("scripts.llm_client.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is True

    with patch("scripts.llm_client.known_holiday_dates", return_value={"2026-09-08"}), patch(
        "scripts.llm_client.datetime"
    ) as mock_dt:
        mock_dt.now.return_value = fixed_dt
        assert is_deepseek_peak_hours(cfg) is False


def test_execute_agy_override_model_and_effort():
    cfg = {
        "agy": {"model": "cfg-model", "effort": "medium"},
        "timeouts": {"agy_cli": 600},
    }
    proc = types.SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"status": "SUCCESS", "response": "ok"}),
        stderr="",
    )

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.subprocess.run", return_value=proc
    ) as run:
        result, _ = execute_agy("p", "s", model="gemini-4-hydrogen-high", effort="high")

    assert result == "ok"
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == "gemini-4-hydrogen-high"
    assert cmd[cmd.index("--effort") + 1] == "high"


def test_execute_agy_defaults_to_agy_config():
    cfg = {
        "agy": {"model": "cfg-model", "effort": "medium"},
        "timeouts": {"agy_cli": 600},
    }
    proc = types.SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"status": "SUCCESS", "response": "ok"}),
        stderr="",
    )

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.subprocess.run", return_value=proc
    ) as run:
        result, _ = execute_agy("p", "s")

    assert result == "ok"
    cmd = run.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == "cfg-model"
    assert cmd[cmd.index("--effort") + 1] == "medium"


@pytest.mark.parametrize(
    ("raw_usage", "expected"),
    [
        (
            {
                "input_tokens": 2999,
                "output_tokens": 518,
                "thinking_tokens": 516,
                "cache_read_tokens": 20671,
            },
            Usage("agy", "cfg-model", 20671, 2999, 518),
        ),
        (None, Usage("agy", "cfg-model", None, None, None)),
    ],
)
def test_execute_agy_usage(raw_usage, expected):
    cfg = {
        "agy": {"model": "cfg-model", "effort": "medium"},
        "timeouts": {"agy_cli": 600},
    }
    payload = {"status": "SUCCESS", "response": "ok"}
    if raw_usage is not None:
        payload["usage"] = raw_usage
    proc = types.SimpleNamespace(
        returncode=0,
        stdout=json.dumps(payload),
        stderr="",
    )

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.subprocess.run", return_value=proc
    ):
        text, usage = execute_agy("p", "s")

    assert text == "ok"
    assert usage == expected


@pytest.mark.parametrize(
    ("raw_usage", "expected"),
    [
        (
            {
                "prompt_tokens": 100,
                "prompt_cache_hit_tokens": 64,
                "prompt_cache_miss_tokens": 36,
                "completion_tokens": 7,
            },
            Usage("deepseek", "deepseek-chat", 64, 36, 7),
        ),
        (
            {"prompt_tokens": 100, "completion_tokens": 7},
            Usage("deepseek", "deepseek-chat", 0, 100, 7),
        ),
        (None, Usage("deepseek", "deepseek-chat", None, None, None)),
    ],
)
def test_execute_deepseek_usage(raw_usage, expected):
    cfg = {
        "deepseek": {
            "endpoint": "https://api.deepseek.com/chat/completions",
            "model": "deepseek-chat",
        },
        "timeouts": {"http": 30},
    }
    payload = {"choices": [{"message": {"content": "ok"}}]}
    if raw_usage is not None:
        payload["usage"] = raw_usage
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=resp
    ):
        text, usage = execute_deepseek("p", "s", "test-key")

    assert text == "ok"
    assert usage == expected


def _mock_deepseek_reply(content, finish_reason):
    cfg = {
        "deepseek": {
            "endpoint": "https://api.deepseek.com/chat/completions",
            "model": "deepseek-chat",
        },
        "timeouts": {"http": 30},
    }
    usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
    payload = {
        "choices": [
            {
                "message": {"content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage,
    }
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = payload
    return cfg, resp, usage


@pytest.mark.parametrize(
    "finish_reason",
    ["length", "insufficient_system_resource"],
)
def test_execute_deepseek_refuses_incomplete(finish_reason):
    cfg, resp, usage = _mock_deepseek_reply("partial", finish_reason)

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=resp
    ):
        with pytest.raises(RuntimeError) as excinfo:
            execute_deepseek("p", "s", "test-key")

    message = str(excinfo.value)
    assert "incomplete" in message
    assert finish_reason in message
    assert repr(usage) in message


@pytest.mark.parametrize("finish_reason", ["stop", None])
def test_execute_deepseek_accepts_finished(finish_reason):
    cfg, resp, _ = _mock_deepseek_reply("ok", finish_reason)

    with patch("scripts.llm_client.load_model_config", return_value=cfg), patch(
        "scripts.llm_client.requests.post", return_value=resp
    ):
        text, _ = execute_deepseek("p", "s", "test-key")

    assert text == "ok"

