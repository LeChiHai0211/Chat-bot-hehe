"""Loader for version-controlled modular DT Food system prompts."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from app.services.rag_service import strip_vietnamese_accents

PROMPTS_DIR = Path(__file__).resolve().parent
CORE_PROMPT_PATH = PROMPTS_DIR / "core.md"
MODULES_PATH = PROMPTS_DIR / "modules.yaml"
TAIL_CONSTRAINTS_PATH = PROMPTS_DIR / "tail_constraints.md"


@lru_cache(maxsize=1)
def load_core_prompt() -> str:
    return CORE_PROMPT_PATH.read_text(encoding="utf-8").strip()


@lru_cache(maxsize=1)
def load_prompt_modules() -> dict[str, dict[str, Any]]:
    raw = yaml.safe_load(MODULES_PATH.read_text(encoding="utf-8")) or {}
    return dict(raw.get("modules") or {})


@lru_cache(maxsize=1)
def load_tail_constraints() -> str:
    return TAIL_CONSTRAINTS_PATH.read_text(encoding="utf-8").strip()


def clear_prompt_cache() -> None:
    load_core_prompt.cache_clear()
    load_prompt_modules.cache_clear()
    load_tail_constraints.cache_clear()


def select_prompt_modules(
    *,
    intents: list[str] | tuple[str, ...] = (),
    query: str = "",
    interaction_mode: str = "inquiry",
) -> list[str]:
    """Select only relevant prompt module names for the current turn."""
    modules = load_prompt_modules()
    selected: list[str] = []
    q_ascii = strip_vietnamese_accents(query or "").lower()

    # 1. Explicit intent labels (from TurnAnalysis or DecisionEngine)
    for intent in intents:
        if intent in modules and intent not in selected:
            selected.append(intent)

    # 2. Interaction mode boost
    if interaction_mode in {"warranty_exclusion", "policy_pushback"}:
        if "warranty_pushback" not in selected and "warranty_pushback" in modules:
            selected.append("warranty_pushback")

    # 3. Keyword fallback scan so USE_LLM_ROUTER=false still selects accurately
    for name, spec in modules.items():
        if name in selected:
            continue
        keywords = spec.get("keywords") or []
        if any(str(kw).lower() in q_ascii for kw in keywords):
            selected.append(name)

    return selected


def render_modules_block(module_names: list[str]) -> str:
    modules = load_prompt_modules()
    blocks = [
        str(modules[name].get("content", "")).strip()
        for name in module_names
        if name in modules and str(modules[name].get("content", "")).strip()
    ]
    return "\n\n".join(blocks)


def compose_versioned_prompt(
    *,
    intents: list[str] | tuple[str, ...] = (),
    query: str = "",
    interaction_mode: str = "inquiry",
    extra_sections: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Compose ``core + selected dynamic modules + extra sections`` (tail added AFTER RAG context)."""
    selected = select_prompt_modules(
        intents=intents,
        query=query,
        interaction_mode=interaction_mode,
    )
    parts: list[str] = [load_core_prompt()]
    mod_block = render_modules_block(selected)
    if mod_block:
        parts.append(mod_block)
    if extra_sections:
        for sec in extra_sections:
            if sec and sec.strip():
                parts.append(sec.strip())
    return "\n\n".join(parts), selected


def append_tail_constraints(prompt_with_rag: str) -> str:
    """Place the strictest rules AFTER RAG context to counter lost-in-the-middle effects."""
    tail = load_tail_constraints()
    if not tail:
        return prompt_with_rag
    if tail in prompt_with_rag:
        return prompt_with_rag
    return f"{prompt_with_rag}\n\n{tail}"
