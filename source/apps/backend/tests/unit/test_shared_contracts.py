"""The shared authorization vocabulary must match the backend model.

``packages/shared/contracts/roles-permissions.json`` is what the frontend types
are written against. If the backend grants a permission the contract does not
list - or the other way round - the two applications have silently drifted and
this test says exactly where.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mailflow.core.permissions import ASSIGNABLE_ROLES, Permission, Role, permissions_for

CONTRACT_PATH = (
    Path(__file__).resolve().parents[4] / "packages" / "shared" / "contracts"
    / "roles-permissions.json"
)


@pytest.fixture(scope="module")
def contract() -> dict:
    if not CONTRACT_PATH.is_file():
        pytest.fail(f"shared contract not found at {CONTRACT_PATH}")
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def test_permission_list_matches(contract: dict) -> None:
    declared = set(contract["permissions"])
    implemented = {permission.value for permission in Permission}
    assert declared == implemented, (
        f"only in contract: {sorted(declared - implemented)}; "
        f"only in backend: {sorted(implemented - declared)}"
    )


def test_role_list_matches(contract: dict) -> None:
    assert set(contract["roles"]) == {role.value for role in Role}


@pytest.mark.parametrize("role", list(Role))
def test_role_permissions_match(contract: dict, role: Role) -> None:
    declared = contract["roles"][role.value]["permissions"]
    implemented = {permission.value for permission in permissions_for(role)}
    if declared == "*":
        assert implemented == {permission.value for permission in Permission}
        return
    assert set(declared) == implemented, (
        f"{role.value}: only in contract {sorted(set(declared) - implemented)}; "
        f"only in backend {sorted(implemented - set(declared))}"
    )


def test_assignability_matches(contract: dict) -> None:
    for name, definition in contract["roles"].items():
        role = Role(name)
        assert (role in ASSIGNABLE_ROLES) == definition["assignable_via_tenant_api"], (
            f"{name}: contract and backend disagree on tenant-API assignability"
        )
