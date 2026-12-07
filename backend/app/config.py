"""Application configuration loaded from environment variables / .env.

Secrets are only ever read from the environment; nothing secret is hardcoded.

Key separation (F-M6)
---------------------
A single master secret (``APP_SECRET_KEY``) is expanded with HMAC-based key
derivation into independent purpose keys. Only the *identity* key and the *MCP
audit* key are handed to the MCP subprocess; the approval-signing key, the API
audit key and the master secret never leave the API process.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


def derive_key(master: str, purpose: str) -> str:
    """HKDF-style one-step derivation: HMAC-SHA256(master, purpose). Not invertible."""
    return hmac.new(master.encode(), f"biz-assistant/{purpose}/v1".encode(), hashlib.sha256).hexdigest()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Storage -----------------------------------------------------------
    database_path: Path = Field(default=BACKEND_DIR / "data" / "business.db")
    # Append-only file outside the database where audit head hashes are anchored.
    audit_anchor_path: Path | None = None
    # Optional second, independent anchor destination (e.g. a mounted WORM/remote volume).
    audit_anchor_mirror_path: Path | None = None
    # Unanchored audit entries older than this are treated as anchor truncation / stalled anchoring.
    audit_anchor_max_lag_seconds: int = 180

    # --- Deployment mode ---------------------------------------------------
    # demo_mode seeds documented demo users + synthetic data and shows demo logins in the UI.
    # Secure default: OFF. Production requires BOOTSTRAP_ADMIN_PASSWORD instead.
    demo_mode: bool = False
    bootstrap_admin_password: SecretStr | None = None
    seed_sample_data: bool = True

    # --- Security ----------------------------------------------------------
    app_secret_key: SecretStr = Field(default_factory=lambda: SecretStr(secrets.token_urlsafe(48)))
    session_ttl_minutes: int = 8 * 60
    session_idle_minutes: int = 30
    max_sessions_per_user: int = 5
    cookie_secure: bool = False          # set true behind HTTPS
    approval_ttl_minutes: int = 30
    identity_assertion_ttl_seconds: int = 30
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    login_rate_limit_per_minute: int = 10       # per IP + username
    login_ip_rate_limit_per_minute: int = 30    # per IP, all usernames (anti-spraying)
    account_lockout_threshold: int = 5
    account_lockout_minutes: int = 15
    chat_rate_limit_per_minute: int = 20

    # --- Approval policy ---------------------------------------------------
    # Operations that need a second, different approver (separation of duties).
    require_second_approver_for: list[str] = ["bulk_update", "delete", "workflow"]
    max_proposals_per_turn: int = 3
    max_pending_approvals_per_user: int = 20

    # --- AI provider -------------------------------------------------------
    llm_provider: Literal["gemini", "groq", "deterministic"] = "deterministic"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.8-flash"
    # Same chain as .env.example, so env-only deployments (Docker, HF Spaces) are not left without a fallback
    # when the primary model is overloaded.
    gemini_fallback_models: list[str] = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    groq_api_key: SecretStr | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 3
    # Hard cap on wall-clock time a single model step may spend across retries + fallbacks.
    llm_step_budget_seconds: float = 30.0
    # Time allowed until the first streamed chunk of an attempt arrives.
    llm_first_chunk_timeout_seconds: float = 15.0
    provider_state_path: Path | None = None

    # --- MCP ---------------------------------------------------------------
    mcp_pool_size: int = 2
    mcp_health_interval_seconds: float = 10.0

    # --- Agent bounds ------------------------------------------------------
    agent_max_steps: int = 8
    agent_max_tool_calls: int = 16
    agent_turn_deadline_seconds: float = 120.0
    tool_timeout_seconds: float = 30.0
    max_tool_result_chars: int = 24_000

    log_level: str = "INFO"

    # ------------------------------------------------------------- derived keys
    @property
    def identity_key(self) -> str:
        return derive_key(self.app_secret_key.get_secret_value(), "mcp-identity")

    @property
    def approval_key(self) -> str:
        return derive_key(self.app_secret_key.get_secret_value(), "approval-signing")

    @property
    def audit_key_api(self) -> str:
        return derive_key(self.app_secret_key.get_secret_value(), "audit-api")

    @property
    def audit_key_mcp(self) -> str:
        return derive_key(self.app_secret_key.get_secret_value(), "audit-mcp")

    @property
    def identity_public_key(self) -> str:
        """Ed25519 public key for identity assertions - the ONLY identity material MCP processes get."""
        from app.security.ed25519 import public_hex
        return public_hex(self.identity_key)

    @property
    def anchor_signing_key(self) -> str:
        return derive_key(self.app_secret_key.get_secret_value(), "audit-anchor")

    @property
    def anchor_public_key(self) -> str:
        from app.security.ed25519 import public_hex
        return public_hex(self.anchor_signing_key)

    @property
    def anchor_path(self) -> Path:
        return self.audit_anchor_path or self.database_path.with_name(self.database_path.stem + ".audit-anchors.jsonl")

    @property
    def provider_state_file(self) -> Path:
        return self.provider_state_path or self.database_path.with_name("provider-state.json")


@lru_cache
def get_settings() -> Settings:
    return Settings()
