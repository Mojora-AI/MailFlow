"""The counting behind a rule suggestion.

:func:`suggestions.group` is the whole of the "learning": it counts confirmed
assignments for and against a candidate. Keeping it pure is what makes the claim
"MailFlow does not guess" checkable rather than a slogan.
"""

from __future__ import annotations

import uuid

from mailflow.modules.automation.suggestions import group

SENDER = "rechnung@lieferant.example"
OTHER_SENDER = "buchhaltung@andere.example"
CUSTOMER_A = uuid.uuid4()
CUSTOMER_B = uuid.uuid4()
PROJECT = uuid.uuid4()


def row(
    sender: str = SENDER,
    customer: uuid.UUID = CUSTOMER_A,
    project: uuid.UUID | None = None,
    document_type: str = "invoice",
) -> tuple[str, uuid.UUID, uuid.UUID | None, uuid.UUID, str]:
    return (sender, customer, project, uuid.uuid4(), document_type)


def test_repeated_assignments_to_one_customer_are_one_candidate() -> None:
    observations = group([row(), row(), row()])
    assert len(observations) == 1
    assert observations[0].observation_count == 3
    assert observations[0].counter_examples == 0


def test_a_sender_billing_two_customers_disqualifies_both() -> None:
    """The ambiguity is the finding. A majority vote here would be a guess."""
    observations = group([row(customer=CUSTOMER_A)] * 1 + [row(customer=CUSTOMER_A)]
                         + [row(customer=CUSTOMER_B)])
    assert len(observations) == 2
    assert all(observation.counter_examples > 0 for observation in observations)


def test_counter_examples_are_counted_per_candidate() -> None:
    observations = group(
        [row(customer=CUSTOMER_A), row(customer=CUSTOMER_A), row(customer=CUSTOMER_B)]
    )
    by_customer = {observation.customer_id: observation for observation in observations}
    assert by_customer[CUSTOMER_A].observation_count == 2
    assert by_customer[CUSTOMER_A].counter_examples == 1
    assert by_customer[CUSTOMER_B].observation_count == 1
    assert by_customer[CUSTOMER_B].counter_examples == 2


def test_senders_do_not_contaminate_each_other() -> None:
    observations = group(
        [row(sender=SENDER, customer=CUSTOMER_A), row(sender=OTHER_SENDER, customer=CUSTOMER_B)]
    )
    assert all(observation.counter_examples == 0 for observation in observations)


def test_the_sender_is_matched_case_insensitively() -> None:
    observations = group([row(sender="Rechnung@Lieferant.Example"), row(sender=SENDER)])
    assert len(observations) == 1
    assert observations[0].observation_count == 2
    assert observations[0].sender_address == SENDER


def test_a_row_without_a_sender_is_ignored() -> None:
    """No sender means no condition to build a rule out of."""
    assert group([row(sender=""), row(sender="   ")]) == []


def test_the_document_types_seen_become_the_scope() -> None:
    observations = group(
        [row(document_type="invoice"), row(document_type="invoice"),
         row(document_type="credit_note")]
    )
    assert observations[0].document_types == {"invoice", "credit_note"}


def test_a_different_project_is_a_separate_candidate_not_a_counter_example() -> None:
    """Same customer, two projects: still one customer, so nothing contradicts."""
    observations = group([row(project=PROJECT), row(project=None)])
    assert len(observations) == 2
    assert all(observation.counter_examples == 0 for observation in observations)
