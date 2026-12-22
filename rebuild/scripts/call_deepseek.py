#!/usr/bin/env python3
"""CLI: send a code-writing task to DeepSeek, print the raw response.

Usage:
    python3 call_deepseek.py --prompt-file task.md --system-file system.md
    echo "..." | python3 call_deepseek.py --system-file system.md

Intended caller: a human/agent supervisor who writes a strict, detailed
prompt per function/section/task, reviews this script's stdout before
applying anything -- this script never touches the target repo itself.
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import cost, dispatch, holiday_calendar, llm_client, secrets_loader


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--prompt-file", type=Path, help="Task prompt file; reads stdin if omitted")
    ap.add_argument(
        "--system-file",
        type=Path,
        required=True,
        help="System prompt file (the strict instructions/constraints for this task)",
    )
    ap.add_argument("--task-id", default=None, help="Task id for cost log (default: prompt filename or 'stdin')")
    ap.add_argument("--no-fallback", action="store_true", help="Fail fast during DeepSeek peak hours instead of using the agy peak fallback")
    args = ap.parse_args()

    prompt = args.prompt_file.read_text() if args.prompt_file else sys.stdin.read()
    system_prompt = llm_client.load_rules() + "\n\n" + args.system_file.read_text()

    task_id = args.task_id or (args.prompt_file.stem if args.prompt_file else "stdin")

    cfg = llm_client.load_model_config()
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    refreshed_years = holiday_calendar.refresh_if_stale(cfg, today)
    if refreshed_years:
        print(f"[HOLIDAYS] refreshed years: {', '.join(map(str, refreshed_years))}", file=sys.stderr)

    if llm_client.is_deepseek_peak_hours():
        if args.no_fallback:
            print(
                "[BLOCKED] DeepSeek peak hours active and fallback disabled for this call",
                file=sys.stderr,
            )
            return 1
        fallback = cfg["deepseek"]["peak_fallback"]
        print(
            f"[FALLBACK] DeepSeek peak billing window active -- using agy {fallback['model']} (effort {fallback['effort']})",
            file=sys.stderr,
        )
        response, usage = llm_client.execute_agy(
            prompt, system_prompt, model=fallback["model"], effort=fallback["effort"]
        )
        peak = True
        suffix = " (agy peak fallback)"
    else:
        limit = llm_client.load_model_config()["deepseek"]["spend_limit_usd"]
        budget = cost.check_budget(limit)
        if not budget["under_limit"]:
            print(
                f"[BLOCKED] Cumulative spend ${budget['total_cost_usd']:.4f} exceeds limit ${limit:.2f}",
                file=sys.stderr,
            )
            return 1

        secrets = secrets_loader.load_secrets()
        response, usage = llm_client.execute_deepseek(
            prompt, system_prompt, secrets["deepseek_api_key"]
        )
        peak = False
        suffix = ""

    print(response)
    saved = dispatch.store_response(response)
    print(f"[response] {saved}", file=sys.stderr)
    row = cost.log_cost(task_id, usage, saved.stem, peak=peak)
    cost_str = f"{row['cost_usd']:.6f}" if row["cost_usd"] is not None else "n/a"
    print(
        f"[tokens] hit={usage.cache_hit_tokens} miss={usage.cache_miss_tokens} out={usage.output_tokens} cost_usd={cost_str}{suffix}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
