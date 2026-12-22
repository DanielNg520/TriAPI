import json
import os
from pathlib import Path

from scripts import call_agy
from scripts.cost import Usage


def test_main_stores_response_and_prints_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(call_agy.llm_client, "load_rules", lambda: "RULES")
    usage = Usage("agy", "gemini-4-hydrogen-high", 100, 200, 50)
    monkeypatch.setattr(call_agy.llm_client, "execute_agy", lambda prompt, system: ("agy reply", usage))

    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("do a thing")
    monkeypatch.setattr("sys.argv", ["call_agy.py", "--prompt-file", str(prompt_file)])

    result = call_agy.main()

    captured = capsys.readouterr()
    assert result == 0
    assert "agy reply" in captured.out
    stderr_lines = captured.err.splitlines()
    response_lines = [line for line in stderr_lines if line.startswith("[response] ")]
    assert len(response_lines) == 1
    response_path_str = response_lines[0][len("[response] "):]
    response_path = Path(response_path_str)
    assert response_path.exists()
    assert response_path.parent == tmp_path / "responses"
    assert response_path.read_text() == "agy reply"

    log_lines = Path(os.environ["COST_LOG_PATH"]).read_text().splitlines()
    assert len(log_lines) == 1
    row = json.loads(log_lines[0])
    assert row["task_id"] == "prompt"
    assert row["provider"] == "agy"
    assert row["model"] == "gemini-4-hydrogen-high"
    assert row["cache_hit_tokens"] == 100
    assert row["cache_miss_tokens"] == 200
    assert row["output_tokens"] == 50
    assert row["peak"] is None
    assert row["cost_usd"] is None
    assert row["response_sha"] == response_path.stem


def test_main_uses_custom_task_id(tmp_path, monkeypatch):
    monkeypatch.setattr(call_agy.llm_client, "load_rules", lambda: "RULES")
    usage = Usage("agy", "gemini-4-hydrogen-high", None, None, None)
    monkeypatch.setattr(call_agy.llm_client, "execute_agy", lambda prompt, system: ("agy reply", usage))

    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("do a thing")
    monkeypatch.setattr(
        "sys.argv",
        ["call_agy.py", "--prompt-file", str(prompt_file), "--task-id", "custom"],
    )

    assert call_agy.main() == 0

    log_lines = Path(os.environ["COST_LOG_PATH"]).read_text().splitlines()
    assert len(log_lines) == 1
    assert json.loads(log_lines[0])["task_id"] == "custom"
