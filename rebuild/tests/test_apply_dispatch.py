import hashlib
import json
import os
import shlex
from pathlib import Path

import pytest

from scripts import apply_dispatch
from scripts.dispatch import ledger_path, outcomes_path, store_response


def write_response_text(text: str, tmp_path: Path) -> Path:
    return store_response(text)


def sha256_of(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def test_edit_success(capsys, tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("a\nb\n")
    response_text = (
        "<<<<<<< SEARCH\n"
        "a\n"
        "=======\n"
        "x\n"
        ">>>>>>> REPLACE\n"
    )
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(["--target", str(target), "--response", str(response)])

    assert result == 0
    assert target.read_text() == "x\nb\n"
    captured = capsys.readouterr()
    assert "PASSED" in captured.out
    assert "+1 -1" in captured.out
    ledger = ledger_path()
    lines = ledger.read_text().splitlines()
    assert lines == [sha256_of("x\nb\n")]


def test_edit_preserves_crlf(capsys, tmp_path):
    target = tmp_path / "target.txt"
    target.write_bytes(b"a\r\nb\r\n")
    response_text = (
        "<<<<<<< SEARCH\n"
        "a\n"
        "=======\n"
        "x\n"
        ">>>>>>> REPLACE\n"
    )
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(["--target", str(target), "--response", str(response)])

    assert result == 0
    assert target.read_bytes() == b"x\r\nb\r\n"
    captured = capsys.readouterr()
    assert "PASSED" in captured.out
    assert "+1 -1" in captured.out
    ledger = ledger_path()
    lines = ledger.read_text().splitlines()
    assert lines == [sha256_of("x\r\nb\r\n")]


def test_response_outside_responses_dir_returns_2(capsys, tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("unchanged\n")
    outside_response = tmp_path / "outside_response.txt"
    outside_response.write_text("not a stored response")

    result = apply_dispatch.main(["--target", str(target), "--response", str(outside_response)])

    assert result == 2
    assert target.read_text() == "unchanged\n"
    captured = capsys.readouterr()
    assert captured.out == ""


def test_search_not_present_returns_1(capsys, tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("a\nb\n")
    response_text = (
        "<<<<<<< SEARCH\n"
        "not there\n"
        "=======\n"
        "x\n"
        ">>>>>>> REPLACE\n"
    )
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(["--target", str(target), "--response", str(response)])

    assert result == 1
    assert target.read_text() == "a\nb\n"
    captured = capsys.readouterr()
    assert captured.err != ""
    assert captured.out == ""
    if ledger_path().exists():
        assert ledger_path().read_text() == ""


def test_new_success(capsys, tmp_path):
    target = tmp_path / "new_file.py"
    fenced_body = "def hello():\n    return 1"
    response_text = f"```python\n{fenced_body}\n```\n"
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 0
    assert target.read_text() == fenced_body + "\n"
    captured = capsys.readouterr()
    assert "PASSED" in captured.out
    ledger = ledger_path()
    assert ledger.read_text().splitlines() == [sha256_of(fenced_body + "\n")]


def test_new_shebang_file_is_executable(tmp_path):
    target = tmp_path / "new_file.py"
    fenced_body = "#!/usr/bin/env python3\ndef hello():\n    return 1"
    response_text = f"```python\n{fenced_body}\n```\n"
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 0
    assert os.access(target, os.X_OK)


def test_new_without_shebang_is_not_executable(tmp_path):
    target = tmp_path / "new_file.py"
    fenced_body = "def hello():\n    return 1"
    response_text = f"```python\n{fenced_body}\n```\n"
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 0
    assert not os.access(target, os.X_OK)


def test_new_target_exists_returns_1(capsys, tmp_path):
    target = tmp_path / "existing.txt"
    target.write_text("original\n")
    response_text = "```python\nnew content\n```\n"
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert target.read_text() == "original\n"
    captured = capsys.readouterr()
    assert captured.err != ""
    assert captured.out == ""


def test_new_no_fenced_block_returns_1(capsys, tmp_path):
    target = tmp_path / "no_block.txt"
    response_text = "no fenced code here"
    response = write_response_text(response_text, tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert not target.exists()
    captured = capsys.readouterr()
    assert captured.err != ""
    assert captured.out == ""


def test_new_verify_failure_rolled_back(capsys, monkeypatch, tmp_path):
    target = tmp_path / "rolled_back.txt"
    fenced_body = "temporary"
    response_text = f"```python\n{fenced_body}\n```\n"
    response = write_response_text(response_text, tmp_path)

    monkeypatch.setattr(
        "scripts.apply_dispatch.dispatch_task",
        lambda *a, **k: {
            "passed": False,
            "summary": "bad",
            "evidence": {},
            "rolled_back": True,
        },
    )

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert not target.exists()
    captured = capsys.readouterr()
    assert "FAILED (rolled back)" in captured.out


def test_new_verify_interrupt_before_write_retryable(capsys, monkeypatch, tmp_path):
    target = tmp_path / "interrupt_before.txt"
    response = write_response_text("```python\nnew content\n```\n", tmp_path)

    def fake(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("scripts.dispatch.verify_task", fake)

    with pytest.raises(KeyboardInterrupt):
        apply_dispatch.main(
            ["--target", str(target), "--response", str(response), "--new"]
        )

    assert not target.exists()

    monkeypatch.setattr(
        "scripts.dispatch.verify_task",
        lambda *a, **k: {"passed": True, "summary": "ok", "evidence": {}},
    )

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 0
    assert target.read_text() == "new content\n"


def test_new_verify_interrupt_after_edit_keeps_target(capsys, monkeypatch, tmp_path):
    target = tmp_path / "interrupt_after.txt"
    response = write_response_text("```python\nnew content\n```\n", tmp_path)

    def fake(*args, **kwargs):
        target.write_text("edited\n")
        raise KeyboardInterrupt

    monkeypatch.setattr("scripts.dispatch.verify_task", fake)

    with pytest.raises(KeyboardInterrupt):
        apply_dispatch.main(
            ["--target", str(target), "--response", str(response), "--new"]
        )

    assert target.read_text() == "edited\n"


def test_leftover_dispatch_orig_refuses_edit_mode(capsys, tmp_path):
    target, response = _make_edit(tmp_path)
    leftover = target.with_name(f"{target.name}.0123456789ab.dispatch-orig")
    leftover.write_bytes(b"old\n")

    assert apply_dispatch.main(["--target", str(target), "--response", str(response)]) == 1
    assert target.read_bytes() == b"a\nb\n"
    assert leftover.exists()

    leftover.unlink()
    assert apply_dispatch.main(["--target", str(target), "--response", str(response)]) == 0
    assert target.read_bytes() == b"x\nb\n"


def test_leftover_dispatch_orig_refuses_new_mode(capsys, tmp_path):
    target = tmp_path / "new_target.txt"
    target.write_text("partial")
    leftover = target.with_name(f"{target.name}.0123456789ab.dispatch-orig")
    leftover.write_bytes(b"")
    response = write_response_text("```python\nnew content\n```\n", tmp_path)

    assert apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    ) == 1
    assert str(leftover) in capsys.readouterr().err

    leftover.unlink()
    target.unlink()
    assert apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    ) == 0
    assert target.read_text() == "new content\n"


def test_new_verify_failure_after_edit_keeps_saved(capsys, monkeypatch, tmp_path):
    target = tmp_path / "failed_verify.txt"
    response = write_response_text("```python\nnew content\n```\n", tmp_path)

    def fake(target, old, new, args):
        target.write_text("edited\n")
        return {"passed": False, "summary": "bad", "evidence": {}, "rolled_back": True}

    monkeypatch.setattr("scripts.apply_dispatch.run_dispatch", fake)

    assert apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    ) == 1
    assert target.read_text() == "edited\n"


def _edit_check_script(tmp_path: Path) -> Path:
    script = tmp_path / "edit_check.py"
    script.write_text(
        "import pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text('edited\\n')\n"
        "sys.exit(int(sys.argv[2]))\n"
    )
    return script


def test_check_edit_new_exit_one_kept(capsys, tmp_path):
    target = tmp_path / "check_new.txt"
    response = write_response_text("```python\nnew\n```\n", tmp_path)
    script = _edit_check_script(tmp_path)
    check_cmd = shlex.join(["python3", str(script), str(target), "1"])

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new", "--check", check_cmd]
    )

    assert result == 1
    assert target.exists()
    assert target.read_text() == "edited\n"
    captured = capsys.readouterr()
    assert "FAILED (edit kept, not rolled back)" in captured.out
    assert list(tmp_path.glob("*.dispatch-orig")) == []


@pytest.mark.parametrize("exit_code", [0, 1])
def test_check_edit_existing_refused(capsys, tmp_path, exit_code):
    target = tmp_path / "check_existing.txt"
    target.write_text("a\nb\n")
    response = write_response_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n", tmp_path)
    script = _edit_check_script(tmp_path)
    check_cmd = shlex.join(["python3", str(script), str(target), str(exit_code)])

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--check", check_cmd]
    )

    assert result == 1
    assert target.read_text() == "edited\n"
    captured = capsys.readouterr()
    assert "FAILED (edit kept, not rolled back)" in captured.out
    origs = list(tmp_path.glob("*.dispatch-orig"))
    assert len(origs) == 1
    assert origs[0].read_text() == "a\nb\n"
    outcome = _assert_single_outcome(response, target, "refused")
    assert "kept as is" in outcome["reason"]


def test_new_dispatch_error_not_applied(capsys, monkeypatch, tmp_path):
    target = tmp_path / "dispatch_error.txt"
    response = write_response_text("```python\nbody\n```\n", tmp_path)

    monkeypatch.setattr(
        "scripts.apply_dispatch.dispatch_task",
        lambda *a, **k: {
            "passed": False,
            "summary": "Dispatch error: x",
            "evidence": {},
            "rolled_back": False,
        },
    )

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert not target.exists()
    captured = capsys.readouterr()
    assert "FAILED (not applied)" in captured.out


def test_check_exit_zero_applies(capsys, tmp_path):
    target = tmp_path / "check_ok.txt"
    target.write_text("a\nb\n")
    response = write_response_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n", tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--check", "python3 -c pass"]
    )

    assert result == 0
    assert target.read_text() == "x\nb\n"
    captured = capsys.readouterr()
    assert "PASSED" in captured.out


