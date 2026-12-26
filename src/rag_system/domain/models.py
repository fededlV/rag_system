"""Core domain types shared across phases.

This package never imports third-party SDKs.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """User roles for role-based retrieval."""

    VIEWER = "viewer"
    SALES = "sales"
    HR = "hr"
    ADMIN = "admin"
