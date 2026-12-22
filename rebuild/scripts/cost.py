from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import yaml

COST_LOG_ENV = "COST_LOG_PATH"

_V2_REQUIRED_KEYS = frozenset(
    {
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
)
_LEGACY_REQUIRED_KEYS = frozenset(
    {"task_id", "input_tokens", "output_tokens", "timestamp"}
)


@dataclass(frozen=True)
class Usage:
    provider: str
    model: str
    cache_hit_tokens: int | None
    cache_miss_tokens: int | None
    output_tokens: int | None


def cost_log_path() -> Path:
    return (
        Path(os.environ[COST_LOG_ENV])
        if COST_LOG_ENV in os.environ
        else Path(__file__).resolve().parents[1] / "logs" / "cost_log.jsonl"
    )


def _load_config(config_path: str | Path | None = None) -> dict:
    path = (
        Path(config_path)
        if config_path is not None
        else Path(__file__).resolve().parents[1] / "config" / "model_config.yaml"
    )
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _calculate_cost_from_config(
    usage: Usage,
    config: dict,
    peak: bool = False,
) -> float | None:
    model_pricing = config.get("model_pricing")
    if not isinstance(model_pricing, dict):
        return None
    pricing = model_pricing.get(usage.model)
    if not isinstance(pricing, dict):
        return None
    if (
        usage.cache_hit_tokens is None
        or usage.cache_miss_tokens is None
        or usage.output_tokens is None
    ):
        return None

    cost = (
        usage.cache_hit_tokens / 1_000_000 * pricing["cache_hit_per_mtok_usd"]
        + usage.cache_miss_tokens / 1_000_000 * pricing["cache_miss_per_mtok_usd"]
        + usage.output_tokens / 1_000_000 * pricing["output_per_mtok_usd"]
    )
    if peak:
        cost *= pricing["peak_multiplier"]
    return float(cost)


def calculate_cost(
    usage: Usage,
    peak: bool = False,
    config_path: str | Path | None = None,
) -> float | None:
    config = _load_config(config_path)
    return _calculate_cost_from_config(usage, config, peak=peak)


def log_cost(
    task_id: str,
    usage: Usage,
    response_sha: str | None,
    peak: bool | None = None,
    log_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict:
    path = Path(log_path) if log_path is not None else cost_log_path()
    cost_usd = calculate_cost(usage, peak=bool(peak), config_path=config_path)

    record = {
        "v": 2,
        "task_id": task_id,
        "provider": usage.provider,
        "model": usage.model,
        "cache_hit_tokens": usage.cache_hit_tokens,
        "cache_miss_tokens": usage.cache_miss_tokens,
        "output_tokens": usage.output_tokens,
        "peak": peak,
        "cost_usd": cost_usd,
        "response_sha": response_sha,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    return record


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_cost(value: object) -> bool:
    return value is None or (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_valid_v2(row: dict) -> bool:
    if not _V2_REQUIRED_KEYS.issubset(row):
        return False
    if not (_is_int(row["v"]) and row["v"] == 2):
        return False
    if not (
        isinstance(row["task_id"], str)
        and isinstance(row["provider"], str)
        and isinstance(row["model"], str)
        and isinstance(row["timestamp"], str)
    ):
        return False
    if not (
        (row["cache_hit_tokens"] is None or _is_int(row["cache_hit_tokens"]))
        and (row["cache_miss_tokens"] is None or _is_int(row["cache_miss_tokens"]))
        and (row["output_tokens"] is None or _is_int(row["output_tokens"]))
    ):
        return False
    if not (row["peak"] is None or isinstance(row["peak"], bool)):
        return False
    if not _is_cost(row["cost_usd"]):
        return False
    if not (row["response_sha"] is None or isinstance(row["response_sha"], str)):
        return False
    return True


def _is_valid_legacy(row: dict) -> bool:
    if not _LEGACY_REQUIRED_KEYS.issubset(row):
        return False
    return (
        isinstance(row["task_id"], str)
        and isinstance(row["timestamp"], str)
        and _is_int(row["input_tokens"])
        and _is_int(row["output_tokens"])
    )


def read_entries(
    log_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> tuple[list[dict], int]:
    path = Path(log_path) if log_path is not None else cost_log_path()
    if not path.exists():
        return [], 0

    config: dict | None = None
    entries: list[dict] = []
    skipped = 0

    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(row, dict):
                skipped += 1
                continue

            if "v" in row:
                if not _is_valid_v2(row):
                    skipped += 1
                    continue
                entries.append({**row, "legacy": False})
            else:
                if not _is_valid_legacy(row):
                    skipped += 1
                    continue
                if config is None:
                    config = _load_config(config_path)
                legacy_model = config.get("legacy_pricing_model")
                usage = Usage(
                    provider="deepseek",
                    model=legacy_model,
                    cache_hit_tokens=0,
                    cache_miss_tokens=row["input_tokens"],
                    output_tokens=row["output_tokens"],
                )
                entries.append(
                    {
                        "v": 2,
                        "task_id": row["task_id"],
                        "provider": "deepseek",
                        "model": legacy_model,
                        "cache_hit_tokens": 0,
                        "cache_miss_tokens": row["input_tokens"],
                        "output_tokens": row["output_tokens"],
                        "peak": None,
                        "cost_usd": _calculate_cost_from_config(usage, config),
                        "response_sha": None,
                        "timestamp": row["timestamp"],
                        "legacy": True,
                    }
                )

    return entries, skipped


def read_cost_summary(
    log_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict:
    entries, skipped_count = read_entries(log_path=log_path, config_path=config_path)

    total_input_tokens = 0
    total_output_tokens = 0
    total_cost_usd = 0.0
    legacy_count = 0
    unpriced_count = 0

    for entry in entries:
        if entry["cache_hit_tokens"] is not None:
            total_input_tokens += entry["cache_hit_tokens"]
        if entry["cache_miss_tokens"] is not None:
            total_input_tokens += entry["cache_miss_tokens"]
        if entry["output_tokens"] is not None:
            total_output_tokens += entry["output_tokens"]
        if entry["cost_usd"] is None:
            unpriced_count += 1
        else:
            total_cost_usd += entry["cost_usd"]
        if entry["legacy"]:
            legacy_count += 1

    return {
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_cost_usd": total_cost_usd,
        "entry_count": len(entries),
        "legacy_count": legacy_count,
        "unpriced_count": unpriced_count,
        "skipped_count": skipped_count,
    }


def check_budget(
    limit_usd: float,
    log_path: str | Path | None = None,
    config_path: str | Path | None = None,
) -> dict:
    summary = read_cost_summary(log_path=log_path, config_path=config_path)
    total = summary["total_cost_usd"]
    return {
        "under_limit": total <= limit_usd,
        "total_cost_usd": total,
        "limit_usd": limit_usd,
        "remaining_usd": limit_usd - total,
    }
