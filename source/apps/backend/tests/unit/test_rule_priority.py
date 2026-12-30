"""Which rule wins, and when no rule may win.

These are the questions a tenant will eventually argue about, so the answers are
pinned here rather than left to whatever the sort happened to do. All pure - no
database, no session, no fixtures beyond a rule builder.
"""

from __future__ import annotations

import uuid

import pytest

from mailflow.modules.automation import rules as rule_engine
from mailflow.modules.automation.models import AutomationRule, RuleAction, RuleStatus

CUSTOMER_A = uuid.uuid4()
CUSTOMER_B = uuid.uuid4()


def make_rule(**overrides: object) -> AutomationRule:
    rule = AutomationRule(
        name=overrides.pop("name", "Regel"),  # type: ignore[arg-type]
        status=overrides.pop("status", RuleStatus.active),  # type: ignore[arg-type]
        action=overrides.pop("action", RuleAction.assign),  # type: ignore[arg-type]
        priority=overrides.pop("priority", 100),  # type: ignore[arg-type]
        version=overrides.pop("version", 1),  # type: ignore[arg-type]
        target_customer_id=overrides.pop("target_customer_id", CUSTOMER_A),  # type: ignore[arg-type]
    )
    rule.id = uuid.uuid4()
    rule.match_document_types = []
    for key, value in overrides.items():
        setattr(rule, key, value)
    return rule


def facts(**overrides: object) -> rule_engine.DocumentFacts:
    base: dict[str, object] = {
        "sender_address": "rechnung@lieferant.example",
        "sender_domain": "lieferant.example",
        "subject": "Rechnung Mai",
        "document_type": "invoice",
        "issuer_vat_id": "ATU12345678",
    }
    base.update(overrides)
    return rule_engine.DocumentFacts(**base)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Specificity
# --------------------------------------------------------------------------- #
def test_a_vat_id_is_narrower_than_a_domain() -> None:
    narrow = make_rule(match_issuer_vat_id="ATU12345678")
    broad = make_rule(match_sender_domain="lieferant.example")
    assert rule_engine.specificity(narrow) > rule_engine.specificity(broad)


def test_two_conditions_are_narrower_than_one() -> None:
    two = make_rule(
        match_sender_domain="lieferant.example", match_subject_contains="Rechnung"
    )
    one = make_rule(match_sender_domain="lieferant.example")
    assert rule_engine.specificity(two) > rule_engine.specificity(one)


def test_the_more_specific_rule_wins_at_equal_priority() -> None:
    """The heuristic that governs in practice - every rule defaults to 100."""
    specific = make_rule(name="Zzz spezifisch", match_sender_address="rechnung@lieferant.example")
    general = make_rule(name="Aaa allgemein", match_sender_domain="lieferant.example")
    outcome = rule_engine.resolve([general, specific], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)
    # Named to lose alphabetically, so this cannot pass by accident.
    assert outcome.rule_name == "Zzz spezifisch"


def test_specificity_beats_a_priority_number() -> None:
    """The correction that defines this stage.

    A broad rule pushed to the front of the queue must not swallow the narrow
    exceptions written around it. Whoever set priority 10 on a domain rule was
    ordering it against other domain rules, not asking it to outrank a rule
    naming one specific address.
    """
    specific = make_rule(
        name="spezifisch", priority=100, match_sender_address="rechnung@lieferant.example"
    )
    general = make_rule(name="vorgereiht", priority=10, match_sender_domain="lieferant.example")
    outcome = rule_engine.resolve([specific, general], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)
    assert outcome.rule_name == "spezifisch"


def test_priority_decides_between_equally_specific_rules() -> None:
    """Where the administrator's number does govern - and agrees, so no conflict."""
    first = make_rule(name="Zweite", priority=10, match_sender_domain="lieferant.example")
    second = make_rule(name="Erste", priority=90, match_sender_domain="lieferant.example")
    outcome = rule_engine.resolve([second, first], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)
    # Named against the alphabet so a name-based tie-break cannot pass this.
    assert outcome.rule_name == "Zweite"


