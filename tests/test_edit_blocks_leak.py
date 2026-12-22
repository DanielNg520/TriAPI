"""
Regression tests for leaked edit-block markers.

Incident 2026-10-08: a model reply whose final block nested a second
``<<<<<<< SEARCH`` inside its REPLACE section was applied by
``apply_edit_blocks``, writing the marker line into a repository file.
"""

import unittest

from scripts.edit_blocks import apply_edit_blocks


class TestEditBlocksLeak(unittest.TestCase):
    def test_single_well_formed_block_applies(self) -> None:
        original = "def helper(x):\n    return x\n"
        response = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "def helper(x):\n"
            "    return x * 2\n"
            ">>>>>>> REPLACE\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(new_content, "def helper(x):\n    return x * 2\n")

    def test_leaked_search_marker_in_replace_section_rejected(self) -> None:
        original = "def helper(x):\n    return x\n"
        response = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "<<<<<<< SEARCH\n"
            "def other(page) -> None:\n"
            "    pass\n"
            "\n"
            "def helper(x):\n"
            "    return x\n"
            ">>>>>>> REPLACE\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertIsNone(new_content)
        self.assertIn("leaked", error.lower())

    def test_leaked_lowercase_search_marker_rejected(self) -> None:
        original = "def helper(x):\n    return x\n"
        response = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "<<<<<<< search\n"
            "def other(page) -> None:\n"
            "    pass\n"
            "\n"
            "def helper(x):\n"
            "    return x\n"
            ">>>>>>> REPLACE\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertIsNone(new_content)
        self.assertIn("leaked", error.lower())

    def test_comment_quoting_markers_mid_line_is_preserved(self) -> None:
        original = "def helper(x):\n    return x\n"
        response = "\n".join([
            "<<<<<<< SEARCH",
            "def helper(x):",
            "    return x",
            "=======",
            "    # lines like `<<<<<<< SEARCH` and `>>>>>>> REPLACE` leaked",
            "def helper(x):",
            "    return x",
            ">>>>>>> REPLACE",
        ])
        new_content, error = apply_edit_blocks(original, response)
        self.assertIsNotNone(new_content)
        self.assertEqual(error, "")
        expect = "\n".join([
            "    # lines like `<<<<<<< SEARCH` and `>>>>>>> REPLACE` leaked",
            "def helper(x):",
            "    return x",
        ])
        self.assertIn(expect, new_content)

    def test_marker_as_prose_mid_line_not_rejected(self) -> None:
        original = "def helper(x):\n    return x\n"
        response = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "Note: >>>>>>> REPLACE is the closing marker.\n"
            "def helper(x):\n"
            "    return x * 2\n"
            ">>>>>>> REPLACE\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(
            new_content,
            "Note: >>>>>>> REPLACE is the closing marker.\n"
            "def helper(x):\n"
            "    return x * 2\n",
        )

    def test_original_containing_search_marker_can_be_edited(self) -> None:
        original = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "def helper(x):\n"
            "    return x * 2\n"
            ">>>>>>> REPLACE\n"
        )
        response = (
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x * 2\n"
            "=======\n"
            "def helper(x):\n"
            "    return x * 3\n"
            ">>>>>>> REPLACE\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(
            new_content,
            "<<<<<<< SEARCH\n"
            "def helper(x):\n"
            "    return x\n"
            "=======\n"
            "def helper(x):\n"
            "    return x * 3\n"
            ">>>>>>> REPLACE\n",
        )


def _edit_block(search: str, replace: str) -> str:
    return f"<<<<<<< SEARCH\n{search}=======\n{replace}>>>>>>> REPLACE\n"


