# Claude Instructions

## Project Overview
Daily automated news digest pipeline covering the US-Israel-Iran war. Fetches from 4 sources (Al Jazeera, Reuters, France 24, Euronews), deduplicates, filters by importance, categorizes into topic buckets, produces an expandable-format blog post, reviews editorially, detects source biases, verifies links, and publishes to GitHub Pages.

## Project Stage Definitions

### 1. Initial Setup
- Repository created, basic structure in place
- Template files copied and configured
- Ready to start development

### 2. Proof of Concept (POC)
- Validating core concept/technology
- Experimenting with approaches
- Not production-ready
- Goal: Answer "Can this work?"

### 3. Minimum Viable Product (MVP)
- First usable version with core features
- May have bugs blocking demo/production
- Focus on core functionality only
- Goal: Get something working end-to-end

### 4. Beta Release
- Feature-complete for v1.0 scope
- Functional but missing polish features
- Known list of features X, Y, Z to add
- May have active testers/users
- Goal: Refinement and feature completion

### 5. Production Ready
- Stable, tested, documented
- All planned features implemented
- Ready for real-world use
- Active maintenance

### 6. Maintenance Mode
- Core features complete and stable
- Nice-to-have features queued (A, B, C)
- Only accepting specific contributions
- Minimal active development

## Development Commands
All project commands are defined in `.claude/commands.env`

## Git Workflow
- Run tests before every commit/push
- Only push if all tests pass
- Use descriptive commit messages

## Implementation Rules
**No creative liberties** - Only implement what is explicitly discussed and decided
- Never invent UI elements, charts, or features without user approval
- Never create placeholder/demo content or hardcoded values
- Always ask "what should this show?" before creating any display elements

**Data-driven approach** - All content must come from files
- Create data files first, then build components that read from them
- For mockups: create realistic data files, never hardcode values
- Example: inventory dashboard needs `data/inventory.json`, not `const items = [...]`

**Decision-first workflow**
1. Discuss what to build (purpose, data, layout)
2. Create data structure/files
3. Build components that consume the data
4. Document everything as you go at each step

## Documentation Format
**Use loglog format** for all documentation and notes
- Create documentation as `*.log` files using loglog syntax
- Convert to markdown when needed: `loglog file.log > file.md`
- Follow loglog syntax from https://github.com/k1monfared/loglog
- Installation: `pip install loglog` or `cargo install loglog`