def test_check_nonzero_rolls_back(capsys, tmp_path):
    target = tmp_path / "check_fail.txt"
    target.write_text("a\nb\n")
    response = write_response_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n", tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--check", "python3 -c 'import sys; sys.exit(1)'"]
    )

    assert result == 1
    assert target.read_text() == "a\nb\n"
    captured = capsys.readouterr()
    assert "FAILED (rolled back)" in captured.out


def test_test_without_counts_still_rolls_back(capsys, tmp_path):
    target = tmp_path / "test_no_counts.txt"
    target.write_text("a\nb\n")
    response = write_response_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n", tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--test", "python3 -c pass"]
    )

    assert result == 1
    assert target.read_text() == "a\nb\n"


def _make_edit(tmp_path: Path, content: bytes = b"a\nb\n", search: str = "a") -> tuple[Path, Path]:
    target = tmp_path / "target.txt"
    target.write_bytes(content)
    response_text = (
        f"<<<<<<< SEARCH\n{search}\n"
        "=======\n"
        "x\n>>>>>>> REPLACE\n"
    )
    return target, store_response(response_text)


def _assert_single_outcome(response: Path, target: Path, outcome: str) -> dict:
    lines = outcomes_path().read_text().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["v"] == 1
    assert row["response_sha"] == response.stem
    assert row["target"] == str(target.resolve())
    assert row["outcome"] == outcome
    assert isinstance(row["timestamp"], str) and row["timestamp"]
    assert "reason" in row
    return row