def test_a_lower_priority_number_runs_first() -> None:
    """Pins the direction of the scale, which is public API semantics."""
    low = make_rule(name="A", priority=5, match_sender_domain="lieferant.example")
    high = make_rule(name="B", priority=500, match_sender_domain="lieferant.example")
    assert rule_engine.rank(low) < rule_engine.rank(high)


# --------------------------------------------------------------------------- #
# Inert rules
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "status", [RuleStatus.draft, RuleStatus.disabled, RuleStatus.paused_for_review]
)
def test_a_rule_that_is_not_active_never_matches(status: RuleStatus) -> None:
    rule = make_rule(status=status, match_sender_domain="lieferant.example")
    assert rule_engine.evaluate_rule(rule, facts()) is None
    assert rule_engine.resolve([rule], facts()) is None


def test_a_draft_does_not_beat_an_active_rule() -> None:
    """A draft is not merely lower ranked - it is not in the running at all."""
    draft = make_rule(
        name="Entwurf",
        status=RuleStatus.draft,
        priority=1,
        match_issuer_vat_id="ATU12345678",
        target_customer_id=CUSTOMER_B,
    )
    active = make_rule(name="Aktiv", match_sender_domain="lieferant.example")
    outcome = rule_engine.resolve([draft, active], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)
    assert outcome.rule_name == "Aktiv"


def test_a_rule_outside_its_document_type_does_not_apply() -> None:
    rule = make_rule(
        match_sender_domain="lieferant.example", match_document_types=["credit_note"]
    )
    assert rule_engine.resolve([rule], facts(document_type="invoice")) is None


# --------------------------------------------------------------------------- #
# Conflicts
# --------------------------------------------------------------------------- #
def test_equally_ranked_rules_that_disagree_produce_a_conflict() -> None:
    """The case the phase exists for: no winner is picked."""
    one = make_rule(
        name="Alpha", match_sender_domain="lieferant.example", target_customer_id=CUSTOMER_A
    )
    two = make_rule(
        name="Beta", match_sender_domain="lieferant.example", target_customer_id=CUSTOMER_B
    )
    outcome = rule_engine.resolve([one, two], facts())
    assert isinstance(outcome, rule_engine.RuleConflict)
    assert outcome.rule_names == ["Alpha", "Beta"]
    assert "Regelkonflikt" in outcome.reason


def test_equally_ranked_rules_that_agree_are_not_a_conflict() -> None:
    """Same target, different wording - nothing to decide, so it just applies."""
    one = make_rule(name="Alpha", match_sender_domain="lieferant.example")
    two = make_rule(name="Beta", match_sender_address="rechnung@lieferant.example")
    two.priority = 100
    outcome = rule_engine.resolve([one, two], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)


def test_a_conflict_is_not_an_assignment() -> None:
    """`first_match` must never turn a conflict into an arbitrary pick."""
    one = make_rule(
        name="Alpha", match_sender_domain="lieferant.example", target_customer_id=CUSTOMER_A
    )
    two = make_rule(
        name="Beta", match_sender_domain="lieferant.example", target_customer_id=CUSTOMER_B
    )
    assert rule_engine.first_match([one, two], facts()) is None


def test_a_more_specific_rule_settles_what_would_otherwise_be_a_conflict() -> None:
    one = make_rule(
        name="Alpha", match_sender_domain="lieferant.example", target_customer_id=CUSTOMER_A
    )
    two = make_rule(
        name="Beta",
        match_issuer_vat_id="ATU12345678",
        target_customer_id=CUSTOMER_B,
    )
    outcome = rule_engine.resolve([one, two], facts())
    assert isinstance(outcome, rule_engine.RuleMatch)
    assert outcome.rule_name == "Beta"


