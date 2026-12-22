import hashlib
import sys

import pytest
from unittest.mock import patch

from scripts.dispatch import apply_change, dispatch_task


def test_apply_change_new_content(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("old\n")

    original = apply_change(path, new_content="new\n")

    assert original == "old\n"
    assert path.read_text() == "new\n"


def test_apply_change_search_replace_blocks(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("aaa bbb ccc\n")

    apply_change(path, search_replace_blocks=[("aaa", "xxx"), ("ccc", "zzz")])

    assert path.read_text() == "xxx bbb zzz\n"


def test_apply_change_missing_or_duplicate_search_blocks(tmp_path):
    duplicate_path = tmp_path / "duplicate.txt"
    duplicate_path.write_text("aaa bbb aaa\n")
    original_duplicate = duplicate_path.read_text()

    with pytest.raises(ValueError):
        apply_change(duplicate_path, search_replace_blocks=[("aaa", "x")])
    assert duplicate_path.read_text() == original_duplicate

    missing_path = tmp_path / "missing.txt"
    missing_path.write_text("bbb\n")
    original_missing = missing_path.read_text()

    with pytest.raises(ValueError):
        apply_change(missing_path, search_replace_blocks=[("aaa", "x")])
    assert missing_path.read_text() == original_missing


def test_dispatch_task_success(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": True, "summary": "ok", "evidence": {}}
        result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is True
    assert result["rolled_back"] is False
    assert path.read_text() == "new\n"


def test_dispatch_task_verification_failure_triggers_rollback(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": False, "summary": "bad", "evidence": {}}
        result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is True
    assert path.read_text() == "old\n"


def test_dispatch_task_apply_error_returns_failure(tmp_path):
    path = tmp_path / "file.txt"
    path.write_text("aaa aaa\n")
    original = path.read_text()

    with patch("scripts.dispatch.verify_task") as mock_verify:
        result = dispatch_task(path, search_replace_blocks=[("aaa", "x")])

    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert "Dispatch error" in result["summary"]
    assert path.read_text() == original
    mock_verify.assert_not_called()


def test_dispatch_task_verify_exception_rolls_back(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_text("old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = FileNotFoundError("PYTHONPATH=core")
        result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is True
    assert "Verification error" in result["summary"]
    assert path.read_text() == "old\n"
    assert not isolated_ledger.exists()


def test_dispatch_task_verify_interrupt_restores_and_reraises(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_text("old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = KeyboardInterrupt
        with pytest.raises(KeyboardInterrupt):
            dispatch_task(path, new_content="new\n")

    assert path.read_text() == "old\n"
    assert not isolated_ledger.exists()


@pytest.mark.parametrize(
    "outcome",
    [
        {"passed": False, "summary": "bad", "evidence": {}},
        RuntimeError("boom"),
    ],
)
def test_dispatch_task_target_changed_during_verify_keeps_edit(tmp_path, isolated_ledger, outcome):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\r\n")
    edited = b"edited\r\n"

    def verify_side_effect(*args, **kwargs):
        path.write_bytes(edited)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == edited
    orig_files = list(tmp_path.glob("file.txt.*.dispatch-orig"))
    assert len(orig_files) == 1
    digest = hashlib.sha256(b"old\r\n").hexdigest()[:12]
    expected_name = f"file.txt.{digest}.dispatch-orig"
    assert orig_files[0].name == expected_name
    assert orig_files[0].read_bytes() == b"old\r\n"
    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert result["edit_kept"] is True
    assert "kept as is" in result["summary"]
    assert not isolated_ledger.exists()


def test_dispatch_task_target_changed_during_verify_interrupt(tmp_path, isolated_ledger, capsys):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\r\n")
    edited = b"edited\r\n"

    def verify_side_effect(*args, **kwargs):
        path.write_bytes(edited)
        raise KeyboardInterrupt

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        with pytest.raises(KeyboardInterrupt):
            dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == edited
    orig_files = list(tmp_path.glob("file.txt.*.dispatch-orig"))
    assert len(orig_files) == 1
    assert orig_files[0].read_bytes() == b"old\r\n"
    assert "kept as is" in capsys.readouterr().err


def test_dispatch_task_real_verifier_target_changed_keeps_edit(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")
    code = f"from pathlib import Path; Path({str(path)!r}).write_bytes(b'edited\\n')"

    result = dispatch_task(
        path,
        new_content="new\n",
        test_cmd=[sys.executable, "-c", code],
        require_tests=False,
    )

    assert path.read_bytes() == b"edited\n"
    assert result["passed"] is False
    assert result["edit_kept"] is True


def test_dispatch_task_target_deleted_during_verify_restores(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    def verify_side_effect(*args, **kwargs):
        path.unlink()
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == b"old\n"
    assert result["rolled_back"] is True
    assert "edit_kept" not in result
    assert not list(tmp_path.glob("file.txt.*.dispatch-orig"))


def test_dispatch_task_unedited_failure_has_no_edit_kept(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": False, "summary": "bad", "evidence": {}}
        result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == b"old\n"
    assert result["rolled_back"] is True
    assert "edit_kept" not in result
    assert not list(tmp_path.glob("file.txt.*.dispatch-orig"))


@pytest.mark.parametrize(
    "new_content,delete_during_verify",
    [("new\n", True), ("new", False)],
)
def test_dispatch_task_crlf_target_restores_exact_bytes(
    tmp_path, isolated_ledger, new_content, delete_during_verify
):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\r\n")

    def verify_side_effect(*args, **kwargs):
        if delete_during_verify:
            path.unlink()
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content=new_content)

    assert path.read_bytes() == b"old\r\n"
    assert result["rolled_back"] is True
    assert not list(tmp_path.glob("file.txt.*.dispatch-orig"))


def test_apply_change_search_replace_blocks_preserves_crlf(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"aaa bbb ccc\r\n")

    original = apply_change(path, search_replace_blocks=[("aaa", "xxx")])

    assert original == "aaa bbb ccc\n"
    assert path.read_bytes() == b"xxx bbb ccc\r\n"


def test_apply_change_new_content_writes_crlf_for_crlf_file(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\r\n")

    original = apply_change(path, new_content="new\n")

    assert original == "old\n"
    assert path.read_bytes() == b"new\r\n"


def test_apply_change_search_replace_blocks_mixed_endings_raises(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"aaa\r\nbbb\nccc\r\n")

    with pytest.raises(ValueError):
        apply_change(path, search_replace_blocks=[("aaa", "xxx")])

    assert path.read_bytes() == b"aaa\r\nbbb\nccc\r\n"


def test_dispatch_task_mixed_endings_rejects_without_verify(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"aaa\r\nbbb\nccc\r\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        result = dispatch_task(path, search_replace_blocks=[("aaa", "xxx")])

    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert "Dispatch error" in result["summary"]
    assert path.read_bytes() == b"aaa\r\nbbb\nccc\r\n"
    mock_verify.assert_not_called()


def test_dispatch_task_rollback_preserves_crlf(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old line\r\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": False, "summary": "bad", "evidence": {}}
        result = dispatch_task(path, new_content="new line\n")

    assert result["passed"] is False
    assert result["rolled_back"] is True
    assert path.read_bytes() == b"old line\r\n"