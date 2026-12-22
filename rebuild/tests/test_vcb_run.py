import unittest
from unittest.mock import MagicMock, mock_open, patch

from scripts import apply_dispatch
from scripts.dispatch import store_response
from scripts.vcb_run import build_planner_prompt, run_vcb


class BuildPlannerPromptTests(unittest.TestCase):
    def test_prompt_contains_skeleton_task_description_and_instructions(self):
        prompt = build_planner_prompt("skeleton text", "task text")

        self.assertIn("skeleton text", prompt)
        self.assertIn("task text", prompt)
        self.assertIn("INSTRUCTIONS:", prompt)
        self.assertIn("Draft correctness-focused logic", prompt)


class RunVcbTests(unittest.TestCase):
    def test_run_vcb_uses_skeleton_planner_file_and_materializer(self):
        repo_path = "repo"
        file_path = "path/to/file.py"
        target_symbol = "target_symbol"
        task_description = "task description"
        skeleton = "skeleton"
        skeleton_draft = "skeleton draft"
        file_content = "file content"
        materialize_return = ("draft", "metadata")

        planner_call_fn = MagicMock(return_value=skeleton_draft)
        materializer_call_fn = MagicMock()
        build_skeleton_mock = MagicMock(return_value=skeleton)
        materialize_mock = MagicMock(return_value=materialize_return)

        with patch("builtins.open", mock_open(read_data=file_content)):
            with patch("scripts.vcb_run.build_skeleton", build_skeleton_mock):
                with patch("scripts.vcb_run.materialize", materialize_mock):
                    result = run_vcb(
                        repo_path,
                        file_path,
                        target_symbol,
                        task_description,
                        planner_call_fn,
                        materializer_call_fn,
                    )

        build_skeleton_mock.assert_called_once_with(repo_path, file_path, target_symbol)
        planner_call_fn.assert_called_once_with(
            build_planner_prompt(skeleton, task_description)
        )
        materialize_mock.assert_called_once_with(
            file_path,
            file_content,
            skeleton_draft,
            task_description,
            materializer_call_fn,
        )
        self.assertEqual(result, materialize_return)


def test_fingerprint_accepted_and_enforced_by_apply_dispatch(tmp_path, capsys, monkeypatch):
    repo = tmp_path / "repo"
    target = repo / "target.py"
    target.parent.mkdir()
    original = "café = 1\nvalue = 2\n"
    target.write_text(original, encoding="utf-8")

    def planner(prompt):
        return "draft"

    def materializer(prompt):
        return "<<<<<<< SEARCH\ncafé = 1\n=======\ncafé = 2\n>>>>>>> REPLACE"

    with patch("scripts.vcb_run.build_skeleton", MagicMock(return_value="skeleton")):
        result = run_vcb(
            str(repo),
            "target.py",
            "value",
            "task",
            planner,
            materializer,
        )

    captured = capsys.readouterr()
    assert captured.out == ""
    sha_lines = [line for line in captured.err.splitlines() if line.startswith("[target-sha256] ")]
    assert len(sha_lines) == 1
    sha = sha_lines[0].split(" ", 1)[1].strip()

    new_content, error = result
    assert error == ""
    response_path = store_response(f"<<<<<<< SEARCH\ncafé = 1\n=======\ncafé = 2\n>>>>>>> REPLACE")

    edited = "café = 1\nvalue = 2\n# unrelated edit\n"
    target.write_text(edited, encoding="utf-8")
    monkeypatch.setattr("sys.argv", [
        "apply_dispatch",
        "--target", str(target),
        "--response", str(response_path),
        "--expect-sha256", sha,
    ])
    assert apply_dispatch.main() == 1
    assert "target changed" in capsys.readouterr().err
    assert target.read_text(encoding="utf-8") == edited

    target.write_text(original, encoding="utf-8")
    assert apply_dispatch.main() == 0
    assert target.read_text(encoding="utf-8") == new_content