## Code Conventions
- Python 3.11+, Pydantic v2 for data models
- `from __future__ import annotations` in all files
- Each pipeline stage: `run_{stage}(run_dir, config, llm_client, http_client) -> dict`
- Config in config.yaml, prompts in prompts/*.yaml
- All LLM calls go through `AuditedLLMClient`, all HTTP through `AuditedHTTPClient`

## Testing Instructions
- Run tests: `pytest tests/`
- Tests use mocked LLM and HTTP clients (no network needed)
- Golden dataset in `tests/golden/items.json`
- Tests must not write to the repo: `sample_config` points every state file at `tmp_path`, and an autouse guard in `tests/conftest.py` fails any test that changes the working tree

## Architecture Notes
- Pipeline stages in `stages/*.py`, each reads previous stage's JSON output
- Run isolation: `data/runs/{YYYY-MM-DD-HHMMSS}/` per run
- Audit trail: `audit/llm_calls.jsonl` (includes `model` and `failed_over_from`), `audit/llm_inputs/`, `audit/llm_outputs/`, `audit/api_calls.jsonl`
- Prompt templates in `prompts/*.yaml` with version tracking
- Source fetchers in `stages/fetchers/` behind `BaseFetcher` interface
- Bias tracking: `docs/_data/source_biases.json` (detected in editorial stage, displayed on the Bias page `/bias/` via `docs/_includes/bias_page.html`). Entry `status` is `confirmed` (approved), `suggested` (pending) or `declined`; declined entries keep `status_before_review` and `decline_reason` (`off_topic`, `not_an_observation`, `quoted_source`, `normal_reporting`, `unsupported`, `duplicate` with `duplicate_of`, `mixed_bundle`, each with an `i18n.yml` label) and are never deleted or re-added. `review_round` records which review decided the entry. A pattern is approved only when the tilt is in the outlet's own words or choices and its example shows it. Each entry carries `relevance`, `classes` and per-observation `observations` labels.
- Bias classes: `docs/_data/bias_classes.json` defines the eleven classes (including `SANIT`, sanitized and gamified language: military jargon, marketing and game metaphors in the writer's own voice), their neutral-writing `rule`s (with Farsi text), the per-source debias notes for the summarizer (`source_notes`, moved out of config.yaml) and the `prompt_updates` log shown on the Bias page. Each approved entry on the Bias page shows a "New prompt" fold with its source's note (this source only) and its classes' rules (all sources). `bias_rules.py` turns them into the `{bias_rules}` block for the summarize and editorial prompts and the class menu for `detect_biases`. Bias detection only sees items the filter included, must assign a known class, and skips patterns matching declined entries.
- Prompt templates: only `user_template` is filled by `PromptTemplate.render`. Never put `{placeholders}` in a `system` prompt (tests/test_bias_handling.py guards this).
- LLM models and failover: `models.default` (English stages), `models.translate_fa` override, `models.fallbacks` chain tried in order on 429/5xx/empty-content; permanent provider errors (400) skip to the next model immediately. Configured via `config.yaml`.
- Decoupled deploys by language: `publish` commits/pushes the English post on its own; `translate_fa` independently translates and commits/pushes only Farsi artifacts (`docs/_fa_posts/`, `docs/_data/source_biases_fa.json`). A translation failure never blocks the English brief.
- Critical stages (fail the CI run with a non-zero exit): fetch (all sources down), filter, summarize, render_check, publish (English), translate_fa (Farsi). Editorial degrades to the unedited draft and records a `degraded` flag in run_meta instead of failing silently.
- Render check (`stages/render_check.py`): runs after verify, before publish. Kramdown (with `parse_block_html: true`) mis-renders bare `<details>`/`<summary>` tags (the brief collapses into the summary and literal `</summary>` text shows) and bare `|` separators (the Sources line becomes a table). The stage auto-repairs missing `markdown="block"`/`markdown="span"` attributes and escapes source-line pipes, then fails the run if structural damage remains. On failure, publish/translate_fa/mailer are skipped so no broken page or email ships. `translate_fa` runs the same checks on the Farsi body and additionally rejects reasoning-dump output (marker/script/length heuristics).
- Dashboard data: `stages/metrics.py` builds `docs/_data/dashboard.json` from `data/run_metrics.jsonl` (latest run per target date). `source_history` holds daily related (prefilter-passed) counts per source since per-source counts began, drawn on the Sources tab by `docs/assets/js/source_chart.js` (per-source, stacked and share views with source checkboxes). Run duration is computed from `started_at`/`finished_at` (`run_duration_s`), since older stored durations are inflated by the UTC offset. `scripts/build_failures.py` writes `docs/_data/failures.json`, whose `problems` list (every failed, recovered-same-day and degraded run) feeds the Reliability tab. Liquid helpers: `_includes/num.html` (comma thousands) and `_includes/duration.html` (HH:MM:SS).
- Backfilled posts: `run_meta.json` records `backfill: true` for backfill runs. Publish adds `backfilled: true` frontmatter plus a "(backfilled)" title suffix; translate_fa adds the Farsi "(با تأخیر)" suffix. The post layout, index pages, and prev/next nav append the marker to displayed dates.

## Naming Convention
- The conflict is called the "US-Israel-Iran war". It names all three parties without assigning direction: not "war on Iran" (directional), not "Iran war" or "Iran conflict" (leaves out the US and Israel)
- Site title: "US-Israel-Iran War: Daily Brief"
- Post titles: "Daily Brief: {Month Day, Year}" (no redundant conflict name)

## Deploying to GitHub Pages
GitHub Pages is configured to build from the `docs/` directory on `master`. Everything is one branch, one push. The pipeline's publish stage commits new posts and pushes master automatically. Site changes (layouts, CSS, pages) deploy with any normal `git push origin master`.

## Environment Setup
- Install deps: `pip install -r requirements.txt`
- Env vars: `OPENCODE_API_KEY` (OpenCode Zen; free-tier models configured in `config.yaml` under `models`)
- See `.env.example` for template
- Schedule: `bash schedule/setup.sh` to install cron job

## Project Status Tracking

### STATUS.log File
- Maintain project status in `STATUS.log` file (loglog format)
- Update "Last Updated" date when making changes
- Track current stage, development mode (Claude/Manual/Hybrid), and next milestone
- Run `/home/k1/public/update_project_status.sh` after updates to sync master status file

### Status Badges
Add to top of README files for quick visual reference:

**Status**: [🔴 POC | 🟡 MVP | 🔵 Beta | 🟢 Production | ⚫ Maintenance] | **Mode**: [🤖 Claude Code | 👤 Manual | 🔀 Hybrid] | **Updated**: YYYY-MM-DD

### Converting to Markdown
Convert loglog files to markdown when needed:
```bash
loglog STATUS.log > STATUS.md
loglog readme.log > README.md
```