"""Translate the day's English brief to Farsi and update the Farsi bias
mirror. Runs after `publish` as the last pipeline stage.

Deploys are decoupled by language: `publish` commits and pushes the English
post on its own, and this stage independently translates and pushes the
Farsi post plus the Farsi bias mirror (`docs/_fa_posts/`,
`docs/_data/source_biases_fa.json`). A failure here therefore never blocks
the English brief; it only leaves that day's Farsi edition unpushed and is
recorded as a failed stage in run_meta.json.

Translation stages use `models.translate_fa` from config when set, falling
back to `models.default`. Runtime model failover is handled inside
AuditedLLMClient.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path

import jdatetime

from models import PipelineConfig
from llm_client import AuditedLLMClient, extract_json
from audit_logger import AuditedHTTPClient
from prompt_loader import load_prompt
from stages.render_check import check_and_repair

logger = logging.getLogger(__name__)


BIASES_PATH = Path("docs/_data/source_biases.json")
BIASES_FA_PATH = Path("docs/_data/source_biases_fa.json")
FA_POSTS_DIR = Path("docs/_fa_posts")
FA_BACKFILLED_SUFFIX = " (با تأخیر)"
# Language-neutral review fields copied verbatim from the English entry and
# kept in sync on every run (status changes when a reviewer approves or
# declines an entry).
REVIEW_FIELDS = (
    "status", "status_before_review", "decline_reason", "relevance",
    "classes", "observations", "reviewed", "compared_with", "duplicate_of",
    "review_round",
)

BIAS_BATCH_SIZE = 1  # One entry per call — individual bias `detail` fields
                     # can be very long, and Farsi output uses more tokens
                     # than English, so batching risks mid-reply truncation.

# Free-tier models occasionally ignore "return only the translation" and
# emit their chain-of-thought instead. These markers, plus the script and
# length heuristics below, catch that before a reasoning dump is published.
REASONING_MARKERS = (
    "the user wants",
    "let me translate",
    "i need to translate",
    "here's the translation",
    "check for any missed",
    "return only the translated",
)

# Scripts that never belong in a Farsi brief (Arabic script plus Latin for
# URLs and untranslated names). A model answering in the wrong language or
# leaking reasoning often shows up as stray Cyrillic/CJK/Hangul text.
FOREIGN_SCRIPT_RANGES = {
    "Cyrillic": (0x0400, 0x04FF),
    "CJK": (0x4E00, 0x9FFF),
    "Hangul": (0xAC00, 0xD7AF),
}
FOREIGN_SCRIPT_MIN_CHARS = 3

UNCLOSED_TAGS_RE = re.compile(r"unclosed tag\(s\):\s*(.+)$")


PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _to_persian_digits(text: str) -> str:
    return text.translate(PERSIAN_DIGITS)


def _shamsi_date(iso_date: str) -> str:
    """Convert a YYYY-MM-DD Gregorian date to a Farsi Shamsi string.

    Output format is day-month-year in logical order with Persian digits,
    e.g. "۲۷ فروردین ۱۴۰۵". Rendered in an RTL paragraph the visual
    left-to-right reading is year-month-day.
    """
    year, month, day = (int(part) for part in iso_date.split("-"))
    jdt = jdatetime.date.fromgregorian(year=year, month=month, day=day)
    month_name = jdt.j_months_fa[jdt.month - 1]
    return f"{_to_persian_digits(str(jdt.day))} {month_name} {_to_persian_digits(str(jdt.year))}"


def _split_frontmatter(markdown: str) -> tuple[dict, str]:
    """Return (frontmatter_dict, body_markdown) from a Jekyll post file."""
    if not markdown.startswith("---"):
        return {}, markdown
    end = markdown.find("\n---", 3)
    if end == -1:
        return {}, markdown
    raw_fm = markdown[3:end].strip()
    body = markdown[end + 4:].lstrip("\n")
    fm: dict = {}
    for line in raw_fm.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        fm[key.strip()] = value.strip().strip('"')
    return fm, body


def _build_fa_frontmatter(
    date_str: str,
    fa_date_str: str,
    fa_title: str,
    generated_at: str | None,
    sources_down: list[str],
    models_used: list[str],
    backfilled: bool = False,
) -> str:
    lines = [
        "---",
        "layout: post",
        "lang: fa",
        f'title: "{fa_title}"',
        f"date: {date_str}",
        f'date_fa: "{fa_date_str}"',
        f"sources_down: {json.dumps(sources_down, ensure_ascii=False)}",
    ]
    if backfilled:
        lines.append("backfilled: true")
    if generated_at:
        lines.append(f'generated_at: "{generated_at}"')
    if models_used:
        lines.append(f"models_used: {json.dumps(models_used)}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines) + "\n"


def _fa_title_for_date(fa_date_str: str, backfilled: bool = False) -> str:
    suffix = FA_BACKFILLED_SUFFIX if backfilled else ""
    return f"گزارش روزانه: {fa_date_str}{suffix}"


def _reasoning_leak_issues(fa_body: str, en_body: str) -> list[str]:
    """Detect a model dumping its reasoning instead of a translation."""
    issues: list[str] = []
    lowered = fa_body.lower()
    for marker in REASONING_MARKERS:
        if marker in lowered:
            issues.append(f"reasoning marker: {marker!r}")

    latin = sum(1 for ch in fa_body if "a" <= ch.lower() <= "z")
    non_space = sum(1 for ch in fa_body if not ch.isspace())
    if non_space and latin / non_space > 0.45:
        issues.append(
            f"latin-letter ratio {latin / non_space:.2f} suggests untranslated text"
        )

    for name, (lo, hi) in FOREIGN_SCRIPT_RANGES.items():
        count = sum(1 for ch in fa_body if lo <= ord(ch) <= hi)
        if count >= FOREIGN_SCRIPT_MIN_CHARS:
            issues.append(f"stray {name} script ({count} chars) in Farsi body")

    if en_body and len(en_body) > 300 and len(fa_body) > 2.5 * len(en_body):
        issues.append(
            f"Farsi body is {len(fa_body) / len(en_body):.1f}x the English body"
        )
    return issues


def _autoclose_unclosed_tags(body: str, issues: list[str]) -> tuple[str, list[str]]:
    """Close details/summary tags left open by a truncated translation.

    Only attempted when the sole structural problem is unclosed tags; any
    other damage (an unbalanced closing tag, escaped entities) is left for
    the caller to reject. Kramdown mis-renders a bare unclosed
    ``<details>``/``<summary>`` (the brief collapses into the toggle label),
    so appending the missing closers turns the worst case into a renderable
    page instead of failing the whole Farsi edition.
    """
    tags: list[str] = []
    for issue in issues:
        match = UNCLOSED_TAGS_RE.search(issue)
        if match:
            tags = [t.strip() for t in match.group(1).split(",") if t.strip()]
            break
    if not tags:
        return body, []
    closers = "\n".join(f"</{tag}>" for tag in reversed(tags))
    fixed = body.rstrip() + "\n" + closers + "\n"
    return fixed, [f"autoclosed unclosed tag(s): {', '.join(tags)}"]


def _validate_fa_body(
    fa_body: str, en_body: str, *, allow_autoclose: bool
) -> tuple[str, list[str], list[str]]:
    """Run the render check and reasoning-leak guard on a Farsi body.

    Returns ``(body, repairs, blocking_issues)``. When ``allow_autoclose`` is
    set, a body whose only structural problem is unclosed tags is closed and
    re-checked.
    """
    body, repairs, issues = check_and_repair(fa_body)
    if allow_autoclose and issues and all("unclosed tag" in i for i in issues):
        body, ac_repairs = _autoclose_unclosed_tags(body, issues)
        repairs.extend(ac_repairs)
        body, more_repairs, issues = check_and_repair(body)
        repairs.extend(more_repairs)
    blocking = issues + _reasoning_leak_issues(body, en_body)
    return body, repairs, blocking


def _translate_brief(
    body_markdown: str,
    category_translations: dict[str, str],
    llm_client: AuditedLLMClient,
    config: PipelineConfig,
    correction: str | None = None,
) -> str:
    template = load_prompt("translate_brief_fa", config.paths.get("prompts_dir", "prompts"))
    dictionary = "\n".join(
        f'  - "{en}" → "{fa}"' for en, fa in category_translations.items()
    )
    system, user_msg, version = template.render(
        category_dictionary=dictionary or "(none)",
        brief_markdown=body_markdown,
    )
    if correction:
        user_msg = f"{user_msg}\n\n{correction}"
    model = config.models.get("translate_fa") or config.models.get(
        "default", ""
    )
    response = llm_client.call(
        stage="translate_fa",
        prompt_name="translate_brief_fa",
        prompt_version=version,
        system=system,
        user_message=user_msg,
        model=model,
        max_tokens=8192,
    )
    cleaned = response.strip()
    cleaned = re.sub(r"^```(?:markdown)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned + ("\n" if not cleaned.endswith("\n") else "")


def _translate_bias_batch(
    entries: list[dict],
    llm_client: AuditedLLMClient,
    config: PipelineConfig,
) -> list[dict]:
    template = load_prompt("translate_biases_fa", config.paths.get("prompts_dir", "prompts"))
    system, user_msg, version = template.render(
        entries_json=json.dumps(entries, ensure_ascii=False, indent=2),
    )
    model = config.models.get("translate_fa") or config.models.get(
        "default", ""
    )
    try:
        response = llm_client.call(
            stage="translate_fa",
            prompt_name="translate_biases_fa",
            prompt_version=version,
            system=system,
            user_message=user_msg,
            model=model,
            max_tokens=16384,
        )
    except Exception as e:
        logger.warning(
            f"Bias batch LLM call failed for {len(entries)} entries, "
            f"falling back to English with pattern_en: {e}",
            exc_info=True,
        )
        return [_with_pattern_en(e) for e in entries]
    try:
        translated = extract_json(response)
    except (json.JSONDecodeError, Exception) as e:
        logger.error(f"Bias batch translation returned invalid JSON: {e}")
        return [_with_pattern_en(e) for e in entries]
    if not isinstance(translated, list) or len(translated) != len(entries):
        logger.warning("Bias batch translation returned wrong shape; falling back.")
        return [_with_pattern_en(e) for e in entries]
    # Force copy-through of fields that must never be translated, and
    # stash the original English pattern so we can identify this entry
    # across languages on future runs.
    for src, dst in zip(entries, translated):
        dst["pattern_en"] = src.get("pattern", "")
        for key in ("date_added", "example_url") + REVIEW_FIELDS:
            if key in src:
                dst[key] = src[key]
    return translated


def _with_pattern_en(entry: dict) -> dict:
    """Return a copy of an English bias entry tagged with its own
    pattern_en (so round-trip 'fallback to English' still carries the
    stable id needed for future matching)."""
    out = dict(entry)
    out["pattern_en"] = entry.get("pattern", "")
    return out


def _bias_key(entry: dict) -> tuple[str, str]:
    """Stable identity for a bias entry within its source, independent
    of language. Farsi entries carry the original English pattern in
    `pattern_en`; English entries only have `pattern`."""
    pattern = entry.get("pattern_en") or entry.get("pattern", "")
    return (pattern, entry.get("date_added", ""))


def _translate_new_biases(
    llm_client: AuditedLLMClient,
    config: PipelineConfig,
) -> dict:
    """Merge new/changed English bias entries into the Farsi mirror.

    Existing Farsi entries are preserved byte-for-byte. Only entries whose
    (pattern, date_added) identity is missing from the Farsi file get
    translated and added. Per-source top-level fields like `display_name`
    and `notes` are copied from the Farsi file when present, otherwise
    taken from the English file as-is (expected to be translated by the
    one-time bootstrap script).
    """
    if not BIASES_PATH.exists():
        logger.info("No source_biases.json on disk; skipping Farsi bias sync.")
        return {"new_biases_translated": 0}

    en_data = json.loads(BIASES_PATH.read_text(encoding="utf-8"))
    if BIASES_FA_PATH.exists():
        fa_data = json.loads(BIASES_FA_PATH.read_text(encoding="utf-8"))
    else:
        fa_data = {}

    new_count = 0
    for source_key, en_source in en_data.items():
        fa_source = fa_data.get(source_key, {})
        # Carry display_name / notes across — if the Farsi file was
        # bootstrapped these are already translated; if this is a brand-new
        # source we fall back to the English strings and the bootstrap
        # script can be re-run later to catch them up.
        display_name = fa_source.get("display_name") or en_source.get("display_name", source_key)
        notes = fa_source.get("notes", en_source.get("notes", ""))

        en_by_key = {_bias_key(b): b for b in en_source.get("biases", [])}
        for fa_entry in fa_source.get("biases", []):
            en_entry = en_by_key.get(_bias_key(fa_entry))
            if en_entry:
                for key in REVIEW_FIELDS:
                    if key in en_entry:
                        fa_entry[key] = en_entry[key]

        existing_keys = { _bias_key(b) for b in fa_source.get("biases", []) }
        to_translate = [
            b for b in en_source.get("biases", [])
            if _bias_key(b) not in existing_keys
        ]

        translated_new: list[dict] = []
        for i in range(0, len(to_translate), BIAS_BATCH_SIZE):
            batch = to_translate[i:i + BIAS_BATCH_SIZE]
            logger.info(
                f"Translating bias batch for {source_key}: "
                f"{i + 1}-{i + len(batch)} of {len(to_translate)}"
            )
            translated_new.extend(_translate_bias_batch(batch, llm_client, config))
            new_count += len(batch)

        fa_data[source_key] = {
            "display_name": display_name,
            "notes": notes,
            "biases": fa_source.get("biases", []) + translated_new,
        }

    BIASES_FA_PATH.parent.mkdir(parents=True, exist_ok=True)
    BIASES_FA_PATH.write_text(
        json.dumps(fa_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return {"new_biases_translated": new_count}


def _run_git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + list(args), capture_output=True, text=True, timeout=60
    )


def _git_commit_push(date_str: str) -> None:
    """Commit and push the Farsi artifacts only.

    The English post was already committed and pushed by the publish stage;
    this stage deploys the Farsi edition independently.
    """
    _run_git("add", "docs/_fa_posts/", "docs/_data/source_biases_fa.json")
    result = _run_git("diff", "--cached", "--quiet")
    if result.returncode == 0:
        logger.info("No changes to commit")
        return
    _run_git("commit", "-m", f"Daily brief: {date_str} (fa)")
    push = _run_git("push", "origin", "master")
    if push.returncode != 0:
        logger.warning(f"git push failed: {push.stderr.strip()}")


def run_translate_fa(
    run_dir: str,
    config: PipelineConfig,
    llm_client: AuditedLLMClient,
    http_client: AuditedHTTPClient,
    force_backfilled: bool = False,
) -> dict:
    tfa = config.translate_fa or {}
    if not tfa.get("enabled", False):
        logger.info("translate_fa disabled; skipping.")
        return {"status": "skipped"}

    run_path = Path(run_dir)
    date_str = run_path.name[:10]  # YYYY-MM-DD from run_id

    site_dir = Path(config.publish.get("site_dir", "docs"))
    en_post_path = site_dir / "_posts" / f"{date_str}-daily-brief.md"
    if not en_post_path.exists():
        logger.error(f"English post not found at {en_post_path}; cannot translate.")
        return {"status": "failed", "reason": "no_english_post"}

    # Parse the English post to split frontmatter from body.
    raw_post = en_post_path.read_text(encoding="utf-8")
    frontmatter, body = _split_frontmatter(raw_post)

    # Translate, then validate. A rejection triggers one correction retry
    # (asking the model to close its tags and return a complete translation);
    # if that still fails, unclosed tags are auto-closed as a last resort.
    # Anything still structurally broken fails the stage, so nothing broken
    # is pushed.
    category_translations = tfa.get("category_translations", {})
    logger.info("Translating English brief body to Farsi...")
    fa_body = _translate_brief(body, category_translations, llm_client, config)

    fa_body, fa_repairs, validation_issues = _validate_fa_body(
        fa_body, body, allow_autoclose=False
    )
    if validation_issues:
        logger.warning(
            "Farsi translation rejected (%s); retrying once with a "
            "correction prompt",
            "; ".join(validation_issues),
        )
        correction = (
            "Your previous reply was rejected: "
            + "; ".join(validation_issues)
            + ". Return ONLY the complete Farsi translation. Open and close "
            "every <details> block with </details> and every <summary> with "
            "</summary>."
        )
        fa_body = _translate_brief(
            body,
            category_translations,
            llm_client,
            config,
            correction=correction,
        )
        fa_body, fa_repairs, validation_issues = _validate_fa_body(
            fa_body, body, allow_autoclose=True
        )
    if fa_repairs:
        logger.warning(
            "Farsi post render check repaired: " + "; ".join(sorted(set(fa_repairs)))
        )
    if validation_issues:
        raise RuntimeError(
            "Farsi translation rejected by render check: "
            + "; ".join(validation_issues)
        )

    # Build Farsi frontmatter.
    backfilled = force_backfilled or (
        str(frontmatter.get("backfilled", "")).lower() == "true"
    )
    fa_date_str = _shamsi_date(date_str)
    fa_title = _fa_title_for_date(fa_date_str, backfilled=backfilled)
    sources_down = []
    if "sources_down" in frontmatter:
        try:
            sources_down = json.loads(frontmatter["sources_down"])
        except json.JSONDecodeError:
            sources_down = []
    models_used: list[str] = []
    if "models_used" in frontmatter:
        try:
            models_used = json.loads(frontmatter["models_used"])
        except json.JSONDecodeError:
            models_used = []
    fa_fm = _build_fa_frontmatter(
        date_str=date_str,
        fa_date_str=fa_date_str,
        fa_title=fa_title,
        generated_at=frontmatter.get("generated_at"),
        sources_down=sources_down,
        models_used=models_used,
        backfilled=backfilled,
    )

    # Write the Farsi post.
    FA_POSTS_DIR.mkdir(parents=True, exist_ok=True)
    fa_post_path = FA_POSTS_DIR / f"{date_str}-daily-brief.md"
    fa_post_path.write_text(fa_fm + fa_body, encoding="utf-8")
    logger.info(f"Wrote Farsi post to {fa_post_path}")

    # Merge any new English bias entries into the Farsi mirror.
    # Bias sync is degraded gracefully: individual batch failures fall back
    # to English with pattern_en, and unexpected errors do not block the
    # Farsi post which was already written.
    try:
        bias_result = _translate_new_biases(llm_client, config)
    except Exception as e:
        logger.warning(f"Bias sync failed, keeping existing Farsi biases: {e}", exc_info=True)
        bias_result = {"new_biases_translated": 0, "bias_sync_error": str(e)}
    logger.info(
        f"Bias sync: {bias_result.get('new_biases_translated', 0)} new entries translated."
    )

    # Independent Farsi commit + push (English already shipped via publish).
    _git_commit_push(date_str)

    return {
        "status": "published",
        "fa_post": str(fa_post_path),
        **bias_result,
    }
