# rebuild/ — DeepSeek/agy call scaffold

Task queue and LLM call scaffold with manual audit step before applying.

## Files

- `config/model_config.yaml` — endpoint/model/effort/timeouts, spend limit, and the DeepSeek peak fallback (`deepseek.peak_fallback`). Edit here, not in code.
- `queue.sqlite3` — SQLite backing database for task queue.
- `scripts/secrets_loader.py` — reads `../config/secrets.enc.yaml`. Requires only `deepseek_api_key`; `open_router_api_key` is read for the planner only. The old root pipeline's keys (`ollama_host`, `google_ai_studio_api_key`, `groq_api_key`) are legacy and device-specific: kept on Fedora for possible future use, omitted on Xubuntu; `rebuild/` never reads them.
- `scripts/llm_client.py` — `execute_deepseek()`, `execute_planner()`, `execute_agy()` (optional per-call `model`, `effort`).
- `scripts/openrouter_sanitizer.py` — sanitizes Planner (OpenRouter) text (content filter blocks email/phone/IP-shaped tokens).
- `scripts/cost.py` — `Usage` record, per-model pricing, and the DeepSeek/agy call log `logs/cost_log.jsonl` (override: `COST_LOG_PATH`).
- `scripts/report.py` — spend by day, model and task, accept rate, retries. See AGENTS.md, Meter.
- `scripts/call_deepseek.py`, `scripts/call_agy.py`: CLI wrappers, print response to stdout. `call_deepseek.py` blocks only if cumulative spend exceeds `deepseek.spend_limit_usd` (`.inf`, lifted by default) and runs the task through agy with `deepseek.peak_fallback` during peak hours.
- `scripts/call_planner.py` — CLI interface for invoking the Planner role, structured identically to `call_deepseek.py`/`call_agy.py` with `--prompt-file` and `--system-file` options, outputting generated text to stdout. Backed by `execute_planner()` in `scripts/llm_client.py`, which dispatches requests to OpenRouter according to the configuration defined in `config/model_config.yaml`'s `planner:` section.
- `scripts/task_queue.py` — task queue CLI (`add`, `list`, `approve`, `claim`, `complete`, `tui`).
- `scripts/tui.py` — interactive Textual terminal driver (`App` class + `main()`).
- `scripts/tui_session_log.py` — `new_session_log_path`, `format_log_entry`, `append_session_log` (session logs under `tasks/tui_sessions/`).
- `scripts/tui_framing.py` — `build_framed_prompt` (prefixes prompts with supervisor-role reminder).
- `scripts/tui_dispatch_status.py` — `is_dispatch_running` (warns if a queue task is `in_progress`).
- `scripts/tui_stream.py` — `stream_claude_output` (streams `claude -p` subprocess output line by line).
- `scripts/vcb_slicer.py`, `scripts/vcb_patcher.py`, `scripts/vcb_materializer.py`, `scripts/vcb_deepseek_call.py`, `scripts/vcb_planner_call.py`, `scripts/vcb_run.py` — Virtual Codebase Plan (VCB): the Planner drafts an edit over a CodeGraph-built skeleton of an oversized file, DeepSeek materializes it into a real SEARCH/REPLACE patch. `vcb_run.py`'s `run_vcb(...)` is the entrypoint (also runnable as `python3 -m scripts.vcb_run --repo-path ... --file-path ... --target-symbol ... --task-description ... --planner-system-file ...`); it never writes to disk, only returns `(new_content, error)` for human review/apply. To apply: after exit 0, pass the last `[response] <path>` and the `[target-sha256] <hash>` printed on stderr to `scripts/apply_dispatch.py --response <path> --expect-sha256 <hash> --target <repo-path>/<file-path> --test "<repo test command>" --cwd <repo-path>`; without `--test` or `--check` no tests run. See AGENTS.md's Virtual Codebase Plan section for design detail.

## Roles

- **DeepSeek**: writes code. One function/task per call, strict prompt, exact scope.
- **DeepSeek peak fallback**: during peak (01:00-04:00 and 06:00-10:00 UTC, Mon-Fri, Chinese public holidays off-peak) `call_deepseek.py` uses agy `gemini-4-hydrogen-high`, effort high (owner, 2026-11-12).
- **agy**: docs + trivial tasks. Prompt must end "reply with complete file content only, no other text" (required for `--mode plan` to not write directly).
- **Claude**: writes every prompt, audits every response before applying. Prompts give signature/skeleton/requirements only — never a finished implementation to paste in, even under time pressure or on a precision-sensitive task (that instinct is itself the failure mode: not trusting the worker is a reason to write a tighter spec, not to write the code yourself). This includes prose: dictating exact variable names, exact control flow ("if X is None, do A and return, else flip Y, persist, call Z with these params"), exact strings/regexes step by step is the same violation as pasting a code block — a test for whether a prompt is actually a spec: could two different competent implementations satisfy it, or does it only admit the one you already wrote? A behavioral requirement ("look up the draft; if missing, tell the user it expired and stop") is fine — a call-by-call transcription is not.
- **Planner**: breaks down bug reports and feature requests into an ordered sequence of concise, dispatchable tasks. Promoted from an initial experiment into a permanent standing role, operational at all times rather than being restricted to DeepSeek's peak-hours schedule. Planner output never routes directly to worker models like DeepSeek or agy; adhering to the hub-and-spoke workflow, Claude must first evaluate and amend every draft (preventing issues from Planner hallucinating nonexistent file paths or function identifiers due to lack of codebase access) before creating actual task queue entries. Connects through the shared OpenRouter free tier (20 RPM / 1000 RPD per account).

## Usage

### Task Queue

```
python3 scripts/task_queue.py add --description "..." [--worker deepseek|agy] [--depends-on ID]
python3 scripts/task_queue.py list [--status STATUS]
python3 scripts/task_queue.py approve <id>
python3 scripts/task_queue.py claim [id]
python3 scripts/task_queue.py complete --id ID --result RESULT --status done|blocked
python3 -m scripts.task_queue tui  # tui needs the -m form; `python3 scripts/task_queue.py tui` fails (ModuleNotFoundError: scripts)
```

`--depends-on` takes exactly one existing task id; anything else is rejected.

### Direct LLM Calls

```
python3 scripts/call_deepseek.py --prompt-file task.md --system-file system.md > out.txt
python3 scripts/call_agy.py --prompt-file task.md --system-file system.md > out.txt
```

Review `out.txt` before applying anything.

## Tests

`requirements.txt` covers the app only — install `../requirements-dev.txt` first
(`uv pip install --python ../.venv/bin/python -r ../requirements-dev.txt`, or plain
`pip install -r ../requirements-dev.txt` inside an activated venv) to get `pytest`.

Run `python3 -m pytest -v tests/` from the `rebuild/` directory,
with the venv active on `PATH`. Use the `-m` form, not a bare `pytest`/`uv run pytest` —
`-m pytest` prepends cwd to `sys.path` so `tests/` can import the local `scripts` package;
the bare console script doesn't, and fails every test with `ModuleNotFoundError: No module
named 'scripts'`. `uv run` also won't use `.venv`'s site-packages unless a `pyproject.toml`
ties it to that env — it silently spins up its own ephemeral one otherwise.

