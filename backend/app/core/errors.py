"""Domain error hierarchy. Messages are safe to show to end users."""

from __future__ import annotations


class DomainError(Exception):
    """Base class: message is user-safe (no internals, no stack traces)."""

    status_code = 400
    code = "domain_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ValidationFailed(DomainError):
    code = "validation_failed"


class NotFound(DomainError):
    status_code = 404
    code = "not_found"


class PermissionDenied(DomainError):
    status_code = 403
    code = "permission_denied"


class AuthenticationFailed(DomainError):
    status_code = 401
    code = "authentication_failed"


class Conflict(DomainError):
    status_code = 409
    code = "conflict"


class ApprovalError(DomainError):
    status_code = 409
    code = "approval_error"


class RateLimited(DomainError):
    status_code = 429
    code = "rate_limited"
