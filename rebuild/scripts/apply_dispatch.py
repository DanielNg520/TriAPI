from __future__ import annotations

import argparse
import difflib
import hashlib
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts._root_edit_blocks import apply_edit_blocks
from scripts.dispatch import (
    dispatch_task,
    find_saved_original,
    load_stored_response,
    record_outcome,
)
from scripts.llm_client import extract_code_block


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--response", required=True, type=Path)
    parser.add_argument("--new", action="store_true")
    parser.add_argument("--expect-sha256")
    parser.add_argument("--language", default="python")
    tests = parser.add_mutually_exclusive_group()
    tests.add_argument("--test")
    tests.add_argument("--check")
    parser.add_argument("--cwd", type=Path)
    args = parser.parse_args(argv)
    if args.new and args.expect_sha256 is not None:
        parser.error("--expect-sha256 cannot be combined with --new")
    return args


def prepare_edit(target: Path, response_text: str, expect_sha256: str | None = None) -> tuple[str, str]:
    old_content = target.read_text(encoding="utf-8")
    if expect_sha256 is not None:
        actual = hashlib.sha256(old_content.encode("utf-8")).hexdigest()
        if actual != expect_sha256.lower():
            raise ValueError(
                "target changed since the patch was generated; regenerate the patch"
            )
    new_content, error = apply_edit_blocks(old_content, response_text)
    if new_content is None:
        raise ValueError(error)
    return old_content, new_content


def prepare_new(target: Path, response_text: str, language: str) -> tuple[str, str]:
    if target.exists():
        raise ValueError("target already exists")
    content = extract_code_block(response_text, language)
    if not content.endswith("\n"):
        content += "\n"
    return "", content


def run_dispatch(
    target: Path,
    old_content: str,
    new_content: str,
    args: argparse.Namespace,
) -> dict:
    test_cmd = shlex.split(args.test) if args.test else shlex.split(args.check) if args.check else None
    return dispatch_task(
        target,
        new_content=new_content,
        test_cmd=test_cmd,
        cwd=args.cwd,
        require_tests=args.check is None,
    )


def diffstat(old_content: str, new_content: str) -> tuple[int, int]:
    added = removed = 0
    for line in difflib.unified_diff(
        old_content.splitlines(), new_content.splitlines(), lineterm=""
    ):
        if line.startswith(("+++", "---")):
            continue
        if line.startswith("+"):
            added += 1
        elif line.startswith("-"):
            removed += 1
    return added, removed


def print_summary(
    target: Path,
    old_content: str,
    new_content: str,
    result: dict,
) -> int:
    added, removed = diffstat(old_content, new_content)
    if result["passed"]:
        status = "PASSED"
    elif result.get("rolled_back"):
        status = "FAILED (rolled back)"
    elif result.get("edit_kept"):
        status = "FAILED (edit kept, not rolled back)"
    else:
        status = "FAILED (not applied)"
    print(f"{status}: {result['summary']} +{added} -{removed}")
    return 0 if result["passed"] else 1


def _log_outcome(
    response_sha: str,
    target: Path,
    outcome: str,
    reason: str,
    counts: dict | None = None,
) -> None:
    try:
        record_outcome(response_sha, target, outcome, reason, counts)
    except OSError as exc:
        print(f"warning: outcome not recorded: {exc!r}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        response_text = load_stored_response(args.response)
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        saved = find_saved_original(args.target)
        if saved is not None:
            raise ValueError(
                f"an earlier run on this target was interrupted or kept an edit; the original is saved at {saved} (empty means the target was new). Reconcile the target, delete the saved file, then rerun"
            )
        if args.new:
            old_content, new_content = prepare_new(args.target, response_text, args.language)
        else:
            old_content, new_content = prepare_edit(
                args.target, response_text, args.expect_sha256
            )
    except (ValueError, OSError) as exc:
        _log_outcome(args.response.stem, args.target, "refused", str(exc))
        print(exc, file=sys.stderr)
        return 1

    try:
        if args.new:
            args.target.parent.mkdir(parents=True, exist_ok=True)
            args.target.touch()
            if new_content.startswith("#!"):
                mode = args.target.stat().st_mode
                args.target.chmod(mode | ((mode & 0o444) >> 2))

        result = run_dispatch(args.target, old_content, new_content, args)
    except OSError as exc:
        result = {
            "passed": False,
            "summary": f"Dispatch error: {exc}",
            "rolled_back": False,
        }
    finally:
        # Rollback leaves a new target empty; non-empty content is verified or edited by someone else.
        if args.new and args.target.is_file() and args.target.stat().st_size == 0:
            args.target.unlink(missing_ok=True)

    if result["passed"]:
        outcome = "applied"
    elif result.get("rolled_back"):
        outcome = "rolled_back"
    else:
        outcome = "refused"

    counts = None
    if args.test:
        evidence = result.get("evidence") or {}
        test_run = evidence.get("test_run") or {}
        counts = test_run.get("counts")

    _log_outcome(args.response.stem, args.target, outcome, result["summary"], counts)
    return print_summary(args.target, old_content, new_content, result)


if __name__ == "__main__":
    raise SystemExit(main())
