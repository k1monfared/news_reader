"""Bias classes and the neutral-writing rules derived from them.

The class taxonomy lives in ``docs/_data/bias_classes.json`` so the site's
Bias page and the pipeline prompts read the same definitions.
"""
from __future__ import annotations

import json
from pathlib import Path

CLASSES_PATH = Path("docs/_data/bias_classes.json")


def load_bias_classes(path: Path = CLASSES_PATH) -> dict[str, dict]:
    """Return the class definitions keyed by code, or {} if the file is missing."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("classes", {})


def build_bias_rules(path: Path = CLASSES_PATH) -> str:
    """Format every class rule as a bullet list for prompts."""
    classes = load_bias_classes(path)
    lines = [
        f"- {c['label']}: {c['rule']}"
        for c in classes.values()
        if c.get("rule")
    ]
    return "\n".join(lines) if lines else "No neutral-writing rules defined."


def load_source_notes(path: Path = CLASSES_PATH) -> dict[str, str]:
    """Return the per-source debias notes keyed by source name."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("source_notes", {})


def build_debias_notes(sources: list[str], path: Path = CLASSES_PATH) -> str:
    """Format the notes of the given sources as prompt lines."""
    notes = load_source_notes(path)
    lines = [f"- {name}: {notes[name]}" for name in sources if notes.get(name)]
    return "\n".join(lines) if lines else "No specific debias notes."


def build_class_menu(path: Path = CLASSES_PATH) -> str:
    """Format class codes, labels and descriptions for the detection prompt."""
    classes = load_bias_classes(path)
    return "\n".join(
        f"- {code}: {c['label']}. {c['description']}" for code, c in classes.items()
    )
