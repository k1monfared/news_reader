"""Bias handling: prompt wiring, class rules, and the detection guardrails."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import bias_rules
from models import PipelineConfig, load_config
from prompt_loader import load_prompt
from stages import editorial as editorial_module
from stages.summarize import _build_debias_notes

PROMPTS = Path("prompts")
PLACEHOLDER = re.compile(r"(?<!\{)\{[a-z_]+\}(?!\})")


def _config() -> PipelineConfig:
    return PipelineConfig(
        sources=[], models={}, buckets=[], schedule={}, budget={},
        pipeline={}, publish={}, paths={"prompts_dir": "prompts"},
    )


class TestPromptPlaceholders:
    @pytest.mark.parametrize("path", sorted(PROMPTS.glob("*.yaml")), ids=lambda p: p.stem)
    def test_system_prompts_have_no_placeholders(self, path):
        """The loader never fills the system prompt, so a {name} there
        reaches the model as literal text (this hid the debias notes)."""
        template = load_prompt(path.stem)
        assert not PLACEHOLDER.search(template.system), PLACEHOLDER.findall(template.system)

    def test_summarize_receives_rules_and_debias_notes(self):
        config = load_config()
        template = load_prompt("summarize")
        system, user, _ = template.render(
            debias_notes=_build_debias_notes(config),
            bias_rules=bias_rules.build_bias_rules(),
            items="", min_bullets="0", max_bullets="5", sources_down="[]",
        )
        assert "{debias_notes}" not in system + user
        assert "aljazeera:" in user
        for c in bias_rules.load_bias_classes().values():
            assert c["rule"] in user

    def test_editorial_receives_rules(self):
        _, user, _ = load_prompt("editorial").render(
            report="r", raw_data="[]", bias_rules=bias_rules.build_bias_rules()
        )
        assert "Neutral-writing rules" in user
        assert "{bias_rules}" not in user


class TestBiasClasses:
    def test_every_class_has_rule_and_translations(self):
        classes = bias_rules.load_bias_classes()
        assert len(classes) == 10
        for code, c in classes.items():
            for key in ("label", "description", "rule", "label_fa", "description_fa", "rule_fa", "group"):
                assert c.get(key), (code, key)

    def test_bias_data_labels_use_known_classes(self):
        classes = set(bias_rules.load_bias_classes())
        data = json.loads(Path("docs/_data/source_biases.json").read_text())
        for src in data.values():
            for b in src["biases"]:
                assert set(b.get("classes", [])) <= classes
                if b["status"] == "declined":
                    assert b["decline_reason"] and b["status_before_review"]


class _FakeLLM:
    def __init__(self, response: dict):
        self.response = json.dumps(response)
        self.calls = []

    def call(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def _setup(tmp_path, monkeypatch, biases, items):
    biases_path = tmp_path / "source_biases.json"
    biases_path.write_text(json.dumps(biases))
    monkeypatch.setattr(editorial_module, "BIASES_PATH", biases_path)
    run = tmp_path / "run"
    run.mkdir()
    (run / "tracked_items.json").write_text(json.dumps(items))
    return run, biases_path


def _bias(pattern, status="suggested", classes=("ATTR",)):
    return {"pattern": pattern, "detail": pattern, "debias": "", "date_added": "2026-01-01",
            "status": status, "classes": list(classes)}


def _new(pattern, cls="ATTR", src="aljazeera"):
    return {"source": src, "class": cls, "pattern": pattern, "detail": pattern,
            "debias": "d", "example_text": "e", "example_url": "u", "unbiased_text": "n",
            "compared_with": ["reuters"]}


ITEMS = [
    {"source": "aljazeera", "title_en": "Iran war item", "text_en": "t", "source_url": "u1", "included": True},
    {"source": "aljazeera", "title_en": "Football final", "text_en": "t", "source_url": "u2", "included": False},
]


class TestBiasDetection:
    def test_only_included_items_and_no_declined_in_prompt(self, tmp_path, monkeypatch):
        biases = {"aljazeera": {"biases": [_bias("Kept pattern"), _bias("Sports hype framing", "declined", ())]}}
        run, _ = _setup(tmp_path, monkeypatch, biases, ITEMS)
        llm = _FakeLLM({"new_biases": []})
        editorial_module._run_bias_detection(run, _config(), llm)
        prompt = llm.calls[0]["user_message"]
        assert "Iran war item" in prompt
        assert "Football final" not in prompt
        assert "Kept pattern" in prompt and "[ATTR]" in prompt
        assert "Sports hype framing" not in prompt

    def test_unknown_class_is_rejected_and_valid_one_added(self, tmp_path, monkeypatch):
        biases = {"aljazeera": {"biases": []}}
        run, path = _setup(tmp_path, monkeypatch, biases, ITEMS)
        llm = _FakeLLM({"new_biases": [
            _new("Weird thing", cls="SPORTS"),
            _new("Siege wording for blockade", cls="NAME"),
        ]})
        editorial_module._run_bias_detection(run, _config(), llm)
        saved = json.loads(path.read_text())["aljazeera"]["biases"]
        assert [b["pattern"] for b in saved] == ["Siege wording for blockade"]
        assert saved[0]["classes"] == ["NAME"]
        assert saved[0]["relevance"] == "on_topic"
        assert saved[0]["compared_with"] == ["reuters"]

    def test_declined_duplicate_is_not_revived(self, tmp_path, monkeypatch):
        declined = _bias("Sports hype framing", "declined", ())
        biases = {"aljazeera": {"biases": [declined]}}
        run, path = _setup(tmp_path, monkeypatch, biases, ITEMS)
        llm = _FakeLLM({"new_biases": [_new("Sports hype framing", cls="RHET")]})
        editorial_module._run_bias_detection(run, _config(), llm)
        saved = json.loads(path.read_text())["aljazeera"]["biases"]
        assert len(saved) == 1
        assert saved[0]["status"] == "declined"
        assert saved[0]["detail"] == "Sports hype framing"


class TestSourceNotes:
    def test_every_configured_source_has_a_note(self):
        notes = bias_rules.load_source_notes()
        for source in load_config().sources:
            assert notes.get(source.name), source.name

    def test_summarize_notes_come_from_data_file(self):
        notes = bias_rules.load_source_notes()
        text = _build_debias_notes(load_config())
        assert f"- aljazeera: {notes['aljazeera']}" in text


def test_every_decline_reason_has_page_labels():
    import yaml

    i18n = yaml.safe_load(Path("docs/_data/i18n.yml").read_text())
    for path in ("docs/_data/source_biases.json", "docs/_data/source_biases_fa.json"):
        for src in json.loads(Path(path).read_text()).values():
            for b in src["biases"]:
                reason = b.get("decline_reason")
                if reason:
                    for lang in ("en", "fa"):
                        assert i18n[lang].get(f"bias_reason_{reason}"), (lang, reason)
