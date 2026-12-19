#!/usr/bin/env python3
"""Lifecycle and authorization service for IT change requests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from local_handlers.auth_decorators import DEFAULT_ROLES
from storage.change_records import utc_timestamp
from storage.changes_store import ChangeManagementStore

def _normalize_actor_id(actor_id: Any) -> str:
    """Return a case-folded actor id, or an empty string for missing ids."""
    if not isinstance(actor_id, str):
        return ""
    return actor_id.strip().casefold()


def _same_actor(first_id: Any, second_id: Any) -> bool:
    """Return whether two actor ids match case-insensitively.

    Missing or empty ids never match, even each other.
    """
    normalized_first = _normalize_actor_id(first_id)
    return bool(normalized_first) and normalized_first == _normalize_actor_id(
        second_id
    )


ALLOWED_CHANGE_STATUSES = {
    "draft",
    "submitted",
    "in_review",
    "needs_changes",
    "approved",
    "rejected",
    "scheduled",
    "implementing",
    "implemented",
    "rolled_back",
    "closed",
    "cancelled",
}

ALLOWED_TRANSITIONS = {
    "submit": {"draft"},
    "begin_review": {"submitted"},
    "request_changes": {"in_review"},
    "reject": {"in_review"},
    "resubmit": {"submitted", "needs_changes"},
    "schedule": {"approved"},
    "start_implementation": {"scheduled"},
    "complete_implementation": {"implementing"},
    "rollback": {"implementing"},
    "close": {"implemented", "rolled_back"},
    "cancel": {
        "draft",
        "submitted",
        "in_review",
        "needs_changes",
        "approved",
        "scheduled",
    },
}

ACTION_TARGET_STATUS = {
    "submit": "submitted",
    "begin_review": "in_review",
    "request_changes": "needs_changes",
    "reject": "rejected",
    "resubmit": "submitted",
    "schedule": "scheduled",
    "start_implementation": "implementing",
    "complete_implementation": "implemented",
    "rollback": "rolled_back",
    "close": "closed",
    "cancel": "cancelled",
}

MATERIAL_CHANGE_FIELDS = {
    "change_short_description",
    "change_description",
    "change_urgency",
    "business_impact",
    "technical_impact",
    "implement_plan",
    "test_accept_plan",
    "rollback_plan",
    "communication_plan",
    "escalation_plan",
    "planned_start_timestamp",
    "planned_end_timestamp",
    "change_risk",
    "impacted_service_id",
    "impacted_service_uuid",
    "is_emergency",
}

EDITABLE_STATUSES = {"draft", "needs_changes"}
POLICY_ACTIONS = set(ALLOWED_TRANSITIONS).union({"edit"})


class ChangeWorkflowError(Exception):
    """Base exception for rejected change workflow operations."""


class ChangeNotFoundError(ChangeWorkflowError):
    """Raised when a change number does not exist."""


class ChangeAuthorizationError(ChangeWorkflowError):
    """Raised when an actor cannot perform a workflow operation."""


class ChangeTransitionError(ChangeWorkflowError):
    """Raised when a lifecycle transition is not currently permitted."""


class ChangePolicyError(ChangeWorkflowError):
    """Raised when change authorization policy is invalid or stale."""


@dataclass(frozen=True)
class ChangeActor:
    """Authenticated actor context used for authorization and auditing."""

    actor_id: str
    roles: tuple[str, ...]

    @classmethod
    def create(cls, actor_id: str, roles: list[str]) -> "ChangeActor":
        """Create a validated actor context."""
        cleaned_id = actor_id.strip() if isinstance(actor_id, str) else ""
        if not cleaned_id:
            raise ChangeAuthorizationError("An authenticated actor is required.")
        if not isinstance(roles, list):
            raise ChangeAuthorizationError("Actor roles must be a list.")
        return cls(cleaned_id, tuple(roles))

    def has_any_role(self, allowed_roles: list[str]) -> bool:
        """Return whether the actor has at least one allowed role."""
        return bool(set(self.roles).intersection(allowed_roles))


class ChangeWorkflowService:
    """Enforce lifecycle, policy, approvals, and implementation gates."""

    def __init__(self, store: ChangeManagementStore) -> None:
        self.store = store

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any] | None = None,
    ) -> "ChangeWorkflowService":
        """Build a workflow service from application configuration."""
        return cls(ChangeManagementStore.from_config(config))

    def create_draft(
        self,
        change: dict[str, Any],
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Persist a new draft and record its creation."""
        self._require_audit_integrity()
        self._require_action_role("edit", actor, self._load_policy())
        replacement = dict(change)
        replacement["requestor_id"] = actor.actor_id
        replacement["change_status"] = "draft"
        replacement.setdefault("material_revision", 0)
        replacement.setdefault("approval_policy_version", "1")
        if self.store.changes.get_by_change_number(
            replacement.get("change_number", "")
        ):
            raise ChangeWorkflowError("Change number already exists.")
        self.store.changes.append(replacement)
        self._append_audit(
            replacement["change_number"],
            actor,
            "created",
            after={"status": "draft"},
            reason="Change draft created.",
        )
        persisted = self.store.changes.get_by_change_number(
            replacement["change_number"]
        )
        if persisted is None:
            raise ChangeWorkflowError("Created change could not be reloaded.")
        return persisted

    def available_actions(
        self,
        change: dict[str, Any],
        actor: ChangeActor,
    ) -> set[str]:
        """Return workflow actions currently available to an actor."""
        status = change.get("change_status")
        policy = self._load_policy()
        available = set()
        for action, allowed_statuses in ALLOWED_TRANSITIONS.items():
            if status not in allowed_statuses:
                continue
            if action in {"submit", "resubmit"}:
                allowed_policy = policy
            elif (
                str(change.get("approval_policy_version"))
                != str(policy["policy_version"])
            ):
                continue
            else:
                allowed_policy = policy
            if actor.has_any_role(
                allowed_policy["transition_roles"].get(action, [])
            ):
                available.add(action.replace("_", "-"))

        if (
            status == "in_review"
            and str(change.get("approval_policy_version"))
            == str(policy["policy_version"])
        ):
            rules = self._matching_rules(change, policy)
            can_approve = any(
                actor.has_any_role(rule["allowed_roles"]) for rule in rules
            )
            is_self = (
                not policy["self_approval_allowed"]
                and _same_actor(actor.actor_id, change.get("requestor_id"))
            )
            already_approved = self._current_approvals(
                change,
                policy["policy_version"],
            )
            duplicate = any(
                _same_actor(approval.get("approver_id"), actor.actor_id)
                and approval.get("decision") == "approved"
                for approval in already_approved
            )
            if can_approve and not is_self and not duplicate:
                available.add("approve")
            if (
                change.get("is_emergency")
                and actor.has_any_role(policy["emergency_approval_roles"])
                and not is_self
            ):
                available.add("authorize-emergency")

        if status in EDITABLE_STATUSES and actor.has_any_role(
            policy["transition_roles"].get("edit", [])
        ):
            is_requestor = _same_actor(actor.actor_id, change.get("requestor_id"))
            if is_requestor or actor.has_any_role(["manager", "admin"]):
                available.add("edit")

        if "schedule" in available and not self.approvals_complete(
            change,
            policy,
        ):
            available.discard("schedule")
        if "start-implementation" in available:
            implementation_owner = change.get("implementor_id")
            is_owner = _same_actor(actor.actor_id, implementation_owner)
            is_elevated = actor.has_any_role(["manager", "admin"])
            if not is_owner and not is_elevated:
                available.discard("start-implementation")
            if not self.approvals_complete(change, policy):
                available.discard("start-implementation")
        implementation_actions = {
            "complete-implementation",
            "rollback",
        }
        if available.intersection(implementation_actions):
            if not self.approvals_complete(change, policy):
                available.difference_update(implementation_actions)
                return available
            implementation_owner = change.get("implementor_id")
            owns_implementation = _same_actor(
                actor.actor_id,
                implementation_owner,
            )
            if not owns_implementation and not actor.has_any_role(
                ["manager", "admin"]
            ):
                available.difference_update(implementation_actions)
        return available

    def submit(self, change_number: str, actor: ChangeActor) -> dict[str, Any]:
        """Submit a draft change and snapshot the active policy version."""
        self._require_submission_content(self._get_change(change_number))
        policy = self._load_policy()
        return self._transition(
            change_number,
            "submit",
            actor,
            reason="Change submitted for review.",
            updates={"approval_policy_version": policy["policy_version"]},
        )

    def resubmit(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Return a revised change to review."""
        self._require_submission_content(self._get_change(change_number))
        policy = self._load_policy()
        return self._transition(
            change_number,
            "resubmit",
            actor,
            reason="Revised change submitted for review.",
            updates={"approval_policy_version": policy["policy_version"]},
        )

    def begin_review(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Move a submitted change into peer review."""
        return self._transition(change_number, "begin_review", actor)

    def request_changes(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str,
    ) -> dict[str, Any]:
        """Return a reviewed change for revision."""
        self._require_reason(reason, "requesting changes")
        return self._transition(
            change_number,
            "request_changes",
            actor,
            reason=reason,
        )

    def reject(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str,
    ) -> dict[str, Any]:
        """Reject a change during review."""
        self._require_reason(reason, "rejecting a change")
        change = self._transition(
            change_number,
            "reject",
            actor,
            reason=reason,
        )
        self.store.approvals.append(
            change_number,
            actor.actor_id,
            "rejected",
            approver_roles=list(actor.roles),
            reason=reason,
            policy_version=change["approval_policy_version"],
            material_revision=change["material_revision"],
        )
        return change

    def approve(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str = "",
    ) -> dict[str, Any]:
        """Record one approval and complete approval when policy is met."""
        self._require_audit_integrity()
        change = self._get_change(change_number)
        policy = self._load_policy_for_change(change)
        self._require_status(change, {"in_review"})
        requirements = self._matching_rules(change, policy)
        if not any(actor.has_any_role(rule["allowed_roles"]) for rule in requirements):
            raise ChangeAuthorizationError(
                "Actor does not hold an allowed approval role."
            )
        self._enforce_self_approval_policy(change, actor, policy)
        self._ensure_no_duplicate_approval(
            change,
            actor.actor_id,
            policy["policy_version"],
        )

        approval = self.store.approvals.append(
            change_number,
            actor.actor_id,
            "approved",
            approver_roles=list(actor.roles),
            reason=reason,
            policy_version=policy["policy_version"],
            material_revision=change["material_revision"],
        )
        self._append_audit(
            change_number,
            actor,
            "approval_recorded",
            after={"approval_id": approval["approval_id"]},
            reason=reason,
        )
        if self.approvals_complete(change, policy):
            return self._set_status(
                change,
                "approved",
                actor,
                "Required approvals completed.",
            )
        return change

    def authorize_emergency(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str,
    ) -> dict[str, Any]:
        """Authorize an emergency change through a distinct approval path."""
        self._require_reason(reason, "emergency authorization")
        self._require_audit_integrity()
        change = self._get_change(change_number)
        policy = self._load_policy_for_change(change)
        self._require_status(change, {"in_review"})
        if not change.get("is_emergency"):
            raise ChangeTransitionError("Change is not marked as emergency.")
        if not actor.has_any_role(policy["emergency_approval_roles"]):
            raise ChangeAuthorizationError(
                "Actor cannot authorize emergency changes."
            )
        self._enforce_self_approval_policy(change, actor, policy)
        self.store.approvals.append(
            change_number,
            actor.actor_id,
            "emergency_approved",
            approver_roles=list(actor.roles),
            reason=reason,
            policy_version=policy["policy_version"],
            material_revision=change["material_revision"],
            is_emergency=True,
        )
        self._append_audit(
            change_number,
            actor,
            "emergency_authorized",
            reason=reason,
        )
        return self._set_status(
            change,
            "approved",
            actor,
            "Emergency authorization granted.",
        )

    def schedule(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Schedule a fully approved change."""
        change = self._get_change(change_number)
        self._require_status(change, ALLOWED_TRANSITIONS["schedule"])
        self._require_approval_satisfied(change)
        return self._transition(
            change_number,
            "schedule",
            actor,
            reason="Approved change scheduled.",
        )

    def start_implementation(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Start implementation only after approval and authorization."""
        change = self._get_change(change_number)
        self._require_approval_satisfied(change)
        implementor_id = change.get("implementor_id")
        elevated_roles = {"manager", "admin"}
        if not implementor_id and not actor.has_any_role(["manager", "admin"]):
            raise ChangeAuthorizationError(
                "An implementor must be assigned before implementation starts."
            )
        if implementor_id and not _same_actor(actor.actor_id, implementor_id):
            if not set(actor.roles).intersection(elevated_roles):
                raise ChangeAuthorizationError(
                    "Only the assigned implementor or an elevated actor "
                    "may start implementation."
                )
        return self._transition(
            change_number,
            "start_implementation",
            actor,
            reason="Implementation started.",
        )

    def complete_implementation(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> dict[str, Any]:
        """Record successful implementation."""
        change = self._get_change(change_number)
        self._require_status(
            change,
            ALLOWED_TRANSITIONS["complete_implementation"],
        )
        self._require_approval_satisfied(change)
        self._require_implementor_authorization(change_number, actor)
        return self._transition(
            change_number,
            "complete_implementation",
            actor,
            reason="Implementation completed.",
        )

    def rollback(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str,
    ) -> dict[str, Any]:
        """Record a failed implementation and rollback."""
        self._require_reason(reason, "rolling back a change")
        change = self._get_change(change_number)
        self._require_status(change, ALLOWED_TRANSITIONS["rollback"])
        self._require_approval_satisfied(change)
        self._require_implementor_authorization(change_number, actor)
        return self._transition(
            change_number,
            "rollback",
            actor,
            reason=reason,
        )

    def close(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str = "",
    ) -> dict[str, Any]:
        """Close an implemented or rolled-back change."""
        return self._transition(
            change_number,
            "close",
            actor,
            reason=reason or "Change closed.",
        )

    def cancel(
        self,
        change_number: str,
        actor: ChangeActor,
        reason: str,
    ) -> dict[str, Any]:
        """Cancel a change before implementation starts."""
        self._require_reason(reason, "cancelling a change")
        return self._transition(
            change_number,
            "cancel",
            actor,
            reason=reason,
        )

    def edit_change(
        self,
        change_number: str,
        actor: ChangeActor,
        updates: dict[str, Any],
    ) -> dict[str, Any]:
        """Update an editable change and invalidate stale approvals on changes."""
        change = self._get_change(change_number)
        self._require_status(change, EDITABLE_STATUSES)
        self._require_action_role("edit", actor, self._load_policy())
        if not _same_actor(actor.actor_id, change.get("requestor_id")):
            if not actor.has_any_role(["manager", "admin"]):
                raise ChangeAuthorizationError(
                    "Only the requestor or an elevated actor may edit a change."
                )
        forbidden_fields = set(updates).intersection(
            {
                "change_number",
                "schema_version",
                "change_created_timestamp",
                "change_status",
                "material_revision",
                "approval_policy_version",
            }
        )
        if forbidden_fields:
            fields = ", ".join(sorted(forbidden_fields))
            raise ChangeWorkflowError(f"Protected fields cannot be edited: {fields}.")

        changed_fields = {
            field
            for field, value in updates.items()
            if change.get(field) != value
        }
        if not changed_fields:
            return change
        self._validate_edit_updates(change, updates)
        material_edit = bool(changed_fields.intersection(MATERIAL_CHANGE_FIELDS))
        replacement = dict(change)
        replacement.update(updates)
        if material_edit:
            replacement["material_revision"] = (
                int(change.get("material_revision", 0)) + 1
            )
        replacement["change_updated_timestamp"] = utc_timestamp()
        self._save_change(change_number, replacement)
        self._append_audit(
            change_number,
            actor,
            "change_updated",
            before={"changed_fields": sorted(changed_fields)},
            after={
                "material_revision": replacement["material_revision"],
                "material_edit": material_edit,
            },
        )
        return replacement

    def approvals_complete(
        self,
        change: dict[str, Any],
        policy: dict[str, Any] | None = None,
    ) -> bool:
        """Return whether current-revision approval requirements are met."""
        active_policy = policy or self._load_policy_for_change(change)
        if change.get("is_emergency"):
            return self._has_emergency_approval(change, active_policy)
        current_approvals = self._current_approvals(
            change,
            active_policy["policy_version"],
        )
        for rule in self._matching_rules(change, active_policy):
            approvers = {
                _normalize_actor_id(approval["approver_id"])
                for approval in current_approvals
                if approval.get("decision") == "approved"
                if set(approval.get("approver_roles", [])).intersection(
                    rule["allowed_roles"]
                )
            }
            if len(approvers) < rule["required_approvals"]:
                return False
        return True

    def _transition(
        self,
        change_number: str,
        action: str,
        actor: ChangeActor,
        *,
        reason: str = "",
        updates: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        change = self._get_change(change_number)
        self._require_status(change, ALLOWED_TRANSITIONS[action])
        policy = (
            self._load_policy()
            if action in {"submit", "resubmit"}
            else self._load_policy_for_change(change)
        )
        self._require_action_role(action, actor, policy)
        replacement = dict(change)
        replacement.update(updates or {})
        return self._set_status(
            replacement,
            ACTION_TARGET_STATUS[action],
            actor,
            reason,
            action=action,
            before_change=change,
        )

    def _set_status(
        self,
        change: dict[str, Any],
        target_status: str,
        actor: ChangeActor,
        reason: str,
        *,
        action: str = "status_changed",
        before_change: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        before = before_change or change
        replacement = dict(change)
        replacement["change_status"] = target_status
        replacement["change_updated_timestamp"] = utc_timestamp()
        self._save_change(change["change_number"], replacement)
        self._append_audit(
            change["change_number"],
            actor,
            action,
            before={"status": before["change_status"]},
            after={"status": target_status},
            reason=reason,
        )
        return replacement

    def _get_change(self, change_number: str) -> dict[str, Any]:
        change = self.store.changes.get_by_change_number(change_number)
        if change is None:
            raise ChangeNotFoundError(f"Change {change_number} was not found.")
        if change.get("change_status") not in ALLOWED_CHANGE_STATUSES:
            raise ChangeTransitionError(
                f"Change {change_number} has an unsupported status."
            )
        return change

    def _save_change(
        self,
        change_number: str,
        replacement: dict[str, Any],
    ) -> None:
        self._require_audit_integrity()
        updated = self.store.changes.update(
            change_number,
            lambda current: dict(replacement),
        )
        if not updated:
            raise ChangeWorkflowError(
                f"Change {change_number} could not be updated."
            )

    def _append_audit(
        self,
        change_number: str,
        actor: ChangeActor,
        action: str,
        *,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        reason: str = "",
    ) -> None:
        self._require_audit_integrity()
        self.store.audit.append(
            change_number,
            actor.actor_id,
            action,
            before=before,
            after=after,
            reason=reason,
        )

    def _require_audit_integrity(self) -> None:
        if not self.store.audit.verify_integrity():
            raise ChangeWorkflowError(
                "Change audit history is invalid; operation refused."
            )

    def _load_policy(self) -> dict[str, Any]:
        policy = self.store.policy.load()
        self._validate_policy(policy)
        return policy

    def _load_policy_for_change(
        self,
        change: dict[str, Any],
    ) -> dict[str, Any]:
        policy = self._load_policy()
        if (
            str(change.get("approval_policy_version"))
            != str(policy["policy_version"])
        ):
            raise ChangePolicyError(
                "Approval policy changed; resubmission is required."
            )
        return policy

    def _matching_rules(
        self,
        change: dict[str, Any],
        policy: dict[str, Any],
    ) -> list[dict[str, Any]]:
        risk = str(change.get("change_risk", "")).lower()
        service_id = change.get("impacted_service_id")
        matches = [
            rule
            for rule in policy["rules"]
            if rule.get("risk") in {"*", risk}
            if rule.get("service_id") in {None, service_id}
        ]
        if not matches:
            raise ChangePolicyError(
                "No approval rule matches this change risk and service."
            )
        return matches

    def _current_approvals(
        self,
        change: dict[str, Any],
        policy_version: str,
    ) -> list[dict[str, Any]]:
        return [
            approval
            for approval in self.store.approvals.for_change(
                change["change_number"]
            )
            if str(approval.get("policy_version")) == str(policy_version)
            if approval.get("material_revision")
            == change.get("material_revision")
        ]

    def _has_emergency_approval(
        self,
        change: dict[str, Any],
        policy: dict[str, Any],
    ) -> bool:
        return any(
            approval.get("decision") == "emergency_approved"
            and approval.get("is_emergency")
            for approval in self._current_approvals(
                change,
                policy["policy_version"],
            )
        )

    def _require_approval_satisfied(self, change: dict[str, Any]) -> None:
        policy = self._load_policy_for_change(change)
        if not self.approvals_complete(change, policy):
            raise ChangeAuthorizationError(
                "Required approvals are incomplete for the current change "
                "revision."
            )

    def _require_implementor_authorization(
        self,
        change_number: str,
        actor: ChangeActor,
    ) -> None:
        change = self._get_change(change_number)
        implementor_id = change.get("implementor_id")
        if (
            implementor_id
            and not _same_actor(actor.actor_id, implementor_id)
            and not actor.has_any_role(["manager", "admin"])
        ):
            raise ChangeAuthorizationError(
                "Only the assigned implementor or an elevated actor may "
                "record implementation outcome."
            )

    def _require_action_role(
        self,
        action: str,
        actor: ChangeActor,
        policy: dict[str, Any],
    ) -> None:
        allowed_roles = policy["transition_roles"].get(action)
        if not allowed_roles:
            raise ChangePolicyError(
                f"No roles authorize workflow action {action}."
            )
        if not actor.has_any_role(allowed_roles):
            raise ChangeAuthorizationError(
                f"Actor cannot perform change action {action}."
            )

    def _require_status(
        self,
        change: dict[str, Any],
        allowed_statuses: set[str],
    ) -> None:
        if change.get("change_status") not in allowed_statuses:
            raise ChangeTransitionError(
                f"Change cannot transition from {change.get('change_status')} "
                "in its current state."
            )

    def _ensure_no_duplicate_approval(
        self,
        change: dict[str, Any],
        actor_id: str,
        policy_version: str,
    ) -> None:
        duplicate = any(
            _same_actor(approval.get("approver_id"), actor_id)
            and approval.get("decision") == "approved"
            for approval in self._current_approvals(change, policy_version)
        )
        if duplicate:
            raise ChangeTransitionError(
                "Actor already approved the current change revision."
            )

    def _enforce_self_approval_policy(
        self,
        change: dict[str, Any],
        actor: ChangeActor,
        policy: dict[str, Any],
    ) -> None:
        if (
            not policy["self_approval_allowed"]
            and _same_actor(actor.actor_id, change.get("requestor_id"))
        ):
            raise ChangeAuthorizationError(
                "Requestors cannot approve their own change."
            )

    @staticmethod
    def _require_reason(reason: str, action: str) -> None:
        if not isinstance(reason, str) or not reason.strip():
            raise ChangeWorkflowError(
                f"A reason is required when {action}."
            )

    @staticmethod
    def _require_submission_content(change: dict[str, Any]) -> None:
        required_fields = (
            "change_short_description",
            "implement_plan",
            "test_accept_plan",
            "rollback_plan",
            "planned_start_timestamp",
            "planned_end_timestamp",
        )
        missing_fields = [
            field_name
            for field_name in required_fields
            if not change.get(field_name)
        ]
        if missing_fields:
            fields = ", ".join(missing_fields)
            raise ChangeWorkflowError(
                f"Change cannot be submitted; required fields are missing: "
                f"{fields}."
            )
        start_timestamp = ChangeWorkflowService._parse_schedule_timestamp(
            change["planned_start_timestamp"],
            "planned_start_timestamp",
        )
        end_timestamp = ChangeWorkflowService._parse_schedule_timestamp(
            change["planned_end_timestamp"],
            "planned_end_timestamp",
        )
        if end_timestamp <= start_timestamp:
            raise ChangeWorkflowError(
                "Planned end must be after the planned start."
            )

    @staticmethod
    def _validate_edit_updates(
        change: dict[str, Any],
        updates: dict[str, Any],
    ) -> None:
        if "change_risk" in updates:
            risk = updates["change_risk"]
            if not isinstance(risk, str) or risk.lower() not in {
                "low",
                "medium",
                "high",
            }:
                raise ChangeWorkflowError(
                    "Risk must be low, medium, or high."
                )
        if "is_emergency" in updates and not isinstance(
            updates["is_emergency"],
            bool,
        ):
            raise ChangeWorkflowError("Emergency status must be boolean.")
        timestamp_values = {
            field_name: updates[field_name]
            for field_name in (
                "planned_start_timestamp",
                "planned_end_timestamp",
            )
            if field_name in updates
        }
        for field_name, value in timestamp_values.items():
            if value is not None:
                ChangeWorkflowService._parse_schedule_timestamp(
                    value,
                    field_name,
                )
        planned_start = updates.get(
            "planned_start_timestamp",
            change.get("planned_start_timestamp"),
        )
        planned_end = updates.get(
            "planned_end_timestamp",
            change.get("planned_end_timestamp"),
        )
        if planned_start and planned_end:
            start_timestamp = ChangeWorkflowService._parse_schedule_timestamp(
                planned_start,
                "planned_start_timestamp",
            )
            end_timestamp = ChangeWorkflowService._parse_schedule_timestamp(
                planned_end,
                "planned_end_timestamp",
            )
            if end_timestamp <= start_timestamp:
                raise ChangeWorkflowError(
                    "Planned end must be after the planned start."
                )

    @staticmethod
    def _parse_schedule_timestamp(value: Any, field_name: str) -> datetime:
        if not isinstance(value, str):
            raise ChangeWorkflowError(f"{field_name} must be a timestamp.")
        try:
            return datetime.fromisoformat(value)
        except ValueError as exc:
            raise ChangeWorkflowError(
                f"{field_name} must be a valid timestamp."
            ) from exc

    @staticmethod
    def _validate_policy(policy: dict[str, Any]) -> None:
        version = policy.get("policy_version")
        if not isinstance(version, str) or not version.strip():
            raise ChangePolicyError("Policy version must be a non-empty string.")
        if not isinstance(policy.get("self_approval_allowed"), bool):
            raise ChangePolicyError("self_approval_allowed must be boolean.")
        if not isinstance(policy.get("rules"), list) or not policy["rules"]:
            raise ChangePolicyError("Policy must contain approval rules.")

        valid_roles = set(DEFAULT_ROLES)
        rule_ids: set[str] = set()
        for rule in policy["rules"]:
            ChangeWorkflowService._validate_policy_rule(
                rule,
                rule_ids,
                valid_roles,
            )
        ChangeWorkflowService._validate_role_list(
            policy.get("emergency_approval_roles"),
            "Emergency approval roles",
            valid_roles,
        )
        transitions = policy.get("transition_roles")
        if not isinstance(transitions, dict):
            raise ChangePolicyError("transition_roles must be an object.")
        for action in POLICY_ACTIONS:
            ChangeWorkflowService._validate_role_list(
                transitions.get(action),
                f"Transition roles for {action}",
                valid_roles,
            )

    @staticmethod
    def _validate_policy_rule(
        rule: Any,
        rule_ids: set[str],
        valid_roles: set[str],
    ) -> None:
        if not isinstance(rule, dict):
            raise ChangePolicyError("Approval rules must be objects.")
        rule_id = rule.get("rule_id")
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise ChangePolicyError("Every approval rule needs an id.")
        if rule_id in rule_ids:
            raise ChangePolicyError(f"Duplicate approval rule id {rule_id}.")
        rule_ids.add(rule_id)

        required = rule.get("required_approvals")
        if isinstance(required, bool) or not isinstance(required, int):
            raise ChangePolicyError(
                f"Approval count for {rule_id} must be an integer."
            )
        if required < 1:
            raise ChangePolicyError(
                f"Approval count for {rule_id} must be at least one."
            )
        ChangeWorkflowService._validate_role_list(
            rule.get("allowed_roles"),
            f"Allowed roles for {rule_id}",
            valid_roles,
        )
        if rule.get("risk") not in {"low", "medium", "high", "*"}:
            raise ChangePolicyError(
                f"Risk selector for {rule_id} is invalid."
            )
        service_id = rule.get("service_id")
        if service_id is not None and not isinstance(service_id, str):
            raise ChangePolicyError(
                f"Service selector for {rule_id} is invalid."
            )

    @staticmethod
    def _validate_role_list(
        roles: Any,
        description: str,
        valid_roles: set[str],
    ) -> None:
        if (
            not isinstance(roles, list)
            or not roles
            or any(not isinstance(role, str) for role in roles)
            or any(role not in valid_roles for role in roles)
        ):
            raise ChangePolicyError(f"{description} are invalid.")
