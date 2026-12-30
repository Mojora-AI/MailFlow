"""The pure parts of the release path.

Everything here runs without a database: the description of a corrected value,
the idempotency key, the request fingerprint, the archive key barrier, and the
handful of decision properties the release depends on. They are pinned here
because they are the pieces an integration test would exercise only by accident.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest

from mailflow.modules.audit import values
from mailflow.modules.automation import approval, decisions
from mailflow.modules.automation.models import AutomationMode, DecisionState, RuleAction
from mailflow.modules.documents.schemas import MAX_BATCH_APPROVAL
from mailflow.modules.documents.storage import LocalObjectStore, StorageError


# --------------------------------------------------------------------------- #
# What a correction may say in the audit trail
# --------------------------------------------------------------------------- #
def test_a_description_never_carries_the_value_itself() -> None:
    """Hard rule 21: no invoice value reaches the trail, not even as "before"."""
    described = values.describe_change("invoice_number", "RE-2026-0042", "RE-2026-0043")
    serialised = str(described)
    assert "RE-2026-0042" not in serialised
    assert "RE-2026-0043" not in serialised
    assert described["from"]["length"] == 12
    assert described["to"]["length"] == 12
    assert described["changed"] is True


def test_absent_and_deliberately_cleared_are_different_statements() -> None:
    """"Never recognised" and "a person emptied this" are not the same fact."""
    assert values.describe(None) == {"state": "absent"}
    assert values.describe("") == {"state": "empty"}
    assert values.describe("   ") == {"state": "empty"}
    assert values.describe("x")["state"] == "set"


def test_a_fingerprint_confirms_a_known_value_and_separates_different_ones() -> None:
    assert values.fingerprint("RE-1") == values.fingerprint("  re-1 ")
    assert values.fingerprint("RE-1") != values.fingerprint("RE-2")


def test_a_cosmetic_edit_does_not_read_as_a_change_of_substance() -> None:
    described = values.describe_change("issuer_name", "Muster GmbH", " muster gmbh")
    assert described["changed"] is False


def test_each_field_is_described_with_its_kind() -> None:
    assert values.kind_of("gross_amount") == "amount"
    assert values.kind_of("invoice_date") == "date"
    assert values.kind_of("iban") == "identifier"
    # An unknown key is described as text, the most conservative assumption.
    assert values.kind_of("erfunden") == "text"


def test_the_change_list_is_bounded_and_says_what_it_left_out() -> None:
    many = [(f"feld_{index:02d}", "alt", "neu") for index in range(30)]
    described = values.describe_changes(many)
    assert len(described["changes"]) == values.MAX_DESCRIBED_CHANGES
    assert described["changes_omitted"] == 30 - values.MAX_DESCRIBED_CHANGES
    assert described["changed_count"] == values.MAX_DESCRIBED_CHANGES


# --------------------------------------------------------------------------- #
# Idempotency
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "candidate", [None, "", "kurz", "x" * 201, "hat leerzeichen", "semi;colon"]
)
def test_an_unusable_idempotency_key_is_refused(candidate: str | None) -> None:
    from mailflow.core.errors import ValidationFailedError

    with pytest.raises(ValidationFailedError) as raised:
        approval.normalise_idempotency_key(candidate)
    assert raised.value.code == "idempotency_key_invalid"


def test_a_plain_bounded_key_is_accepted() -> None:
    assert approval.normalise_idempotency_key("  canary-a-001  ") == "canary-a-001"
    assert approval.normalise_idempotency_key(uuid.uuid4().hex)


def test_the_request_fingerprint_ignores_order_but_not_content() -> None:
    """A retry that reorders its list is the same request; one that changes a
    version is not, and must not be answered from the stored result."""
    first, second = uuid.uuid4(), uuid.uuid4()
    ordered = approval.request_fingerprint("batch", [(first, 1), (second, 2)])
    reversed_ = approval.request_fingerprint("batch", [(second, 2), (first, 1)])
    changed = approval.request_fingerprint("batch", [(first, 1), (second, 3)])
    other_scope = approval.request_fingerprint("single", [(first, 1), (second, 2)])

    assert ordered == reversed_
    assert ordered != changed
    assert ordered != other_scope


def test_the_schema_and_the_service_agree_on_the_batch_limit() -> None:
    """A schema that accepted more than the service does would be a lie."""
    assert MAX_BATCH_APPROVAL == approval.MAX_BATCH_SIZE


# --------------------------------------------------------------------------- #
# The archive key barrier
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "key",
    [
        "../ausserhalb.pdf",
        "kunde/../../ausserhalb.pdf",
        "/absolut/pfad.pdf",
        "kunde\\projekt\\datei.pdf",
        "",
    ],
)
def test_an_archive_key_can_never_leave_the_root(tmp_path, key: str) -> None:  # type: ignore[no-untyped-def]
    store = LocalObjectStore(tmp_path / "archive")
    with pytest.raises(StorageError):
        store.validate_key(key)


def test_a_normal_key_passes_the_barrier(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = LocalObjectStore(tmp_path / "archive")
    store.validate_key("mandant/kunde/projekt/2026/Rechnungen/re-1.pdf")


# --------------------------------------------------------------------------- #
# Decision properties the release leans on
# --------------------------------------------------------------------------- #
def snapshot(**overrides: object) -> decisions.DecisionSnapshot:
    base: dict[str, object] = {
        "mode": AutomationMode.assisted,
        "automatic_confirmed": False,
        "auto_archive_enabled": False,
        "require_project": False,
        "min_confidence": 0.8,
        "document_type": "invoice",
        "confidence": 0.95,
        "requires_manual_review": False,
        "extraction_ok": True,
        "analysis_error_code": None,
        "attachment_stored": True,
        "content_hash": "abc",
        "type_mismatch": False,
        "duplicate_of": None,
        "already_archived": False,
        "hash_already_archived": False,
        "invoice_number": "RE-1",
        "invoice_date": date(2026, 3, 14),
        "due_date": date(2026, 3, 28),
        "currency": "EUR",
        "net_amount": Decimal("1000.00"),
        "tax_amount": Decimal("200.00"),
        "gross_amount": Decimal("1200.00"),
        "customer_id": uuid.uuid4(),
        "today": date(2026, 8, 8),
    }
    base.update(overrides)
    return decisions.DecisionSnapshot(**base)  # type: ignore[arg-type]


def test_a_clean_document_reaches_the_release_state_in_assisted_mode() -> None:
    verdict = decisions.evaluate(snapshot(customer_confidence=0.9))
    assert verdict.state is DecisionState.ready_for_quick_approval
    assert verdict.state in approval.APPROVABLE_STATES


def test_a_confirmed_assignment_outranks_a_weak_match() -> None:
    """A person decided. The matcher's low score does not overrule that."""
    weak = snapshot(customer_confidence=0.1)
    assert decisions.evaluate(weak).state is DecisionState.ready_for_review
    confirmed = decisions.evaluate(snapshot(customer_confidence=0.1, human_confirmed=True))
    assert confirmed.state is DecisionState.ready_for_quick_approval