@pytest.mark.parametrize(
    ("content", "search", "extra_args", "expected_zero", "expected_outcome", "require_reason"),
    [
        pytest.param(b"a\nb\n", "a", [], True, "applied", False, id="applied_no_verifier"),
        pytest.param(
            b"a\nb\n",
            "a",
            ["--check", "python3 -c 'raise SystemExit(1)'"],
            False,
            "rolled_back",
            True,
            id="check_failed",
        ),
        pytest.param(b"a\nb\n", "missing", [], False, "refused", False, id="search_missing"),
        pytest.param(b"a\r\nb\nc\n", "b", [], False, "refused", False, id="mixed_line_endings"),
    ],
)
def test_record_outcome_cases(
    tmp_path,
    content: bytes,
    search: str,
    extra_args: list[str],
    expected_zero: bool,
    expected_outcome: str,
    require_reason: bool,
):
    target, response = _make_edit(tmp_path, content=content, search=search)

    result = apply_dispatch.main(["--target", str(target), "--response", str(response), *extra_args])

    assert (result == 0) is expected_zero
    if not expected_zero:
        assert target.read_bytes() == content
    row = _assert_single_outcome(response, target, expected_outcome)
    assert row["counts"] is None
    if require_reason:
        assert isinstance(row["reason"], str) and row["reason"]


def test_missing_response_file_returns_2(capsys, tmp_path):
    target, response = _make_edit(tmp_path)
    response.unlink()

    result = apply_dispatch.main(["--target", str(target), "--response", str(response)])

    assert result == 2
    assert target.read_bytes() == b"a\nb\n"
    captured = capsys.readouterr()
    assert captured.err.strip()
    assert captured.out == ""
    assert not outcomes_path().exists()


