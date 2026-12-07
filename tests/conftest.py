"""Shared pytest fixtures for the news_reader test suite.

All fixtures produce realistic data that mirrors the Iran conflict news
pipeline without requiring network access or API keys.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

# Ensure the project root is importable (run_pipeline, models, etc.)
PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from models import load_config, PipelineConfig, SourceConfig


# ---------------------------------------------------------------------------
# Git isolation guard
# ---------------------------------------------------------------------------

# Every module that can add/commit/push to the real repository, paired with the
# lowest-level git helper it uses.  The guard no-ops that helper on each so no
# test can ever create a commit or push.  ``stages.publish`` has no
# ``_git_commit_file``: it pushes through its ``_git_publish`` helper.
# ``stages.translate_fa`` is neutralised at ``_run_git``, NOT
# ``_git_commit_push``: tests exercise ``_git_commit_push`` by replacing
# ``_run_git`` themselves, and patching the low-level runner keeps that working.
_GIT_HELPERS = [
    ("stages.empty_streak", "_git_commit_file"),
    ("stages.metrics", "_git_commit_file"),
    ("stages.mailer", "_git_commit_file"),
    ("progress", "_git_commit_file"),
    ("stages.publish", "_git_publish"),
    ("stages.translate_fa", "_run_git"),
]


class _NoGitResult:
    """Stand-in for ``subprocess.CompletedProcess`` reporting a clean tree."""

    returncode = 0
    stdout = ""
    stderr = ""


def _noop_git(*args, **kwargs):
    """Do nothing, as if there were no staged changes to commit or push."""
    return _NoGitResult()


@pytest.fixture(autouse=True)
def _no_real_git(monkeypatch):
    """No test may commit or push to the real repository."""
    for module_name, helper in _GIT_HELPERS:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        if hasattr(module, helper):
            monkeypatch.setattr(module, helper, _noop_git)


# ---------------------------------------------------------------------------
# Repository write guard
# ---------------------------------------------------------------------------


def _repo_fingerprint() -> str:
    """Status of the working tree plus size and mtime of every changed or
    untracked path, so a test writing to an already-dirty file is caught."""
    import os
    import subprocess

    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=PROJECT_ROOT, capture_output=True, text=True,
    ).stdout
    parts = [status]
    for line in status.splitlines():
        path = os.path.join(PROJECT_ROOT, line[3:].split(" -> ")[-1].strip('"'))
        try:
            st = os.stat(path)
            parts.append(f"{path}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append(f"{path}:missing")
    return "\n".join(parts)


@pytest.fixture(autouse=True)
def _no_repo_writes():
    """No test may change files in the real repository (state files,
    published data, posts). Tests must write under tmp_path instead."""
    before = _repo_fingerprint()
    yield
    after = _repo_fingerprint()
    assert before == after, (
        "This test modified files in the repository working tree. "
        "Redirect its writes to tmp_path (see sample_config)."
    )


# ---------------------------------------------------------------------------
# Run directory
# ---------------------------------------------------------------------------


@pytest.fixture
def tmp_run_dir(tmp_path: Path) -> str:
    """Create a temporary run directory with the expected audit sub-dirs."""
    run_dir = tmp_path / "data" / "runs" / "2026-03-29-080000"
    run_dir.mkdir(parents=True)
    (run_dir / "audit").mkdir()
    (run_dir / "audit" / "llm_inputs").mkdir()
    (run_dir / "audit" / "llm_outputs").mkdir()
    return str(run_dir)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_config(tmp_path: Path) -> PipelineConfig:
    """Load the real config.yaml, with every state file moved into tmp_path.

    The real config points state files (empty streak, broadcast ledger,
    stop flag, metrics, run status) at git-tracked paths in the repo. Tests
    that run those stages must never write there, so each path is redirected
    to a per-test directory.
    """
    config_path = Path(PROJECT_ROOT) / "config.yaml"
    config = load_config(str(config_path))
    state = tmp_path / "_state"
    state.mkdir(exist_ok=True)
    redirects = {
        "empty_brief": ("state_file", "stopped_flag"),
        "mailer": ("sent_state_file",),
        "metrics": ("dashboard_file", "db_file"),
        "progress": ("status_file",),
    }
    for section, keys in redirects.items():
        cfg = getattr(config, section)
        for key in keys:
            if key in cfg:
                cfg[key] = str(state / Path(cfg[key]).name)
    return config


# ---------------------------------------------------------------------------
# Mock LLM client
# ---------------------------------------------------------------------------


class MockLLMClient:
    """Stand-in for AuditedLLMClient that never touches a real LLM API.

    Set ``mock_response`` to control what ``call()`` returns.
    """

    def __init__(self, run_dir: str, config: dict) -> None:
        self._run_dir = run_dir
        self._max_cost = float(config.get("max_cost_per_run_usd", 1.0))
        self._cumulative_cost = 0.0
        self._total_input_tokens = 0
        self._total_output_tokens = 0
        self._prompt_versions_used: dict[str, int] = {}
        self.calls: list[dict] = []

        # Default response returned by call().  Tests can override this.
        self.mock_response: str = '{"result": "mock"}'

    def call(
        self,
        stage: str,
        prompt_name: str,
        prompt_version: int,
        system: str,
        user_message: str,
        model: str = "",
        max_tokens: int = 4096,
    ) -> str:
        self.calls.append({
            "stage": stage,
            "prompt_name": prompt_name,
            "prompt_version": prompt_version,
            "system": system,
            "user_message": user_message,
            "model": model,
            "max_tokens": max_tokens,
        })
        self._prompt_versions_used[prompt_name] = prompt_version
        return self.mock_response

    @property
    def total_cost(self) -> float:
        return self._cumulative_cost

    @property
    def total_tokens(self) -> dict:
        return {
            "input": self._total_input_tokens,
            "output": self._total_output_tokens,
        }

    @property
    def prompt_versions_used(self) -> dict[str, int]:
        return dict(self._prompt_versions_used)


@pytest.fixture
def mock_llm_client(tmp_run_dir: str, sample_config: PipelineConfig) -> MockLLMClient:
    """Return a MockLLMClient wired to the temporary run directory."""
    return MockLLMClient(tmp_run_dir, sample_config.budget)


# ---------------------------------------------------------------------------
# Mock HTTP client
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_http_client(tmp_run_dir: str):
    """Return an AuditedHTTPClient pointed at the temp run directory."""
    from audit_logger import AuditedHTTPClient
    return AuditedHTTPClient(tmp_run_dir)


# ---------------------------------------------------------------------------
# Sample pipeline items
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_raw_items() -> list[dict]:
    """Three realistic RawItem dicts covering English sources."""
    return [
        {
            "source": "aljazeera",
            "source_url": "https://aljazeera.com/news/2026/03/29/iran-israel-tensions-escalate",
            "timestamp": "2026-03-29T06:00:00+00:00",
            "title": "Iran-Israel tensions escalate after drone strike near Isfahan",
            "text": (
                "Tensions between Iran and Israel surged on Saturday after reports "
                "of a drone strike near the city of Isfahan. Iranian state media "
                "confirmed explosions were heard but denied significant damage. "
                "Israel has not officially commented on the incident."
            ),
            "language": "en",
            "fetch_id": "aj001",
        },
        {
            "source": "reuters",
            "source_url": "https://reuters.com/world/middle-east/oil-prices-surge-iran-fears",
            "timestamp": "2026-03-29T07:15:00+00:00",
            "title": "Oil prices surge amid Iran conflict fears",
            "text": (
                "Brent crude jumped 4% to $96 per barrel on Friday as traders "
                "reacted to heightened military activity in the Persian Gulf region. "
                "Analysts warn that any disruption to the Strait of Hormuz could "
                "push prices above $100."
            ),
            "language": "en",
            "fetch_id": "rt001",
        },
        {
            "source": "aljazeera",
            "source_url": "https://aljazeera.com/news/2026/03/29/drone-attack-isfahan-iran",
            "timestamp": "2026-03-29T06:30:00+00:00",
            "title": "Drone attack reported near Isfahan, Iran denies major damage",
            "text": (
                "A drone attack was reported near Isfahan early Saturday morning. "
                "Iranian officials said air defenses intercepted most of the drones "
                "and that no critical infrastructure was hit. Regional analysts "
                "believe the attack originated from Israeli-controlled assets."
            ),
            "language": "en",
            "fetch_id": "aj002",
        },
    ]


@pytest.fixture
def sample_translated_items(sample_raw_items: list[dict]) -> list[dict]:
    """TranslatedItem dicts built from the raw items.

    English items pass through as-is.
    """
    items = []
    for raw in sample_raw_items:
        item = dict(raw)
        if raw["language"] == "en":
            item["text_en"] = raw["text"]
            item["title_en"] = raw["title"]
        item["translation_call_id"] = None
        items.append(item)
    return items


@pytest.fixture
def sample_deduped_items(sample_translated_items: list[dict]) -> list[dict]:
    """DedupedItem dicts with two clusters.

    Cluster 1: items 0 and 2 (both about the Isfahan drone strike).
    Cluster 2: item 1 (oil prices) is its own cluster.
    """
    items = []
    for i, trans in enumerate(sample_translated_items):
        item = dict(trans)
        if i in (0, 2):
            # Items 0 and 2 are about the same event
            item["event_id"] = "aj001"
            # Item 2 has longer text, so it is the primary
            item["is_primary"] = (i == 2)
            other_idx = 2 if i == 0 else 0
            item["related_sources"] = [sample_translated_items[other_idx]["source"]]
            item["similarity_scores"] = {
                sample_translated_items[other_idx]["fetch_id"]: 0.92,
            }
        else:
            item["event_id"] = trans["fetch_id"]
            item["is_primary"] = True
            item["related_sources"] = []
            item["similarity_scores"] = {}
        item["cluster_method"] = "tfidf_cosine"
        item["cluster_threshold"] = 0.85
        items.append(item)
    return items
