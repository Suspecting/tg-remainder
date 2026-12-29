"""Explicit domain exceptions mapped cleanly by Web and Telegram layers."""

from __future__ import annotations


class DomainError(Exception):
    """Base error for domain and service failures."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(DomainError):
    """Requested entity does not exist."""


class ValidationDomainError(DomainError):
    """Input failed business validation."""


class ConflictError(DomainError):
    """Optimistic concurrency lock mismatch or conflicting state transition."""


class ReversalNotAllowedError(ConflictError):
    """Payment cannot be safely reversed (e.g., superseded by a newer extension)."""
