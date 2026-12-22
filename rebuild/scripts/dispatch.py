import glob
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from scripts.verify import verify_task

LEDGER_ENV = "DISPATCH_LEDGER_PATH"


def ledger_path() -> Path:
    return (
        Path(os.environ[LEDGER_ENV])
        if LEDGER_ENV in os.environ
        else Path.home() / ".local" / "state" / "dispatch-ledger" / "applied.sha256"
    )


def record_applied(file_path: str) -> None:
    digest = hashlib.sha256(Path(file_path).read_bytes()).hexdigest()
    ledger = ledger_path()
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a") as f:
        f.write(f"{digest}\n")


RESPONSES_ENV = "DISPATCH_RESPONSES_DIR"


def responses_dir() -> Path:
    return (
        Path(os.environ[RESPONSES_ENV])
        if RESPONSES_ENV in os.environ
        else Path(__file__).resolve().parents[1] / "logs" / "responses"
    )


def store_response(text: str) -> Path:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    directory = responses_dir()
    directory.mkdir(parents=True, exist_ok=True)
    response_path = directory / f"{digest}.txt"
    response_path.write_text(text, encoding="utf-8")
    return response_path


def load_stored_response(path: str | Path) -> str:
    directory = responses_dir().resolve()
    resolved_path = Path(path).resolve()
    if resolved_path.parent != directory:
        raise ValueError("response path is not directly inside the responses directory")
    file_bytes = resolved_path.read_bytes()
    expected_digest = hashlib.sha256(file_bytes).hexdigest()
    if resolved_path.stem != expected_digest:
        raise ValueError("response file stem does not match its content hash")
    return file_bytes.decode("utf-8")


OUTCOMES_ENV = "DISPATCH_OUTCOMES_PATH"


def outcomes_path() -> Path:
    return (
        Path(os.environ[OUTCOMES_ENV])
        if OUTCOMES_ENV in os.environ
        else Path(__file__).resolve().parents[1] / "logs" / "outcomes.jsonl"
    )


