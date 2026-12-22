import hashlib
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from unittest.mock import patch

from scripts.dispatch import apply_change, dispatch_task, find_saved_original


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


def test_dispatch_task_apply_error_leaves_target_untouched(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        with patch("scripts.dispatch.apply_change") as mock_apply:
            mock_apply.side_effect = PermissionError("denied")
            result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert "Dispatch error" in result["summary"]
    assert "edit_kept" not in result
    assert path.read_bytes() == b"old\n"
    assert find_saved_original(path) is None
    mock_verify.assert_not_called()


def test_dispatch_task_apply_partial_write_rolls_back(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    def partial_write(*args, **kwargs):
        path.write_bytes(b"")
        raise OSError("disk full")

    with patch("scripts.dispatch.apply_change", side_effect=partial_write):
        result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is True
    assert path.read_bytes() == b"old\n"
    assert find_saved_original(path) is None


def test_dispatch_task_apply_partial_write_rollback_fails(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    def partial_write(*args, **kwargs):
        path.write_bytes(b"")
        raise OSError("disk full")

    with patch("scripts.dispatch.apply_change", side_effect=partial_write):
        with patch("scripts.dispatch._restore_original", side_effect=OSError("still full")):
            result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert result["edit_kept"] is True
    saved = find_saved_original(path)
    assert saved is not None
    assert saved.read_bytes() == b"old\n"
    assert str(saved) in result["summary"]


def test_dispatch_task_ledger_error_rolls_back(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task", return_value={"passed": True, "summary": "ok", "evidence": {}}):
        with patch("scripts.dispatch.record_applied", side_effect=OSError("ledger down")):
            result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is True
    assert "Ledger error" in result["summary"]
    assert path.read_bytes() == b"old\n"
    assert find_saved_original(path) is None


def test_dispatch_task_verify_failure_rollback_fails(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task", return_value={"passed": False, "summary": "bad", "evidence": {}}):
        with patch("scripts.dispatch._restore_original", side_effect=PermissionError("denied")):
            result = dispatch_task(path, new_content="new\n")

    assert result["edit_kept"] is True
    assert result["rolled_back"] is False
    assert path.read_bytes() == b"new\n"
    saved = find_saved_original(path)
    assert saved is not None
    assert saved.read_bytes() == b"old\n"


def test_dispatch_task_saved_original_unlink_fails(tmp_path, isolated_ledger):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task", return_value={"passed": True, "summary": "ok", "evidence": {}}):
        with patch("scripts.dispatch.Path.unlink", side_effect=OSError("busy")):
            result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is True
    assert "could not remove" in result["summary"]
    assert path.read_bytes() == b"new\n"
    assert isolated_ledger.exists()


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


@pytest.mark.parametrize("passed", [True, False])
def test_dispatch_task_saved_original_present_during_verify_and_removed_after(
    tmp_path, isolated_ledger, passed
):
    path = tmp_path / "[id].txt"
    path.write_bytes(b"old\r\n")
    digest = hashlib.sha256(b"old\r\n").hexdigest()[:12]
    expected_original = tmp_path / f"[id].txt.{digest}.dispatch-orig"
    seen = []

    def verify_side_effect(*args, **kwargs):
        saved = find_saved_original(path)
        seen.append((saved, saved.read_bytes()))
        return {"passed": passed, "summary": "s", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        dispatch_task(path, new_content="new\n")

    assert seen == [(expected_original, b"old\r\n")]
    assert find_saved_original(path) is None


def test_dispatch_task_mixed_line_endings_error_leaves_target_unchanged(
    tmp_path, isolated_ledger
):
    path = tmp_path / "file.txt"
    path.write_bytes(b"a\r\nb\n")

    result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert "Dispatch error" in result["summary"]
    assert path.read_bytes() == b"a\r\nb\n"
    assert find_saved_original(path) is None


def test_dispatch_task_missing_target_reports_dispatch_error(
    tmp_path, isolated_ledger
):
    path = tmp_path / "missing.txt"

    result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert "Dispatch error" in result["summary"]
    assert find_saved_original(path) is None


def test_dispatch_task_sigkill_during_verify_leaves_recoverable_original(
    tmp_path, isolated_ledger
):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\r\n")
    project_root = Path(__file__).resolve().parent.parent
    code = (
        "import os, signal\n"
        "import scripts.dispatch as d\n"
        "def _kill(*a, **k):\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "d.verify_task = _kill\n"
        f"d.dispatch_task({repr(str(path))}, new_content='new\\n')\n"
    )

    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=project_root, timeout=30
    )

    assert proc.returncode == -signal.SIGKILL
    assert path.read_bytes() == b"new\r\n"
    assert find_saved_original(path).read_bytes() == b"old\r\n"


def test_dispatch_task_editor_replaces_target_between_rollback_compare_and_write(
    tmp_path, isolated_ledger, monkeypatch
):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")
    real_open = Path.open

    def fake_open(self, mode="r", *args, **kwargs):
        handle = real_open(self, mode, *args, **kwargs)
        if self == path and mode == "r+b":
            sibling = path.with_name("file.txt.edit-tmp")
            sibling.write_bytes(b"edited\n")
            os.replace(sibling, path)
        return handle

    monkeypatch.setattr(Path, "open", fake_open)

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": False, "summary": "s", "evidence": {}}
        result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == b"edited\n"
    assert result["edit_kept"] is True
    assert result["rolled_back"] is False
    assert find_saved_original(path).read_bytes() == b"old\n"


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


@pytest.mark.parametrize("overwrite", [False, True])
def test_dispatch_task_verifier_edits_saved_original(tmp_path, overwrite):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")
    edited = b"edited\n"

    def verify_side_effect(*args, **kwargs):
        saved = find_saved_original(path)
        if overwrite:
            saved.write_bytes(b"junk")
        else:
            saved.unlink()
        path.write_bytes(edited)
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == edited
    assert result["edit_kept"] is True
    saved = find_saved_original(path)
    assert saved is not None
    assert saved.read_bytes() == b"old\n"
    assert str(saved) in result["summary"]


def test_dispatch_task_resave_fails(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")
    edited = b"edited\n"

    def verify_side_effect(*args, **kwargs):
        saved = find_saved_original(path)
        saved.unlink()
        saved.mkdir()
        path.write_bytes(edited)
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content="new\n")

    assert "could not be saved" in result["summary"]
    assert result["edit_kept"] is True
    assert path.read_bytes() == edited


def test_dispatch_task_saved_removal_fails(tmp_path, isolated_ledger, capsys):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.return_value = {"passed": False, "summary": "bad", "evidence": {}}
        with patch("scripts.dispatch.Path.unlink", side_effect=OSError("busy")):
            result = dispatch_task(path, new_content="new\n")

    assert path.read_bytes() == b"old\n"
    assert result["rolled_back"] is True
    assert "edit_kept" not in result
    saved = find_saved_original(path)
    assert saved is not None
    assert str(saved) in capsys.readouterr().err


def test_dispatch_task_verifier_restores_target_itself(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    def verify_side_effect(*args, **kwargs):
        path.write_bytes(b"old\n")
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        result = dispatch_task(path, new_content="new\n")

    assert result["rolled_back"] is True
    assert "edit_kept" not in result
    assert find_saved_original(path) is None


def test_dispatch_task_restore_original_permission_error(tmp_path):
    path = tmp_path / "file.txt"
    path.write_bytes(b"old\n")

    def verify_side_effect(*args, **kwargs):
        path.write_bytes(b"old\n")
        return {"passed": False, "summary": "bad", "evidence": {}}

    with patch("scripts.dispatch.verify_task") as mock_verify:
        mock_verify.side_effect = verify_side_effect
        with patch("scripts.dispatch._restore_original", side_effect=PermissionError("denied")):
            result = dispatch_task(path, new_content="new\n")

    assert result["rolled_back"] is True
    assert "edit_kept" not in result
    assert find_saved_original(path) is None


@pytest.mark.parametrize("content", [b"a\rb\nc\n", b"a\rb\r\nc\r\n", b"a\rc\n", b"c\n\r"])
def test_dispatch_task_lone_cr(tmp_path, content):
    path = tmp_path / "file.txt"
    path.write_bytes(content)

    with patch("scripts.dispatch.verify_task") as mock_verify:
        result = dispatch_task(path, new_content="new\n")

    assert result["passed"] is False
    assert result["rolled_back"] is False
    assert "Dispatch error" in result["summary"]
    assert path.read_bytes() == content
    assert find_saved_original(path) is None
    mock_verify.assert_not_called()