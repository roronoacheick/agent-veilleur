"""Couche LLM : fournisseur configurable, prompts versionnés, cache et comptage des coûts."""

from veilleur.llm.cache import AssessmentCache, cache_key
from veilleur.llm.prompts import SystemPrompt, load_system_prompt, render_batch
from veilleur.llm.providers import (
    AnthropicProvider,
    FakeProvider,
    GroqProvider,
    LlmError,
    LlmProvider,
    build_provider,
)
from veilleur.llm.schemas import Assessment, AssessmentOut, LlmCall, LlmItem, LlmStats, Usage
from veilleur.llm.scorer import LlmScorer

__all__ = [
    "AnthropicProvider",
    "Assessment",
    "AssessmentCache",
    "AssessmentOut",
    "FakeProvider",
    "GroqProvider",
    "LlmCall",
    "LlmError",
    "LlmItem",
    "LlmProvider",
    "LlmScorer",
    "LlmStats",
    "SystemPrompt",
    "Usage",
    "build_provider",
    "cache_key",
    "load_system_prompt",
    "render_batch",
]
