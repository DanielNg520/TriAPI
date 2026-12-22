"""Minimal LLM client: DeepSeek (OpenAI-compatible HTTP API) + agy (local CLI),
plus execute_planner on OpenRouter.

Trimmed from the old pipeline's scripts/llm_client.py -- dropped Claude
CLI, Gemini, and Ollama. During DeepSeek's peak-billing window,
call_deepseek.py runs the task through execute_agy with the
deepseek.peak_fallback model and effort (owner, 2026-11-12). OpenRouter is
used only by execute_planner; its content-filter sanitizer lives in
scripts/openrouter_sanitizer.py. Kept: the two original working call paths,
agy's mandatory safety flags, and the argv-size guard (both were real
incidents in the old pipeline, see docstrings below).
"""

import json
import re
import subprocess
from datetime import datetime, timezone
from typing import Tuple
from zoneinfo import ZoneInfo

import requests
import yaml
from pathlib import Path

from scripts.cost import Usage
from scripts.holiday_calendar import known_holiday_dates
from scripts.openrouter_sanitizer import sanitize_for_openrouter_content_filter

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "model_config.yaml"
_RULES_PATH = Path(__file__).resolve().parent.parent / "RULES.md"
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")


def load_model_config() -> dict:
    with open(_CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_rules() -> str:
    """Hard rules shared by every DeepSeek/agy call -- see RULES.md."""
    return _RULES_PATH.read_text(encoding="utf-8")


def is_deepseek_peak_hours(cfg: dict | None = None) -> bool:
    """DeepSeek peak billing: Mon-Fri Beijing, not a merged known holiday, UTC hour in any peak window."""
    cfg = cfg or load_model_config()
    now = datetime.now(timezone.utc)
    beijing_now = now.astimezone(_BEIJING_TZ)
    if beijing_now.weekday() >= 5:
        return False
    if beijing_now.date().isoformat() in known_holiday_dates(cfg):
        return False
    windows = cfg["deepseek"]["peak_hours_utc"]
    return any(start <= now.hour < end for start, end in windows)


def execute_deepseek(prompt: str, system_prompt: str, api_key: str) -> tuple[str, Usage]:
    """Call DeepSeek's OpenAI-compatible chat completions endpoint.

    Returns (response_text, usage). Raises RuntimeError if the reply is incomplete (finish_reason present and not "stop").
    """
    cfg = load_model_config()
    ds = cfg["deepseek"]
    url = f"{ds['endpoint']}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": ds["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }
    if "thinking" in ds:
        payload["thinking"] = ds["thinking"]
    timeout = cfg["timeouts"]["http"]
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    choices = data.get("choices")
    if not choices:
        raise RuntimeError(f"DeepSeek API returned no choices: {json.dumps(data)[:500]}")
    response_text = choices[0]["message"]["content"]
    if response_text is None:
        raise RuntimeError(
            f"DeepSeek API returned null content (finish_reason="
            f"{choices[0].get('finish_reason')!r}): {json.dumps(data)[:500]}"
        )
    finish_reason = choices[0].get("finish_reason")
    if finish_reason is not None and finish_reason != "stop":
        raise RuntimeError(
            f"DeepSeek API reply incomplete (finish_reason={finish_reason!r}, "
            f"usage={data.get('usage')!r}): {json.dumps(data)[:500]}"
        )
    raw_usage = data.get("usage")
    if isinstance(raw_usage, dict):
        hit = raw_usage.get("prompt_cache_hit_tokens")
        miss = raw_usage.get("prompt_cache_miss_tokens")
        if hit is None or miss is None:
            prompt_tokens = raw_usage.get("prompt_tokens")
            hit, miss = (0, prompt_tokens) if prompt_tokens is not None else (None, None)
        output = raw_usage.get("completion_tokens")
    else:
        hit = miss = output = None
    return response_text, Usage(
        provider="deepseek",
        model=ds["model"],
        cache_hit_tokens=hit,
        cache_miss_tokens=miss,
        output_tokens=output,
    )


def _call_claude_cli(prompt: str, system_prompt: str, model: str | None, effort: str | None) -> str:
    """Run the local `claude` CLI as a pure text-in/text-out completion backend.

    `--tools ""` is mandatory, not optional: without it `claude -p` is fully
    agentic and can Read/Edit/Bash the caller's cwd directly instead of
    returning text -- a real incident in the old (dropped) pipeline, see
    its `_call_claude_cli` docstring (`scripts/llm_client.py`, git history only).
    """
    cmd = ["claude", "-p", "--tools", "", "--system-prompt", system_prompt]
    if model:
        cmd.extend(["--model", model])
    if effort:
        cmd.extend(["--effort", effort])
    result = subprocess.run(cmd, input=prompt, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def execute_planner(prompt: str, system_prompt: str, api_key: str) -> Tuple[str, int, int]:
    """Standing Planner role call -- drafts task breakdowns for Claude to
    review before dispatching. Not gated by DeepSeek peak-hours; see
    call_planner.py. Returns (response_text, input_tokens, output_tokens).

    Dispatches on config/model_config.yaml's planner.provider: "cli" runs
    the local `claude` CLI (no API cost, no token counts reported -- zeroed
    out); anything else (the standing default) calls OpenRouter.
    """
    cfg = load_model_config()
    plc = cfg["planner"]
    if plc.get("provider") == "cli":
        response_text = _call_claude_cli(prompt, system_prompt, plc.get("model"), plc.get("effort"))
        return response_text, 0, 0
    url = f"{plc['endpoint']}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": plc["model"],
        "messages": [
            {"role": "system", "content": sanitize_for_openrouter_content_filter(system_prompt)},
            {"role": "user", "content": sanitize_for_openrouter_content_filter(prompt)},
        ],
    }
    timeout = cfg["timeouts"]["http"]
    resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    choices = data.get("choices")
    if not choices:
        raise RuntimeError(f"OpenRouter API returned no choices: {json.dumps(data)[:500]}")
    response_text = choices[0]["message"]["content"]
    if response_text is None:
        raise RuntimeError(
            f"OpenRouter API returned null content (finish_reason="
            f"{choices[0].get('finish_reason')!r}): {json.dumps(data)[:500]}"
        )
    usage = data.get("usage", {})
    return response_text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


# agy -p requires its prompt as an argv element, not stdin (confirmed live
# in the old pipeline: piping stdin makes agy exit status 2). A prompt too
# large for the OS argv limit crashes subprocess.run() with an uncaught
# OSError instead of a controlled error -- guard against it before calling.
_AGY_MAX_PROMPT_CHARS = 100_000


def execute_agy(
    prompt: str,
    system_prompt: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> tuple[str, Usage]:
    """Run the local `agy` CLI with JSON output format.

    `--dangerously-skip-permissions --mode plan` are always set: without
    `--mode plan`, agy is a fully agentic CLI that can Read/Edit/Bash the
    live target repo directly instead of returning the edit as text for
    review -- a real incident in the old pipeline (two files written
    directly by agy mid-call, invisible to the caller). `--mode plan`
    suppresses the direct write while leaving the returned text unchanged,
    verified live in the old pipeline; it depends on the prompt itself
    explicitly instructing "reply with ... no other text" to override
    plan mode's default propose-and-ask framing -- keep that instruction
    in every prompt sent through this function.

    `model` and `effort` override the `agy` config block for one call
    (call_deepseek.py's peak-hours fallback passes `deepseek.peak_fallback`).

    Returns (response_text, usage) with response_text verbatim.
    """
    cfg = load_model_config()
    agy_cfg = cfg["agy"]
    full_prompt = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
    if len(full_prompt) > _AGY_MAX_PROMPT_CHARS:
        raise ValueError(
            f"agy prompt too large for argv: {len(full_prompt)} chars "
            f"(limit {_AGY_MAX_PROMPT_CHARS})"
        )
    resolved_model = model if model is not None else agy_cfg.get("model")
    resolved_effort = effort if effort is not None else agy_cfg.get("effort")
    cmd = ["agy", "-p", full_prompt]
    if resolved_model:
        cmd.extend(["--model", resolved_model])
    if resolved_effort:
        cmd.extend(["--effort", resolved_effort])
    cmd.extend(["--dangerously-skip-permissions", "--mode", "plan", "--output-format", "json"])
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=cfg["timeouts"]["agy_cli"]
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd, result.stdout, result.stderr)
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"agy returned non-JSON stdout: {result.stdout[:500]!r}") from e
    if data.get("status") != "SUCCESS" or not isinstance(data.get("response"), str):
        raise RuntimeError(
            f"agy status={data.get('status')!r} stderr_tail={result.stderr[-200:]!r}"
        )
    raw_usage = data.get("usage")
    if not isinstance(raw_usage, dict):
        raw_usage = {}
    return data["response"], Usage(
        provider="agy",
        model=resolved_model or "default",
        cache_hit_tokens=raw_usage.get("cache_read_tokens"),
        cache_miss_tokens=raw_usage.get("input_tokens"),
        output_tokens=raw_usage.get("output_tokens"),
    )


def extract_code_block(
    response: str,
    language: str = "python",
) -> str:
    language_pattern = rf"```{re.escape(language)}\n(.*?)\n```"
    match = re.search(language_pattern, response, re.DOTALL)
    if match:
        return match.group(1)

    bare_pattern = r"```\n(.*?)\n```"
    match = re.search(bare_pattern, response, re.DOTALL)
    if match:
        return match.group(1)

    raise ValueError("no fenced code block found")
