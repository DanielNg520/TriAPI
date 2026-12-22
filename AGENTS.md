# AGENTS.md

TriAPI: LLM dispatch pipeline (DeepSeek + agy workers, Claude supervision). Read this file first, it is the only doc kept live.
Everything else, including `docs/artifact/`, is frozen history, not maintained.

## Current architecture

Old dispatcher (root `scripts/` tier1-5 escalation, `config/tiers.yaml`, root tests) deleted (owner, 2026-10-13); recover via `git show 1a6cd5e:<path>`. Old root `logs/` files stay on disk, untracked (`/logs/` ignored).
Only survivor: root `scripts/edit_blocks.py` (apply_dispatch's SEARCH/REPLACE engine via `_root_edit_blocks.py`) and its test `tests/test_edit_blocks_leak.py`.
Root cause: its own verification never verified real state.
Keep/rewrite/drop decision (executed, see Archive) was in `SALVAGE_PLAN.md`.

Active work lives in `rebuild/`: DeepSeek writes code, agy writes docs, Claude plans+audits every response.
Nothing auto-applied. See `rebuild/README.md`, `rebuild/PHASES.md`, `rebuild/RULES.md` (hard rules shared by every call).

Design principle: hub-and-spoke, not waterfall. Every worker result routes through Claude before the next step.
No worker-to-worker handoff, ever — that chain shape is what let bugs propagate silently in the old pipeline.

Test command: `uv pip install -r requirements-dev.txt` once, then `cd rebuild && ../.venv/bin/python3 -m pytest -v tests/` (266 pass; system python3 lacks pytest).
Root `python3 -m pytest tests/` covers `edit_blocks.py` only

### Constructor/builder worker split — optional, judgment call (added 2026-09-06)

Not a universal default — one trial (`task_queue.py`, 5/5 clean, one spec-gap follow-up)
isn't enough to say it beats plain one-function dispatch generally, only that it removes
the "builder infers structure from a fragment" failure mode. Use it when:
- A new file has 3+ functions sharing infra (schema, connection, argparse) where a wrong
  early signature would force rework in every later call.
- Interface precision matters (exact return codes, error text, status transitions).

Skip it (plain one-function-per-call dispatch on the live file) for single-function tasks,
small edits to an existing file, or anything where writing a skeleton first is pure overhead.
Either way: write tests from the function's *intent*, not just its docstring — that's what
caught the one real gap (`cmd_claim`'s depends_on check), not the diff review.

### Hub-loop supervisor (queue-driven, doc only — loop not yet turned on)

- Task store: `rebuild/scripts/task_queue.py` (SQLite+WAL, `rebuild/queue.sqlite3`, gitignored).
- Global command: `triapi` (thin `~/.local/bin/triapi` wrapper, any cwd) — `add`, `list`,
  `approve`, `claim`, `complete`. See the file's own docstrings for each subcommand's contract.
- Intended loop, not yet started: a persistent `ScheduleWakeup`/`/loop` dynamic-mode session
  (not a fresh `claude -p` per cycle) calls `triapi claim` → dispatches to DeepSeek/agy per
  `rebuild/RULES.md` → Claude audits the result → `triapi complete`, rescheduling around
  `llm_client.is_deepseek_peak_hours()`.
- Context hygiene for that loop: `/compact` once each cycle's result is durably in the
  store; `/clear` before a long scheduled gap (prompt-cache TTL ~1hr won't survive a
  multi-hour peak-hour wait anyway); push any individually heavy dispatch into a fork
  rather than absorbing its transcript into the hub session directly.
- `triapi tui` (Textual UI over the queue) is implemented and wired (`rebuild/scripts/tui.py` + 4 `tui_*.py` helper modules, `cmd_tui` subcommand in `task_queue.py`), end-to-end verified.
- Native-app launchers, 2026-09-16: `packaging/linux/` (`triapi.desktop` + `install.sh`, copies to `~/.local/share/applications/`) and `packaging/macos/` (`TriAPI.command` + `install.sh`, copies to `~/Applications/`).
  - Original agy-dispatched version assumed a `triapi` command on PATH (no console-script entry point exists) — both launchers failed.
  - Fixed on macOS (hand fix, user-approved): resolve the repo path at install time via `sed`, invoke `-m scripts.task_queue tui` from `rebuild/`.
    Required by a real `cmd_tui` bug: `from scripts import tui` (`task_queue.py:282`) only resolves under `-m`. `rebuild/README.md` corrected to match.
  - Fedora Fix 1: `.desktop` hardcoded `x-terminal-emulator` (Debian/Ubuntu-only) — switched to `Terminal=true`, uses the DE's own default terminal.
  - Fedora Fix 2: Mac's version hardcoded `.venv/bin/python`, but Fedora has no `.venv`. Dispatched (3 agy tasks).
    All three launcher files now prefer `.venv/bin/python` if present, else fall back to `python3` on PATH, erroring only if neither exists.
  - Verified end-to-end: Fedora (`python3` fallback, TUI rendered live, no errors).
    macOS (`.venv` path, no regression vs `a8feb33`). Xubuntu (`.venv` at repo root, `.desktop` + direct `-m` both rendered live, no errors).

### DeepSeek peak schedule (verified 2026-09-29)

Source: api-docs.deepseek.com/quick_start/pricing. Peak is 01:00-04:00 and 06:00-10:00 UTC, Mon-Fri, excluding Chinese public holidays.
Live gate: `rebuild/scripts/llm_client.py` `is_deepseek_peak_hours`, config `deepseek.peak_hours_utc` (list of `[start, end)` pairs) and `china_holiday_dates`.
DeepSeek publishes no holiday list; dates come from the State Council notice, mirrored by NateScarlet/holiday-cn (2026 verified identical, 33 rest days).
Auto-refresh: `scripts/call_deepseek.py` `main()` calls `holiday_calendar.refresh_if_stale` before the peak check; lazy, no timer, never raises.
Stale means no known date for this year, or, from November, none for next year. One attempt per day (`logs/holiday_refresh_attempt.txt`).
Valid year file needs non-empty `papers` and 20+ in-year rest days; an unpublished placeholder (`days: []`) is rejected and retried tomorrow.
Result merges into untracked `config/china_holidays.json`; `known_holiday_dates` unions it with the YAML list. Source URL: `holiday_source_url_template`.
A failed fetch logs one warning with traceback (stderr); dispatch continues, a stale list fails safe to the free fallback.
Make-up workdays fall on weekends, so they are already off-peak.

### Ad hoc direct dispatch via temp task file (added 2026-09-27)

When Claude's own usage cap blocks the queue-driven loop, work can bypass
`task_queue.py` and go straight to agy inside the target repo instead.
Claude writes `AGY_TASKS.md` at that repo's root: ground rules (isolated
branch, smallest diff, no blind addition, never invent APIs, run that repo's
real test command, stop-and-report instead of guessing), then an ordered
list of low-risk tasks (investigation-only first, then mechanical fixes),
then a required `AGY_REPORT.md` format (status, diff, test output, blockers).
User relays a short fixed prompt to agy telling it to read that file, follow
it exactly, and write the report; Claude later reads the report, verifies
each claim against the real diff/tests/logs (an agy report has been wrong
before — see below), commits, merges to the target repo's main, folds
findings into its own AGENTS.md, then deletes both temp files.
Only trivial, fully-specified tasks: report-only investigations or fixes
that reuse an existing primitive. Never architecture-affecting work.
One agy report was wrong, not malicious: it ran `journalctl --user` on a
system-level unit and reported "log empty" as a clean result; the unit was
never queried. Always re-run report-only findings yourself before trusting
them, especially anything that shells out to check external state.

### Provenance and apply (added 2026-10-01)
Worker output reaches repos only through `rebuild/scripts/apply_dispatch.py`; never retype a response with Edit/Write.
`call_deepseek.py` and `call_agy.py` store every response at `rebuild/logs/responses/<sha256>.txt` (`dispatch.store_response`) and print `[response] <path>` to stderr.
`python3 scripts/apply_dispatch.py --target F --response <stored path> [--new | --expect-sha256 H] [--language L] [--test CMD | --check CMD] [--cwd D]`; exit 0 applied, 1 failed, 2 response not stored.
`--test` needs parsed pytest/unittest counts (zero executed fails); `--check` passes on exit 0 alone, for plain-assert suites (2026-10-09).
Edit mode takes SEARCH/REPLACE blocks, matched on `\n`-normalized text; apply and rollback keep the target's CRLF/LF style.
SEARCH matches whole lines only, indentation included; empty REPLACE deletes the lines; edits never add trailing newlines at end of file.
A marker line outside a complete block refuses the whole response, as does a DeepSeek `finish_reason` other than `stop` (raises; that call's tokens stay unmetered).
Seam: an agy reply cut exactly between two blocks is undetectable; check every requested edit is present.
A target mixing CRLF and bare LF is refused (ValueError, bytes untouched), never normalized (2026-10-09).
`--new` takes the first fenced block for a file that must not exist. Verification failure rolls back and removes a new file, unless edited meanwhile.
A verifier that raises or a failed ledger write rolls back the same way (e.g. `--check "VAR=x cmd"`; write `env VAR=x cmd`).
The original is saved beside the target as `<name>.<sha12>.dispatch-orig` before applying, and removed after a clean apply or rollback.
A leftover one means a hard kill, a kept edit, or a failed rollback or cleanup; the next run refuses. Reconcile, delete it, rerun.
Seam: an unwritable outcome log only warns on stderr; exit code stands, that run has no outcome row.
If the target changed during verification, the run fails but the file is kept, failed patch included; reconcile it by hand.
Rollback never overwrites an editor's save-by-replace; no file locking (owner, 2026-12-22).
Seam: an in-place write landing within rollback's own read-then-write can still be lost.
Seam: a hard kill between creating an empty `--new` target and saving its marker gives "target already exists"; delete the empty file.
Trap: a `--check` that rewrites the target (e.g. a formatter) counts as such an edit; use check-only modes.
A `--new` file starting with `#!` gets execute permission before verification (owner, 2026-11-13).
`dispatch_task` appends the final file sha256 to the ledger (`DISPATCH_LEDGER_PATH`, default `~/.local/state/dispatch-ledger/applied.sha256`) only after verification passes.
Enforcement is a git pre-commit hook (`~/.claude/hooks/dispatch-ledger-check.sh`, source in Hivemind `claude/dispatch-gate/`): staged `.py .js .css .html` under gated dirs must have a ledger hash.
Installed in TriAPI (`.git/hooks/pre-commit` runs the check; Fedora clone, owner 2026-10-09; other clones need the same two-line hook). Hand fixes: the user runs `dispatch-ledger-hand.sh <file>`.
`git commit --no-verify` and `git -c core.hooksPath` are denied in `~/.claude/settings.json`. `tests/conftest.py` redirects the ledger, responses dir, cost log and outcome log.
Not done by design: response signing or a separate-user daemon; forging a stored response by hand remains possible but deliberate.

### Meter

Report: `cd rebuild && ../.venv/bin/python3 scripts/report.py [--since YYYY-MM-DD] [--top N]`; read-only, days are UTC.
Prices live in `model_config.yaml` `model_pricing`; each `logs/cost_log.jsonl` row keeps its cost at call time, so a price edit never changes history.
Trap: a model without a price logs cost null and never counts toward the spend cap; `test_cost.py` pins the configured DeepSeek model to an entry.
Legacy rows (no `v` key) are priced as flash, all input as cache miss; past v4-pro calls really cost more (owner, 2026-10-13).
`apply_dispatch.py` appends each result to `logs/outcomes.jsonl`, joined to cost rows by response sha.
Seam: replies never sent to `apply_dispatch.py` count as "no outcome", not rejected.
Seam: agy calls have no price, so cost per applied change covers DeepSeek spend only.
Seam: the spend cap sums all time; choose a period before setting a number.

## Doc policy

One file only: this one. Carryover is the section below, not a separate file.
Hard cap: 1000 lines, 30 words per line. Precise, worth-noting entries only, no narrative.
Once work is done, delete its line entirely — don't move it to an archive file. Git history has it.
A removed/retired feature gets zero doc trace: no "X removed" line, no rationale footnote, nothing.
A pending removal task states the action only ("delete file X"), never the reasoning for removing it.
This repo's docs never reference or absorb another repo's content — relocate that repo's own docs there instead, never delete it.
This policy applies to every repo TriAPI supervises, not just this one — check each target repo's own AGENTS.md follows it too.
Hard rule: wrap-up always ends with `git push` right after committing, not just a local commit.
This repo runs on multiple machines — git is the only sync path in use.
A commit that stays local caused two copies to diverge before (2026-09-12 reconciliation in git log).

## Carryover

Last audit: 2026-12-22 wrap-up (audited through `e17497f`; 2 new findings)

- Owner (2026-10-13): wrap-up stays with Claude ($2/month accepted); DeepSeek thinking off (cost); per-dispatch audit offload not built.
- Math 2026-10-13: per-dispatch audit at ~2000 calls/month about $66-130; session-end-only about $3; both lose to $2 of Claude wrap-up.
- Calibration 2026-10-13: V4 Pro thinking audit on a past project (`693ea74`) caught the anchor bug, missed F35; in 10.9k, out 29.6k, real $0.066, 4 min.
- 2026-10-09: a test-task excerpt must include the class fixture/setup it uses, or DeepSeek invents APIs (Archiver t13 rejected).
- 2026-10-09: interdependent edits to one file: check each with a single-test command, full suite only on the last (else each rolls back).
- 2026-10-09: build prompt excerpts from symbol or `grep -n` anchors (or `vcb_slicer`), never typed line ranges; three prompt errors that day.
- 2026-10-09: DeepSeek repeatedly emits non-unique SEARCH blocks on large files; `apply_dispatch` refuses them safely. Prefer tiny excerpts around a unique line.
- Two `test_verify.py` tests spawn bare `python3 -m pytest`: put the venv first on PATH, or install system pytest.
- Trap: agy can edit target files on disk even when told to reply with text only. Diff the target repo's working tree after every agy call.
- Creative writing is not dispatched here; it lives in the separate `~/Documents/Coding/Ghostwriter` repo.
- `packaging/ensure_venv.sh` builds `.venv` via `uv` and `requirements.txt`.
- `ensure_codegraph.py` installs codegraph via npm if missing and runs `codegraph init` if `.codegraph/codegraph.db` is absent.
  Test for the db file, not the directory: `.codegraph/.gitignore` is tracked, so the directory always exists.
  Wired into `packaging/triapi-wrapper/install.sh`. Hard rule: run it first on any repo before dispatch work starts.
- Secrets: `.sops.yaml` lists three age recipients, one distinct key per machine (Mac, Fedora, Xubuntu).
  `config/secrets.enc.yaml` is gitignored, synced as ciphertext only, never plaintext.
- Hard rule (2026-09-17): commits touching secrets or access control need the user's explicit confirmation before committing, pushing or installing.
  Covers `.sops.yaml`, `config/secrets*`, auth config and `~/.claude/` permission-enforcement files.
- Gap: `agy` (Google's Antigravity CLI) still has no install doc here — OAuth-only, no known download URL found on any machine checked.
- Manual test-task cleanup: deleting a `tasks` row alone leaves an orphaned `events` row (no FK cascade) — delete from both tables.
- Python version floor: 3.10 (PEP 604 `X | None`).
- `rebuild/tasks/*.md` are per-run dispatch task descriptions, not pipeline code — gitignored, ephemeral.
  Often reference a target repo's absolute path from whichever machine dispatched them.
- `rebuild/scripts/llm_client.py` calls no local model — cloud only (DeepSeek, Planner/Nemotron on OpenRouter, plus local `agy` which is not Ollama).
- Spend cap: `cost.check_budget` reports only (`.inf`, lifted); a number in `deepseek.spend_limit_usd` re-arms the `call_deepseek.py` block (the only call site).
- Owner (2026-12-22): DeepSeek peak-hours fallback is agy `gemini-4-neon-high`, effort high (`deepseek.peak_fallback`); deliberate opt-in step up, not an automatic escalation.
  Trap: agy `--mode plan` can answer with a plan and asks for approval; end every prompt with "plan approved, reply with ... only, no other text".
  Always diff the full response, not just the requested function.
- Owner (2026-12-22): `agy.model` is `gemini-helium-high` (effort high), the default writer.
- Owner (2026-12-22): every DeepSeek call uses `deepseek-flash`, councils included (thinking disabled, 2026-11-28); `deepseek.spend_limit_usd` is `.inf` (cap lifted, prepaid balance caps spend at source).
- Fact (2026-12-22): Fedora `agy models` lists Gemini Neon, Carbon, Helium and Hydrogen; Helium IDs have no `4` (`gemini-helium-*`).
- Owner (2026-12-22): the escalation rung is `gemini-4-carbon-high`; a manual choice, not in config.
- agy occasionally wraps a plain-file reply in a stray triple-backtick fence despite "file content only" instructions — strip before applying.
- `~/.claude/hooks/dispatch-gate.sh` (global PreToolUse hook on Edit|Write|NotebookEdit): hard `deny` on any path in `~/.claude/dispatch-gate-paths.txt`.
  Hooks are symlinks into Hivemind `claude/dispatch-gate/`; the paths file is local per machine.
  Escape hatch: `~/.claude/hooks/dispatch-gate-arm.sh <ttl_seconds> <file>...` writes a single-use, short-TTL marker consumed by the next matching Edit/Write.
  Run it immediately before applying an already-reviewed DeepSeek/agy response, or before a hand fix the user explicitly approves in the moment.
- Nemotron is a standing Planner role: `rebuild/scripts/call_planner.py` + `llm_client.execute_planner()` + `model_config.yaml`'s `planner:` section (documented in `rebuild/README.md`).
  Not gated by DeepSeek peak-hours; OpenRouter free-tier pool. Planner drafts still route through Claude before becoming queue tasks, never straight to DeepSeek/agy.
- Per-concern module split: `tui.py`'s helpers live in 4 `tui_*.py` modules; `llm_client.py`'s sanitizer lives in `openrouter_sanitizer.py`.
  Split by concern while a file's still small, don't wait for a size ceiling.
- When dispatching against any target repo, run its tests via the command its own AGENTS.md documents — don't assume system python.
  A repo's real test command (venv, wrapper script, etc.) is that repo's own convention, recorded there, not here.

## Findings
F9 [medium · 1 · 2026-12-22→2026-12-22] rebuild/scripts/dispatch.py `_restore_original`/`_roll_back`: rollback report assumes file state instead of checking it (verified).
- Verifier deletes the saved original and edits the target: message still names that file; the only original is lost on exit.
- Saved-file unlink fails after a good restore: reported "edit kept", outcome `refused`, though the target holds the original.
- Verifier restores the original itself: also "edit kept", and the leftover blocks the next run.
- Fix: decide by target bytes (original means restored); rewrite a missing saved copy before naming it; cleanup failure only warns.

F10 [medium · 1 · 2026-12-22→2026-12-22] rebuild/scripts/dispatch.py `apply_change`: lone CR bytes silently become LF (CRLF in CRLF files), untouched lines included (verified).
- Run reports `applied` and deletes the saved original.
- Fix: refuse a bare CR beside the mixed-endings check, leaving bytes untouched.

Legacy keys `ollama_host`, `google_ai_studio_api_key`, `groq_api_key` are device-specific: kept on Fedora, omitted on Xubuntu (user, 2026-09-30).

## Virtual Codebase Plan (VCB, large-file edits)

File map and entrypoint: `rebuild/README.md`. Python targets only (`ast.parse` check).

- Slicer skeleton: imports, other symbols' signatures, target symbol in full; built from `codegraph node`, so the target repo needs a CodeGraph index.
- Planner (`call_planner.py`) drafts logic on the skeleton; DeepSeek gets the full file plus draft and returns SEARCH/REPLACE blocks.
- Patches use SEARCH/REPLACE, not unified diffs, through root `scripts/edit_blocks.py`; reuse it, never add a second patch engine.
- One retry on an apply or syntax failure, then `run_vcb` returns an error.
- The DeepSeek step runs with `--no-fallback`, so VCB raises during peak hours.
- `run_vcb` prints `[target-sha256] <hash>` to stderr; pass it to `apply_dispatch.py --expect-sha256`, which refuses a changed target. Flag chosen over a sidecar file (owner, 2026-12-21).
- Seam: omitting `--expect-sha256` skips the check silently; always use the full command in `rebuild/README.md`.
- If `apply_dispatch.py` refuses because the target changed, rerun VCB; never hand-edit the patch.
- Trap: `codegraph` resolves `file_path` against `repo_path`, not cwd; any new file read must join the two. Mocked tests miss this.

## Archive

Old bloated docs (plan-block history, file/dir doc overflow, old tier-escalation notes) removed from the tree entirely.
Recoverable via `git show 82e81f8:docs/artifact/<path>` (last commit before removal) if ever needed.
`SALVAGE_PLAN.md` (2026-09-05 keep/rewrite/drop decision, executed) removed 2026-09-18 — `git show b27204f:SALVAGE_PLAN.md`.
