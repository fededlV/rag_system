"""The role filter, the only translation from a role to a Qdrant filter (S5.1)."""

from typing import Any

import pytest

from rag_system.domain.models import Role
from rag_system.security.rbac import allowed_levels, role_filter

# The literal matrix of the spec (A5). It is never imported from application code.
MATRIX = {
    "viewer": {"public"},
    "sales": {"public", "sales"},
    "hr": {"public", "hr_confidential"},
    "admin": {"public", "sales", "hr_confidential"},
}


def test_the_matrix_covers_every_role() -> None:
    assert set(MATRIX) == {role.value for role in Role}


@pytest.mark.parametrize("role", Role)
def test_role_requires_one_of_its_access_levels(role: Role) -> None:
    content = role_filter(role).model_dump(exclude_none=True)

    # The exact structure: another condition, or a `should`, could widen the filter.
    [condition] = content.pop("must")
    assert content == {}
    assert condition.pop("key") == "access_level"
    levels = condition.pop("match")["any"]
    assert condition == {}
    assert set(levels) == MATRIX[role.value]
    assert len(levels) == len(set(levels))


@pytest.mark.parametrize("value", ["admin", "viewer", "", None, 1, ["admin"], Role])
def test_value_that_is_not_a_role_is_rejected(value: Any) -> None:
    with pytest.raises(TypeError):
        role_filter(value)


def test_filters_are_independent() -> None:
    role_filter(Role.VIEWER).must = None

    assert role_filter(Role.VIEWER).must is not None


@pytest.mark.parametrize("role", Role)
def test_allowed_levels_matches_the_literal_matrix(role: Role) -> None:
    levels = allowed_levels(role)
    assert isinstance(levels, frozenset)
    assert {level.value for level in levels} == MATRIX[role.value]


@pytest.mark.parametrize("value", ["admin", None, 1])
def test_allowed_levels_rejects_non_role(value: Any) -> None:
    with pytest.raises(TypeError):
        allowed_levels(value)