class TestEditBlocksContract(unittest.TestCase):
    def test_partial_line_match_refused(self) -> None:
        response = _edit_block("x = 1\n", "x = 2\n")
        for variant, original in (
            ("suffix", "max_x = 1\n"),
            ("prefix", "x = 10\n"),
            ("dropped_indentation", "    x = 1\n"),
        ):
            with self.subTest(variant=variant):
                new_content, error = apply_edit_blocks(original, response)
                self.assertIsNone(new_content)
                self.assertIn("not found", error.lower())

    def test_whole_line_match_succeeds_with_partial_matches_present(self) -> None:
        original = "max_x = 1\nx = 1\n    x = 1\n"
        response = _edit_block("x = 1\n", "x = 2\n")
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(new_content, "max_x = 1\nx = 2\n    x = 1\n")

    def test_adjacent_duplicate_lines_refused_as_ambiguous(self) -> None:
        original = "a\nb\nb\n"
        response = _edit_block("b\n", "c\n")
        new_content, error = apply_edit_blocks(original, response)
        self.assertIsNone(new_content)
        self.assertIn("ambiguous", error.lower())

    def test_empty_replace_mid_file_and_at_eof(self) -> None:
        original = "a\nb\nc\n"
        for position, search, expected in (
            ("mid_file", "b\n", "a\nc\n"),
            ("eof", "c\n", "a\nb\n"),
        ):
            with self.subTest(position=position):
                new_content, error = apply_edit_blocks(original, _edit_block(search, ""))
                self.assertEqual(error, "")
                self.assertEqual(new_content, expected)

    def test_one_blank_line_replace_mid_file(self) -> None:
        original = "a\nb\nc\n"
        new_content, error = apply_edit_blocks(original, _edit_block("b\n", "\n"))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "a\n\nc\n")

    def test_blank_search_refused(self) -> None:
        original = "a\nb\n"
        for blank in ("", "\n", "   \n"):
            with self.subTest(blank=repr(blank)):
                new_content, error = apply_edit_blocks(original, _edit_block(blank, "c\n"))
                self.assertIsNone(new_content)
                self.assertIn("blank", error.lower())
                self.assertIn("1", error)

    def test_search_with_extra_trailing_blank_at_eof(self) -> None:
        original = "a\nb\n"
        new_content, error = apply_edit_blocks(original, _edit_block("b\n\n", "c\n"))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "a\nc\n")

    def test_replace_with_extra_trailing_blank_at_eof(self) -> None:
        original = "a\nb\n"
        new_content, error = apply_edit_blocks(original, _edit_block("b\n", "c\n\n"))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "a\nc\n")

    def test_search_and_replace_with_extra_trailing_blanks_at_eof(self) -> None:
        original = "a\nb\n"
        new_content, error = apply_edit_blocks(original, _edit_block("b\n\n", "c\n\n"))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "a\nc\n")

    def test_original_without_final_newline(self) -> None:
        original = "a\nb"
        new_content, error = apply_edit_blocks(original, _edit_block("b\n", "c\n"))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "a\nc")

    def test_deleting_every_line_returns_empty_string(self) -> None:
        original = "a\nb\n"
        new_content, error = apply_edit_blocks(original, _edit_block("a\nb\n", ""))
        self.assertEqual(error, "")
        self.assertEqual(new_content, "")

    def test_two_sequential_blocks_in_one_response(self) -> None:
        original = "a\nb\nc\n"
        response = _edit_block("a\nb\n", "x\ny\n") + _edit_block("y\nc\n", "y\nz\n")
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(new_content, "x\ny\nz\n")

    def test_incomplete_trailing_block_refused(self) -> None:
        original = "a\nb\nc\nd\n"
        complete = _edit_block("a\n", "x\n")
        cut_points = [
            ("opening marker", "<<<<<<< SEA"),
            ("search text", "<<<<<<< SEARCH\nc\n"),
            ("after divider", "<<<<<<< SEARCH\nc\nd\n=======\n"),
            ("replace text", "<<<<<<< SEARCH\nc\nd\n=======\ny\n"),
            ("closing marker", "<<<<<<< SEARCH\nc\nd\n=======\ny\nz\n>>>>>>> REPL"),
        ]
        for name, tail in cut_points:
            with self.subTest(cut=name):
                new_content, error = apply_edit_blocks(original, complete + tail)
                self.assertIsNone(new_content)
                self.assertIn("incomplete", error.lower())

    def test_block_with_prose_and_blank_lines_applies(self) -> None:
        original = "a\nb\n"
        response = (
            "Here is the change.\n"
            "\n"
            + _edit_block("a\n", "x\n")
            + "\nThat is all.\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(new_content, "x\nb\n")

    def test_marker_inside_prose_still_applies(self) -> None:
        original = "a\nb\n"
        response = (
            "Note: the marker <<<<<<< SEARCH appears mid-line here.\n"
            + _edit_block("a\n", "x\n")
            + "Done.\n"
        )
        new_content, error = apply_edit_blocks(original, response)
        self.assertEqual(error, "")
        self.assertEqual(new_content, "x\nb\n")


if __name__ == "__main__":
    unittest.main()
