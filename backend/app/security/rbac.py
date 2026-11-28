"""Role-based access control. Single source of truth for what each role may do.

Enforced server-side in BOTH the API layer and the MCP server; the UI only
mirrors these rules for display.

Separation of duties (F-M1): operations listed in ``require_second_approver_for``
(default: bulk updates, deletions, multi-step workflows) must be approved by a person
other than the requester. Managers hold ``changes:approve_peer`` so a colleague can act
as the second approver; the requester may still *reject* (withdraw) their own request.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Role = Literal["admin", "manager", "viewer"]

READ_BUSINESS = "business:read"
READ_FINANCE = "finance:read"
USE_ASSISTANT = "assistant:use"
PROPOSE_CHANGES = "changes:propose"
APPROVE_OWN = "changes:approve_own"
APPROVE_PEER = "changes:approve_peer"
APPROVE_ANY = "changes:approve_any"
DELETE_RECORDS = "records:delete"
VIEW_AUDIT = "audit:view"
VIEW_ALL_APPROVALS = "approvals:view_all"

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({READ_BUSINESS, READ_FINANCE, USE_ASSISTANT}),
    "manager": frozenset(
        {READ_BUSINESS, READ_FINANCE, USE_ASSISTANT, PROPOSE_CHANGES, APPROVE_OWN, APPROVE_PEER, VIEW_AUDIT}
    ),
    "admin": frozenset(
        {
            READ_BUSINESS, READ_FINANCE, USE_ASSISTANT, PROPOSE_CHANGES, APPROVE_OWN, APPROVE_PEER,
            APPROVE_ANY, DELETE_RECORDS, VIEW_AUDIT, VIEW_ALL_APPROVALS,
        }
    ),
}


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    full_name: str
    role: Role

    @property
    def permissions(self) -> frozenset[str]:
        return ROLE_PERMISSIONS.get(self.role, frozenset())

    def has(self, permission: str) -> bool:
        return permission in self.permissions


def can_propose(principal: Principal, operation: str) -> bool:
    if not principal.has(PROPOSE_CHANGES):
        return False
    if operation == "delete":
        return principal.has(DELETE_RECORDS)
    return True


def can_view_request(principal: Principal, requested_by: int, requires_second_approver: bool) -> bool:
    if principal.user_id == requested_by or principal.has(VIEW_ALL_APPROVALS):
        return True
    return requires_second_approver and principal.has(APPROVE_PEER)


def can_decide(principal: Principal, requested_by: int, operation: str, *, decision: str = "approve",
               requires_second_approver: bool = False, involves_delete: bool | None = None) -> bool:
    """May this human approve/reject a request?"""
    is_requester = principal.user_id == requested_by
    if decision == "reject" and is_requester:
        return True  # withdrawing your own request is always allowed
    deletes = involves_delete if involves_delete is not None else operation == "delete"
    if deletes and not principal.has(DELETE_RECORDS):
        return False
    if requires_second_approver:
        if is_requester:
            return False
        return principal.has(APPROVE_PEER) or principal.has(APPROVE_ANY)
    if principal.has(APPROVE_ANY):
        return True
    return principal.has(APPROVE_OWN) and is_requester