def test_new_unwritable_parent_records_refused(capsys, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    target = blocker / "new.py"
    response = store_response("```python\nx = 1\n```\n")

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert "FAILED (not applied)" in capsys.readouterr().out
    _assert_single_outcome(response, target, "refused")
    assert blocker.is_file()


def test_new_chmod_failure_leaves_no_target(monkeypatch, tmp_path):
    target = tmp_path / "new.py"
    response = store_response("```python\n#!/usr/bin/env python3\nx = 1\n```\n")

    def fail_chmod(self, mode):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "chmod", fail_chmod)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--new"]
    )

    assert result == 1
    assert not target.exists()
    _assert_single_outcome(response, target, "refused")


@pytest.mark.parametrize(
    ("search", "expected"),
    [("a", 0), ("missing", 1)],
)
def test_unwritable_outcome_log_keeps_exit_code(
    capsys, monkeypatch, tmp_path, search, expected
):
    target, response = _make_edit(tmp_path, search=search)

    def fail_record_outcome(*args):
        raise OSError("full")

    monkeypatch.setattr(apply_dispatch, "record_outcome", fail_record_outcome)

    result = apply_dispatch.main(["--target", str(target), "--response", str(response)])

    assert result == expected
    assert "outcome not recorded" in capsys.readouterr().err


def test_record_outcome_test_counts(tmp_path):
    target, response = _make_edit(tmp_path)

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--test", 'python3 -c \'print("3 passed")\'']
    )

    assert result == 0
    row = _assert_single_outcome(response, target, "applied")
    assert row["counts"]["passed"] == 3


def test_response_outside_responses_dir_records_nothing(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("a\nb\n")
    outside_response = tmp_path / "outside.txt"
    outside_response.write_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n")

    rc = apply_dispatch.main(["--target", str(target), "--response", str(outside_response)])

    assert rc == 2
    assert not outcomes_path().exists()


def test_test_and_check_mutually_exclusive(tmp_path):
    target = tmp_path / "mutual_exclusion.txt"
    target.write_text("a\nb\n")
    response = write_response_text("<<<<<<< SEARCH\na\n=======\nx\n>>>>>>> REPLACE\n", tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        apply_dispatch.main(
            ["--target", str(target), "--response", str(response), "--test", "python3 -c pass", "--check", "python3 -c pass"]
        )

    assert excinfo.value.code == 2


def test_expect_sha256_match_applies(tmp_path):
    target, response = _make_edit(tmp_path)
    fingerprint = sha256_of("a\nb\n")

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--expect-sha256", fingerprint]
    )

    assert result == 0
    assert target.read_text() == "x\nb\n"
    assert ledger_path().read_text().splitlines() == [sha256_of("x\nb\n")]


def test_expect_sha256_uppercase_applies(tmp_path):
    target, response = _make_edit(tmp_path)
    fingerprint = sha256_of("a\nb\n").upper()

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--expect-sha256", fingerprint]
    )

    assert result == 0
    assert target.read_text() == "x\nb\n"


def test_expect_sha256_crlf_match_applies(tmp_path):
    target, response = _make_edit(tmp_path, content=b"a\r\nb\r\n")
    fingerprint = sha256_of("a\nb\n")

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--expect-sha256", fingerprint]
    )

    assert result == 0
    assert target.read_bytes() == b"x\r\nb\r\n"


def test_expect_sha256_stale_target_refuses(capsys, tmp_path):
    target, response = _make_edit(tmp_path)
    fingerprint = sha256_of("a\nb\n")
    target.write_bytes(b"edited elsewhere\na\nb\n")

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--expect-sha256", fingerprint]
    )

    assert result == 1
    assert target.read_bytes() == b"edited elsewhere\na\nb\n"
    captured = capsys.readouterr()
    assert "target changed" in captured.err
    row = _assert_single_outcome(response, target, "refused")
    assert isinstance(row["reason"], str) and row["reason"]
    if ledger_path().exists():
        assert ledger_path().read_text() == ""


def test_expect_sha256_stale_target_search_missing(capsys, tmp_path):
    target, response = _make_edit(tmp_path, search="not there")
    fingerprint = sha256_of("a\nb\n")
    target.write_bytes(b"edited elsewhere\n")

    result = apply_dispatch.main(
        ["--target", str(target), "--response", str(response), "--expect-sha256", fingerprint]
    )

    assert result == 1
    captured = capsys.readouterr()
    assert "target changed" in captured.err


def test_expect_sha256_with_new_exits_2(tmp_path):
    target = tmp_path / "new_file.py"
    response = write_response_text("```python\nnew content\n```\n", tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        apply_dispatch.main(
            [
                "--target",
                str(target),
                "--response",
                str(response),
                "--new",
                "--expect-sha256",
                sha256_of("anything\n"),
            ]
        )

    assert excinfo.value.code == 2
    assert not target.exists()
