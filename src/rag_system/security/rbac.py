"""Translates a role into the filter that every search applies inside Qdrant.

This is the only place that knows what each role can read.
"""

from types import MappingProxyType

from qdrant_client import models

from rag_system.domain.models import AccessLevel, Role

ACCESS_LEVEL_KEY = "access_level"

_READABLE_LEVELS = MappingProxyType(
    {
        Role.VIEWER: (AccessLevel.PUBLIC,),
        Role.SALES: (AccessLevel.PUBLIC, AccessLevel.SALES),
        Role.HR: (AccessLevel.PUBLIC, AccessLevel.HR_CONFIDENTIAL),
        # Explicit, instead of no filter: a point without a level must match no role.
        Role.ADMIN: (AccessLevel.PUBLIC, AccessLevel.SALES, AccessLevel.HR_CONFIDENTIAL),
    }
)


def allowed_levels(role: Role) -> frozenset[AccessLevel]:
    """Return the access levels that `role` is permitted to read."""
    if not isinstance(role, Role):
        raise TypeError(f"expected a Role, not {type(role).__name__}")
    return frozenset(_READABLE_LEVELS[role])


def role_filter(role: Role) -> models.Filter:
    """Return a filter that requires one of the access levels that the role can read."""
    if not isinstance(role, Role):
        raise TypeError(f"expected a Role, not {type(role).__name__}")
    levels = [level.value for level in _READABLE_LEVELS[role]]
    return models.Filter(
        must=[models.FieldCondition(key=ACCESS_LEVEL_KEY, match=models.MatchAny(any=levels))]
    )
