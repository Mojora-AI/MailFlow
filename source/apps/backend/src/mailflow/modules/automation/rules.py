"""Rule matching.

Conditions are equality and plain substring tests over fields we already hold.
There is deliberately **no pattern language**: a regular expression accepted
through the API is a denial-of-service primitive, and the recurring cases a
tenant actually wants to automate ("everything from this sender", "this VAT id")
do not need one.

Matching is pure. It reads a snapshot and returns a verdict; it writes nothing
and reaches no database. That is what makes it testable in isolation and what
keeps the decision reproducible from the recorded inputs.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from uuid import UUID

from mailflow.modules.automation.models import AutomationRule, RuleAction, RuleStatus

#: A substring condition shorter than this matches far too much. "a" as a
#: subject condition would fire on nearly every mail.
MIN_SUBSTRING_LENGTH = 3


@dataclass(frozen=True, slots=True)
class DocumentFacts:
    """Everything a rule may look at, already normalised.

    A frozen snapshot rather than the ORM objects: matching must not be able to
    lazy-load, and the same facts can be replayed to explain a past decision.
    """

    sender_address: str | None = None
    sender_domain: str | None = None
    subject: str | None = None
    document_type: str | None = None
    issuer_name: str | None = None
    issuer_vat_id: str | None = None
    iban: str | None = None
    customer_number: str | None = None
    project_reference: str | None = None

    def fingerprint(self) -> str:
        material = "|".join(
            str(value or "")
            for value in (
                self.sender_address, self.sender_domain, self.subject,
                self.document_type, self.issuer_name, self.issuer_vat_id,
                self.iban, self.customer_number, self.project_reference,
            )
        )
        return hashlib.sha256(material.encode()).hexdigest()


@dataclass(slots=True)
class RuleMatch:
    rule_id: UUID
    rule_version: int
    rule_name: str
    action: RuleAction
    customer_id: UUID | None
    project_id: UUID | None
    #: Which conditions actually matched, for the explanation.
    matched_conditions: list[str] = field(default_factory=list)

    @property
    def reason(self) -> str:
        joined = ", ".join(self.matched_conditions) or "ohne Bedingung"
        return f"Regel „{self.rule_name}“ trifft zu ({joined})."


@dataclass(slots=True)
class RuleConflict:
    """Two rules of equal standing that want different things.

    Carried instead of a winner. Picking one would be an assignment nobody
    decided, and the whole point of the phase is that such a case reaches a
    person.
    """

    rule_names: list[str]
    customer_ids: list[UUID | None]
    project_ids: list[UUID | None]

    @property
    def reason(self) -> str:
        names = " und ".join(f"„{name}“" for name in self.rule_names)
        return (
            f"Regelkonflikt: {names} sind gleichrangig und schlagen "
            "unterschiedliche Zuordnungen vor. Bitte manuell entscheiden."
        )


#: Which conditions count as identifying a single counterparty, and how much
#: weight each carries when two rules both match.
#:
#: The ordering is a claim about the world, not a preference: a VAT id or an
#: IBAN names exactly one business, an address names one mailbox, a domain names
#: a company, and a substring names whatever happens to contain it. A rule built
#: on the narrower fact is the more deliberate rule, so it wins.
_SPECIFICITY_WEIGHTS: tuple[tuple[str, int], ...] = (
    ("match_issuer_vat_id", 64),
    ("match_iban", 64),
    ("match_customer_number", 48),
    ("match_project_reference", 48),
    ("match_sender_address", 32),
    ("match_sender_domain", 16),
    ("match_issuer_name_contains", 8),
    ("match_subject_contains", 4),
)


def specificity(rule: AutomationRule) -> int:
    """How narrowly a rule is drawn. Higher is narrower.

    Every set condition contributes, so a rule that names both a domain and a
    subject is narrower than either alone, and a rule restricted to certain
    document types is narrower than the same rule without that restriction.
    """
    score = sum(
        weight for attribute, weight in _SPECIFICITY_WEIGHTS if getattr(rule, attribute, None)
    )
    if rule.match_document_types:
        score += 2
    return score


def _normalise(value: str | None) -> str:
    return (value or "").strip().casefold()


def _identifier(value: str | None) -> str:
    return "".join(ch for ch in (value or "") if ch.isalnum()).upper()


def evaluate_rule(rule: AutomationRule, facts: DocumentFacts) -> list[str] | None:
    """Return the matched condition labels, or ``None`` when the rule does not apply.

    Every condition that is *set* must match. A rule with no condition at all
    never matches: an accidental catch-all is exactly the rule nobody intends to
    have written.
    """
    if rule.status is not RuleStatus.active:
        return None

    matched: list[str] = []
    any_condition = False

    def equality(condition: str | None, value: str | None, label: str) -> bool | None:
        nonlocal any_condition
        if not condition:
            return None
        any_condition = True
        if _normalise(condition) and _normalise(condition) == _normalise(value):
            matched.append(label)
            return True
        return False

    def identifier(condition: str | None, value: str | None, label: str) -> bool | None:
        nonlocal any_condition
        if not condition:
            return None
        any_condition = True
        if _identifier(condition) and _identifier(condition) == _identifier(value):
            matched.append(label)
            return True
        return False

    def contains(condition: str | None, value: str | None, label: str) -> bool | None:
        nonlocal any_condition
        if not condition:
            return None
        any_condition = True
        needle = _normalise(condition)
        if len(needle) < MIN_SUBSTRING_LENGTH:
            # Too short to be meaningful; treated as a non-match rather than as
            # a wildcard, so a careless rule stays inert instead of firing on
            # everything.
            return False
        if needle in _normalise(value):
            matched.append(label)
            return True
        return False

    checks = (
        equality(rule.match_sender_address, facts.sender_address, "Absenderadresse"),
        equality(rule.match_sender_domain, facts.sender_domain, "Absender-Domain"),
        identifier(rule.match_issuer_vat_id, facts.issuer_vat_id, "UID-Nummer"),
        identifier(rule.match_iban, facts.iban, "IBAN"),
        identifier(rule.match_customer_number, facts.customer_number, "Kundennummer"),
        identifier(rule.match_project_reference, facts.project_reference, "Projektreferenz"),
        contains(rule.match_subject_contains, facts.subject, "Betreff"),
        contains(rule.match_issuer_name_contains, facts.issuer_name, "Ausstellername"),
    )
    if any(result is False for result in checks):
        return None

    allowed_types = list(rule.match_document_types or [])
    if allowed_types:
        any_condition = True
        if facts.document_type not in allowed_types:
            return None
        matched.append("Dokumenttyp")

    if not any_condition:
        return None
    return matched


def rank(rule: AutomationRule) -> tuple[int, int, str]:
    """The sort key that decides which of several matching rules is used.

    In order:

    1. **Specificity descending.** The rule drawn around the narrower fact wins.
       A rule naming one VAT id is a more deliberate statement than a rule
       naming a whole domain, and no priority number may bury it: an
       administrator who sets a broad rule to the front is almost never asking
       for it to swallow the exceptions written around it.
    2. **``priority`` ascending, lower first.** This settles rules of *equal*
       specificity only. The direction is the pre-existing public semantics and
       is kept: 100 is the default, and a smaller number runs earlier.
    3. **``name`` ascending.** A technical stabiliser, never a decision.

    Step 3 can only ever order rules that already want the same thing, because
    :func:`resolve` refuses to choose between equally ranked rules that
    disagree. A name, an id or a creation timestamp must never be what settles
    a business conflict.
    """
    return (-specificity(rule), rule.priority, rule.name)


def resolve(
    rules: list[AutomationRule], facts: DocumentFacts
) -> RuleMatch | RuleConflict | None:
    """Which rule applies - or the fact that this cannot be decided.

    Draft, disabled and paused rules are rejected inside :func:`evaluate_rule`,
    so they can never reach this point.

    When the best-ranked matches disagree about the customer or the project, the
    result is a :class:`RuleConflict` rather than a winner. Two rules of the same
    priority and the same specificity are, by construction, equally good claims;
    choosing between them by name would be an assignment nobody decided.
    """
    matches: list[tuple[tuple[int, int, str], AutomationRule, list[str]]] = []
    for rule in rules:
        matched = evaluate_rule(rule, facts)
        if matched is not None:
            matches.append((rank(rule), rule, matched))
    if not matches:
        return None

    matches.sort(key=lambda entry: entry[0])
    best_specificity, best_priority, _ = matches[0][0]
    # The contenders: everything that ranks equally on the two criteria that
    # carry meaning. The name is excluded on purpose - it separates rules, it
    # does not make one of them better.
    top = [
        entry
        for entry in matches
        if entry[0][0] == best_specificity and entry[0][1] == best_priority
    ]

    targets = {(rule.target_customer_id, rule.target_project_id) for _, rule, _ in top}
    if len(top) > 1 and len(targets) > 1:
        return RuleConflict(
            rule_names=sorted(rule.name for _, rule, _ in top),
            customer_ids=[rule.target_customer_id for _, rule, _ in top],
            project_ids=[rule.target_project_id for _, rule, _ in top],
        )

    _, rule, matched = top[0]
    return RuleMatch(
        rule_id=rule.id,
        rule_version=rule.version,
        rule_name=rule.name,
        action=rule.action,
        customer_id=rule.target_customer_id,
        project_id=rule.target_project_id,
        matched_conditions=matched,
    )


def first_match(rules: list[AutomationRule], facts: DocumentFacts) -> RuleMatch | None:
    """:func:`resolve`, with a conflict reported as "no rule applies".

    Kept for callers that only want an assignment. A conflict is not an
    assignment, so it yields ``None`` here - never an arbitrary pick.
    """
    outcome = resolve(rules, facts)
    return outcome if isinstance(outcome, RuleMatch) else None


def conflicting_rules(rules: list[AutomationRule], candidate: AutomationRule) -> list[str]:
    """Names of existing rules whose conditions are identical to ``candidate``.

    Two rules with the same conditions and different targets are the situation
    where the outcome would depend on priority order alone - which is precisely
    the silent ambiguity this phase must not have.
    """
    def signature(rule: AutomationRule) -> tuple:
        return (
            _normalise(rule.match_sender_address),
            _normalise(rule.match_sender_domain),
            _identifier(rule.match_issuer_vat_id),
            _identifier(rule.match_iban),
            _identifier(rule.match_customer_number),
            _identifier(rule.match_project_reference),
            _normalise(rule.match_subject_contains),
            _normalise(rule.match_issuer_name_contains),
            tuple(sorted(rule.match_document_types or [])),
        )

    own = signature(candidate)
    return [
        rule.name
        for rule in rules
        if rule.id != candidate.id
        and signature(rule) == own
        and (
            rule.target_customer_id != candidate.target_customer_id
            or rule.target_project_id != candidate.target_project_id
        )
    ]


def suggestion_signature(
    *, sender_address: str | None, customer_id: UUID | None, project_id: UUID | None
) -> str:
    material = f"{_normalise(sender_address)}|{customer_id or ''}|{project_id or ''}"
    return hashlib.sha256(material.encode()).hexdigest()[:64]