def test_the_ranking_is_stable_regardless_of_input_order() -> None:
    rules = [
        make_rule(name="A", priority=50, match_sender_domain="lieferant.example"),
        make_rule(name="B", priority=10, match_subject_contains="Rechnung"),
        make_rule(name="C", priority=90, match_issuer_vat_id="ATU12345678"),
    ]
    names = set()
    for order in ([0, 1, 2], [2, 1, 0], [1, 2, 0]):
        outcome = rule_engine.resolve([rules[index] for index in order], facts())
        assert isinstance(outcome, rule_engine.RuleMatch)
        names.add(outcome.rule_name)
    # C names a VAT id - the narrowest condition present - and wins despite
    # having the worst priority number of the three.
    assert names == {"C"}


def test_a_priority_number_cannot_settle_a_business_conflict() -> None:
    """Equal specificity, equal priority, different customers: no winner.

    Asserted separately from the name case because a reader could reasonably
    assume the numbers break the tie. They do not - they are what makes the two
    rules equal in the first place.
    """
    one = make_rule(
        name="Alpha",
        priority=50,
        match_sender_domain="lieferant.example",
        target_customer_id=CUSTOMER_A,
    )
    two = make_rule(
        name="Beta",
        priority=50,
        match_sender_domain="lieferant.example",
        target_customer_id=CUSTOMER_B,
    )
    assert isinstance(rule_engine.resolve([one, two], facts()), rule_engine.RuleConflict)


def test_a_name_never_settles_a_business_conflict() -> None:
    """Renaming a rule must not change which customer a document is assigned to."""
    for first_name, second_name in (("Alpha", "Beta"), ("Zeta", "Beta")):
        one = make_rule(
            name=first_name,
            match_sender_domain="lieferant.example",
            target_customer_id=CUSTOMER_A,
        )
        two = make_rule(
            name=second_name,
            match_sender_domain="lieferant.example",
            target_customer_id=CUSTOMER_B,
        )
        assert isinstance(
            rule_engine.resolve([one, two], facts()), rule_engine.RuleConflict
        )


def test_neither_name_nor_description_changes_specificity() -> None:
    plain = make_rule(match_sender_domain="lieferant.example")
    verbose = make_rule(
        name="Eine sehr ausführlich benannte Regel",
        description="Mit einer langen Beschreibung",
        reason="Und einer Begründung",
        match_sender_domain="lieferant.example",
    )
    assert rule_engine.specificity(plain) == rule_engine.specificity(verbose)


def test_an_empty_condition_does_not_count_as_specific() -> None:
    """A blank string is not a condition, and must not buy rank."""
    blank = make_rule(match_sender_domain="lieferant.example", match_subject_contains="")
    single = make_rule(match_sender_domain="lieferant.example")
    assert rule_engine.specificity(blank) == rule_engine.specificity(single)


# --------------------------------------------------------------------------- #
# The conflict reaches the gates
# --------------------------------------------------------------------------- #
def test_a_conflict_blocks_the_decision() -> None:
    from mailflow.modules.automation import decisions
    from mailflow.modules.automation.models import AutomationMode, DecisionState

    def snapshot(**overrides: object) -> decisions.DecisionSnapshot:
        base: dict[str, object] = {
            "mode": AutomationMode.assisted,
            "automatic_confirmed": False,
            "auto_archive_enabled": False,
            "require_project": False,
            "min_confidence": 0.75,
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
            "invoice_date": None,
            "due_date": None,
            "currency": "EUR",
            "net_amount": None,
            "tax_amount": None,
            "gross_amount": None,
        }
        base.update(overrides)
        return decisions.DecisionSnapshot(**base)  # type: ignore[arg-type]

    conflicted = decisions.evaluate(snapshot(rule_conflict=("Alpha", "Beta")))
    assert conflicted.state is not DecisionState.ready_for_quick_approval
    assert any("Regeln" in reason for reason in conflicted.blocking_reasons)

    # And the conflict is part of what the fingerprint covers, so resolving it
    # invalidates a decision that was recorded while it existed.
    assert snapshot(rule_conflict=("Alpha", "Beta")).fingerprint() != snapshot().fingerprint()
