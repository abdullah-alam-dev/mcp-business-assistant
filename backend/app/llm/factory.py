from __future__ import annotations

import logging

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.deterministic import DeterministicProvider

log = logging.getLogger("biz.llm")


def _missing_key(provider: str, env_var: str) -> LLMProvider:
    # Degrade instead of crashing at startup: the deterministic provider is labelled "simulated, not AI"
    # in every chat response, so users are never misled about what answered them.
    log.warning("LLM_PROVIDER=%s but %s is not set; falling back to the deterministic test provider "
                "(simulated, not AI). Set %s to enable live LLM answers.", provider, env_var, env_var)
    return DeterministicProvider()


def build_provider(s: Settings) -> LLMProvider:
    if s.llm_provider == "gemini":
        from app.llm.gemini import GeminiProvider
        if not s.gemini_api_key:
            return _missing_key("gemini", "GEMINI_API_KEY")
        return GeminiProvider(s.gemini_api_key.get_secret_value(), s.gemini_model,
                              fallback_models=s.gemini_fallback_models, timeout_seconds=s.llm_timeout_seconds,
                              max_retries=s.llm_max_retries, step_budget_seconds=s.llm_step_budget_seconds,
                              first_chunk_timeout_seconds=s.llm_first_chunk_timeout_seconds,
                              state_path=s.provider_state_file)
    if s.llm_provider == "groq":
        from app.llm.groq import GroqProvider
        if not s.groq_api_key:
            return _missing_key("groq", "GROQ_API_KEY")
        return GroqProvider(s.groq_api_key.get_secret_value(), s.groq_model, timeout_seconds=s.llm_timeout_seconds,
                            max_retries=s.llm_max_retries)
    return DeterministicProvider()
