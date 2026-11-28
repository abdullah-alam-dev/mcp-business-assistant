from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMProvider
from app.llm.deterministic import DeterministicProvider


def build_provider(s: Settings) -> LLMProvider:
    if s.llm_provider == "gemini":
        from app.llm.gemini import GeminiProvider
        if not s.gemini_api_key:
            raise RuntimeError("LLM_PROVIDER=gemini but GEMINI_API_KEY is not set")
        return GeminiProvider(s.gemini_api_key.get_secret_value(), s.gemini_model,
                              fallback_models=s.gemini_fallback_models, timeout_seconds=s.llm_timeout_seconds,
                              max_retries=s.llm_max_retries, step_budget_seconds=s.llm_step_budget_seconds,
                              first_chunk_timeout_seconds=s.llm_first_chunk_timeout_seconds,
                              state_path=s.provider_state_file)
    if s.llm_provider == "groq":
        from app.llm.groq import GroqProvider
        if not s.groq_api_key:
            raise RuntimeError("LLM_PROVIDER=groq but GROQ_API_KEY is not set")
        return GroqProvider(s.groq_api_key.get_secret_value(), s.groq_model, timeout_seconds=s.llm_timeout_seconds,
                            max_retries=s.llm_max_retries)
    return DeterministicProvider()