def test_a_rule_conflict_keeps_a_document_out_of_the_release_states() -> None:
    verdict = decisions.evaluate(
        snapshot(customer_confidence=0.9, rule_conflict=("Alpha", "Beta"))
    )
    assert verdict.state not in approval.APPROVABLE_STATES
    assert any("gleichrangige" in reason for reason in verdict.blocking_reasons)


def test_a_document_whose_content_is_already_archived_is_blocked() -> None:
    verdict = decisions.evaluate(
        snapshot(customer_confidence=0.9, hash_already_archived=True)
    )
    assert verdict.state not in approval.APPROVABLE_STATES


def test_a_stale_decision_may_not_be_acted_on() -> None:
    """The recorded fingerprint is the whole point of the second evaluation."""
    current = snapshot(
        customer_confidence=0.9,
        mode=AutomationMode.automatic,
        automatic_confirmed=True,
        auto_archive_enabled=True,
    )
    fresh = decisions.evaluate(current)
    assert decisions.may_auto_archive(fresh, current) is True

    stale = decisions.Decision(state=fresh.state, fingerprint="was-anderes")
    assert decisions.may_auto_archive(stale, current) is False


def test_re_evaluating_an_unchanged_document_reaches_the_same_verdict() -> None:
    """What "the re-check is idempotent" actually has to mean."""
    unchanged = snapshot(customer_confidence=0.9)
    first = decisions.evaluate(unchanged)
    second = decisions.evaluate(unchanged)
    assert first.state is second.state
    assert first.fingerprint == second.fingerprint
    assert first.blocking_reasons == second.blocking_reasons


def test_a_rule_that_forces_review_keeps_a_clean_document_out_of_release() -> None:
    verdict = decisions.evaluate(
        snapshot(customer_confidence=0.9, rule_action=RuleAction.always_review)
    )
    assert verdict.state not in approval.APPROVABLE_STATES
