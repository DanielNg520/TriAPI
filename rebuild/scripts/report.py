#!/usr/bin/env python3
"""Spend and effectiveness report over the cost and outcome logs."""
import argparse
import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import cost, dispatch

_VALID_OUTCOMES = frozenset({"applied", "rolled_back", "refused"})
_METRIC_HEADERS = ["Calls", "Input", "Cache Hit", "Output", "Cost (USD)", "Unpriced"]


def read_outcomes(path: Path | str) -> tuple[list[dict], int]:
    rows: list[dict] = []
    skipped = 0
    try:
        with Path(path).open("rb") as fh:
            for raw in fh:
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    skipped += 1
                    continue
                if (
                    not isinstance(obj, dict)
                    or not isinstance(obj.get("response_sha"), str)
                    or not isinstance(obj.get("outcome"), str)
                    or obj["outcome"] not in _VALID_OUTCOMES
                ):
                    skipped += 1
                    continue
                rows.append(obj)
    except FileNotFoundError:
        return [], 0
    return rows, skipped


def _empty_bucket() -> dict:
    return {
        "calls": 0,
        "input_tokens": 0,
        "cache_hit_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0.0,
        "unpriced": 0,
    }


def _model_key(row: dict) -> str:
    model = row.get("model") or "unknown"
    if row.get("legacy"):
        return f"legacy (priced as {model})"
    provider = row.get("provider") or "unknown"
    return f"{provider}/{model}"


def _group_rows(rows: list[dict], key_fn) -> dict[str, dict]:
    groups: dict[str, dict] = {}
    for row in rows:
        key = key_fn(row)
        bucket = groups.get(key)
        if bucket is None:
            bucket = _empty_bucket()
            groups[key] = bucket
        hit = row.get("cache_hit_tokens") or 0
        miss = row.get("cache_miss_tokens") or 0
        out = row.get("output_tokens") or 0
        cost_usd = row.get("cost_usd")
        bucket["calls"] += 1
        bucket["input_tokens"] += hit + miss
        bucket["cache_hit_tokens"] += hit
        bucket["output_tokens"] += out
        if cost_usd is None:
            bucket["unpriced"] += 1
        else:
            bucket["cost_usd"] += cost_usd
    return groups


def _sort_desc(groups: dict[str, dict]) -> dict[str, dict]:
    return dict(
        sorted(groups.items(), key=lambda kv: (-kv[1]["cost_usd"], -kv[1]["calls"], kv[0]))
    )


def build_report(rows: list[dict], outcomes: list[dict], since: str | None = None) -> dict:
    if since is not None:
        filtered = [r for r in rows if (r.get("timestamp") or "")[:10] >= since]
    else:
        filtered = list(rows)

    totals = _group_rows(filtered, lambda _: "_").get("_", _empty_bucket())
    by_day = dict(sorted(_group_rows(filtered, lambda r: (r.get("timestamp") or "")[:10]).items()))
    by_model = _sort_desc(_group_rows(filtered, _model_key))
    by_task = _sort_desc(_group_rows(filtered, lambda r: r.get("task_id") or "stdin"))

    outcomes_by_sha: dict[str, set[str]] = defaultdict(set)
    for item in outcomes:
        sha = item.get("response_sha")
        outcome = item.get("outcome")
        if isinstance(sha, str) and sha and isinstance(outcome, str):
            outcomes_by_sha[sha].add(outcome)

    sha_rows = [r for r in filtered if isinstance(r.get("response_sha"), str) and r["response_sha"]]
    accepted_shas: set[str] = set()
    rejected_shas: set[str] = set()
    no_outcome_shas: set[str] = set()
    for sha in {r["response_sha"] for r in sha_rows}:
        outs = outcomes_by_sha.get(sha)
        if not outs:
            no_outcome_shas.add(sha)
        elif "applied" in outs:
            accepted_shas.add(sha)
        else:
            rejected_shas.add(sha)

    accepted = len(accepted_shas)
    rejected = len(rejected_shas)
    decided = accepted + rejected
    rejected_cost = sum(
        (r.get("cost_usd") or 0.0) for r in sha_rows if r["response_sha"] in rejected_shas
    )
    decided_cost = sum(
        (r.get("cost_usd") or 0.0)
        for r in sha_rows
        if r["response_sha"] in accepted_shas or r["response_sha"] in rejected_shas
    )

    effectiveness = {
        "accepted": accepted,
        "rejected": rejected,
        "no_outcome": len(no_outcome_shas),
        "accept_rate": (accepted / decided) if decided else None,
        "rejected_cost_usd": rejected_cost,
        "cost_per_applied_usd": (decided_cost / accepted) if accepted else None,
    }

    task_counts: dict[str, int] = defaultdict(int)
    for row in filtered:
        if row.get("legacy"):
            continue
        tid = row.get("task_id")
        if tid and tid != "stdin":
            task_counts[tid] += 1
    retries = dict(
        sorted(
            ((tid, count - 1) for tid, count in task_counts.items() if count > 1),
            key=lambda kv: (-kv[1], kv[0]),
        )
    )

    return {
        "totals": totals,
        "by_day": by_day,
        "by_model": by_model,
        "by_task": by_task,
        "effectiveness": effectiveness,
        "retries": retries,
    }