def record_outcome(
    response_sha: str,
    target: str | Path,
    outcome: str,
    reason: str,
    counts: dict | None = None,
) -> None:
    if outcome not in ("applied", "rolled_back", "refused"):
        raise ValueError(f"invalid outcome: {outcome!r}")
    entry = {
        "v": 1,
        "response_sha": response_sha,
        "target": str(Path(target).resolve()),
        "outcome": outcome,
        "reason": reason,
        "counts": counts,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    path = outcomes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def apply_change(
    file_path: str,
    new_content: str | None = None,
    search_replace_blocks: list[tuple[str, str]] | None = None,
) -> str:
    if (new_content is None) == (search_replace_blocks is None):
        raise ValueError("exactly one of new_content or search_replace_blocks must be provided")

    path = Path(file_path)
    raw_bytes = path.read_bytes()
    has_crlf = b"\r\n" in raw_bytes
    has_bare_lf = b"\n" in raw_bytes.replace(b"\r\n", b"")
    if has_crlf and has_bare_lf:
        raise ValueError(f"mixed line endings (both CRLF and LF) in file: {file_path}")
    if b"\r" in raw_bytes.replace(b"\r\n", b""):
        raise ValueError(f"lone CR (carriage return not followed by LF) in file: {file_path}")

    original = path.read_text(encoding="utf-8")

    if new_content is not None:
        final_content = new_content
    else:
        assert search_replace_blocks is not None
        for search_text, _ in search_replace_blocks:
            count = original.count(search_text)
            if count != 1:
                raise ValueError(
                    f"search_text must appear exactly once, found {count}: {search_text!r}"
                )

        final_content = original
        for search_text, replace_text in search_replace_blocks:
            final_content = final_content.replace(search_text, replace_text, 1)

    path.write_text(final_content, encoding="utf-8", newline="\r\n" if has_crlf else "\n")
    return original


def _saved_original_path(path: Path, original_bytes: bytes) -> Path:
    digest = hashlib.sha256(original_bytes).hexdigest()[:12]
    return path.with_name(f"{path.name}.{digest}.dispatch-orig")


def find_saved_original(path: str | Path) -> Path | None:
    p = Path(path)
    pattern = f"{glob.escape(p.name)}.????????????.dispatch-orig"
    matches = sorted(p.parent.glob(pattern))
    return matches[0] if matches else None


def _restore_original(
    file_path: str,
    original_bytes: bytes,
    applied_bytes: bytes,
) -> bool:
    path = Path(file_path)
    try:
        # The handle is the file that was compared, so it cannot overwrite a
        # replacement an editor swapped in; the re-read detects that swap.
        with path.open("r+b") as handle:
            current_bytes = handle.read()
            if current_bytes == applied_bytes:
                handle.seek(0)
                handle.write(original_bytes)
                handle.truncate()
    except FileNotFoundError:
        path.write_bytes(original_bytes)
    return path.read_bytes() == original_bytes


def _remove_saved_original(saved_path: Path) -> None:
    try:
        saved_path.unlink(missing_ok=True)
    except OSError as err:
        print(
            f"warning: could not remove saved original {saved_path}: {err!r}",
            file=sys.stderr,
        )


def _keep_saved_original(saved_path: Path, original_bytes: bytes) -> str:
    try:
        if not saved_path.is_file() or saved_path.read_bytes() != original_bytes:
            saved_path.write_bytes(original_bytes)
    except OSError as err:
        return f"; original could not be saved to {saved_path}: {err!r}"
    return f"; original saved to {saved_path}"


def _target_holds(file_path: str, original_bytes: bytes) -> bool:
    try:
        return Path(file_path).read_bytes() == original_bytes
    except OSError:
        return False


def _roll_back(
    file_path: str,
    original_bytes: bytes,
    applied_bytes: bytes,
    saved_path: Path,
) -> str | None:
    err: OSError | None = None
    try:
        restored = _restore_original(file_path, original_bytes, applied_bytes)
    except OSError as exc:
        err = exc
        restored = _target_holds(file_path, original_bytes)
    if restored:
        _remove_saved_original(saved_path)
        return None
    if err is None:
        message = "target edited during verification, kept as is"
        if not original_bytes:
            _remove_saved_original(saved_path)
            return message
        return message + _keep_saved_original(saved_path, original_bytes)
    return (
        f"rollback failed: {err!r}; check the target"
        + _keep_saved_original(saved_path, original_bytes)
    )


def _apply_failure(
    err: Exception,
    file_path: str,
    original_bytes: bytes,
    saved_path: Path | None,
) -> dict:
    summary = f"Dispatch error: {err}"
    evidence = {"dispatch_error": str(err)}
    if saved_path is None:
        return {
            "passed": False,
            "summary": summary,
            "evidence": evidence,
            "rolled_back": False,
        }
    try:
        current_bytes = Path(file_path).read_bytes()
    except OSError as read_err:
        message = f"cannot read target: {read_err!r}; original saved to {saved_path}"
        return {
            "passed": False,
            "summary": f"{summary}; {message}",
            "evidence": evidence,
            "rolled_back": False,
            "edit_kept": True,
        }
    if current_bytes != original_bytes:
        message = _roll_back(file_path, original_bytes, current_bytes, saved_path)
        if message is not None:
            return {
                "passed": False,
                "summary": f"{summary}; {message}",
                "evidence": evidence,
                "rolled_back": False,
                "edit_kept": True,
            }
        return {
            "passed": False,
            "summary": summary,
            "evidence": evidence,
            "rolled_back": True,
        }
    try:
        saved_path.unlink(missing_ok=True)
    except OSError as unlink_err:
        summary = f"{summary}; could not remove {saved_path}: {unlink_err!r}"
    return {
        "passed": False,
        "summary": summary,
        "evidence": evidence,
        "rolled_back": False,
    }


def dispatch_task(
    file_path: str,
    new_content: str | None = None,
    search_replace_blocks: list[tuple[str, str]] | None = None,
    allowed_function_name: str | None = None,
    allowed_line_range: tuple[int, int] | None = None,
    test_cmd: str | list[str] | None = None,
    cwd: str | None = None,
    timeout: int = 120,
    require_tests: bool = True,
) -> dict:
    saved_path = None
    original_bytes = b""
    try:
        original_bytes = Path(file_path).read_bytes()
        saved_path = _saved_original_path(Path(file_path), original_bytes)
        saved_path.write_bytes(original_bytes)
        original_content = apply_change(file_path, new_content, search_replace_blocks)
        applied_bytes = Path(file_path).read_bytes()
    except (ValueError, OSError) as err:
        return _apply_failure(err, file_path, original_bytes, saved_path)

    try:
        result = verify_task(
            file_path=file_path,
            before_content=original_content,
            expected_content=new_content,
            search_replace_blocks=search_replace_blocks,
            allowed_function_name=allowed_function_name,
            allowed_line_range=allowed_line_range,
            test_cmd=test_cmd,
            cwd=cwd,
            timeout=timeout,
            require_tests=require_tests,
        )
    except Exception as err:
        message = _roll_back(file_path, original_bytes, applied_bytes, saved_path)
        if message is not None:
            return {
                "passed": False,
                "summary": f"Verification error: {err!r}; {message}",
                "evidence": {"verification_error": repr(err)},
                "rolled_back": False,
                "edit_kept": True,
            }
        return {
            "passed": False,
            "summary": f"Verification error: {err!r}",
            "evidence": {"verification_error": repr(err)},
            "rolled_back": True,
        }
    except BaseException:
        message = _roll_back(file_path, original_bytes, applied_bytes, saved_path)
        if message is not None:
            print(message, file=sys.stderr)
        raise

    if result["passed"] is False:
        message = _roll_back(file_path, original_bytes, applied_bytes, saved_path)
        if message is not None:
            return {
                **result,
                "summary": f"{result['summary']}; {message}",
                "rolled_back": False,
                "edit_kept": True,
            }
        return {**result, "rolled_back": True}

    try:
        record_applied(file_path)
    except OSError as err:
        message = _roll_back(file_path, original_bytes, applied_bytes, saved_path)
        if message is not None:
            return {
                **result,
                "passed": False,
                "summary": f"Ledger error: {err!r}; {message}",
                "rolled_back": False,
                "edit_kept": True,
            }
        return {
            **result,
            "passed": False,
            "summary": f"Ledger error: {err!r}",
            "rolled_back": True,
        }
    try:
        saved_path.unlink(missing_ok=True)
    except OSError as err:
        return {
            **result,
            "summary": f"{result['summary']}; could not remove {saved_path}: {err!r}",
            "rolled_back": False,
        }
    return {**result, "rolled_back": False}