def _fmt_money(val: float | None) -> str:
    return "n/a" if val is None else f"${val:.4f}"


def _fmt_rate(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.1%}"


def _bucket_cells(bucket: dict) -> list[str]:
    return [
        str(bucket["calls"]),
        str(bucket["input_tokens"]),
        str(bucket["cache_hit_tokens"]),
        str(bucket["output_tokens"]),
        _fmt_money(bucket["cost_usd"]),
        str(bucket["unpriced"]),
    ]


def _print_table(
    title: str,
    headers: list[str],
    table_rows: list[list[str]],
    right_align: set[int] | None = None,
) -> None:
    print(title)
    if not table_rows:
        print("  (none)")
        print()
        return
    align_right = right_align or set()
    widths = [max(len(headers[i]), *(len(r[i]) for r in table_rows)) for i in range(len(headers))]

    def fmt_row(cells: list[str]) -> str:
        return "  ".join(
            cell.rjust(widths[i]) if i in align_right else cell.ljust(widths[i])
            for i, cell in enumerate(cells)
        )

    print(fmt_row(headers))
    print("  ".join("-" * w for w in widths))
    for row in table_rows:
        print(fmt_row(row))
    print()


def _parse_date(value: str) -> str:
    if len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise argparse.ArgumentTypeError(f"invalid date {value!r}; expected YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}: {exc}") from exc
    return value


def _parse_non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer {value!r}") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("--top must be >= 0")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Spend and effectiveness report.")
    parser.add_argument("--since", type=_parse_date, default=None, help="Filter rows from YYYY-MM-DD")
    parser.add_argument("--top", type=_parse_non_negative_int, default=10, help="Limit top tasks and retries")
    args = parser.parse_args(argv)

    cost_rows, cost_skipped = cost.read_entries()
    outcome_rows, outcome_skipped = read_outcomes(dispatch.outcomes_path())
    report = build_report(cost_rows, outcome_rows, since=args.since)

    _print_table("Totals", _METRIC_HEADERS, [_bucket_cells(report["totals"])], set(range(6)))
    _print_table(
        "By Day",
        ["Day", *_METRIC_HEADERS],
        [[day, *_bucket_cells(b)] for day, b in report["by_day"].items()],
        set(range(1, 7)),
    )
    _print_table(
        "By Model",
        ["Model", *_METRIC_HEADERS],
        [[model, *_bucket_cells(b)] for model, b in report["by_model"].items()],
        set(range(1, 7)),
    )
    _print_table(
        f"Top Tasks (top {args.top})",
        ["Task", *_METRIC_HEADERS],
        [[task, *_bucket_cells(b)] for task, b in list(report["by_task"].items())[: args.top]],
        set(range(1, 7)),
    )

    eff = report["effectiveness"]
    _print_table(
        "Effectiveness",
        ["Metric", "Value"],
        [
            ["Accepted", str(eff["accepted"])],
            ["Rejected", str(eff["rejected"])],
            ["No outcome", str(eff["no_outcome"])],
            ["Accept rate", _fmt_rate(eff["accept_rate"])],
            ["Rejected cost (USD)", _fmt_money(eff["rejected_cost_usd"])],
            ["Cost per applied (USD)", _fmt_money(eff["cost_per_applied_usd"])],
        ],
        {1},
    )
    _print_table(
        f"Retries (top {args.top})",
        ["Task", "Retries"],
        [[task, str(count)] for task, count in list(report["retries"].items())[: args.top]],
        {1},
    )
    print(f"Skipped lines: cost={cost_skipped}, outcomes={outcome_skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
