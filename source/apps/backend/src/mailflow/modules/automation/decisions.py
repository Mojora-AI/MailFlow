"""The gates between an analysed document and an automatic archive.

This is the safety-critical part of Phase 4, so it is written as one pure
function over an explicit snapshot. Two consequences follow from that shape and
both are deliberate:

* **Every gate is evaluated, not short-circuited.** The reviewer sees the whole
  checklist, including the parts that passed. A list that only shows failures
  cannot be distinguished from a list that was never checked.
* **The verdict is reproducible.** Given the same snapshot it returns the same
  answer, which is what allows the decision to be re-evaluated immediately
  before archiving and compared against what was recorded.

A rule never replaces a gate. The most a rule can do is satisfy the
*attribution* gate - "this assignment rests on something stronger than a guess".
Amounts, duplicates, file safety and tenant boundaries are checked regardless.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from mailflow.modules.automation.models import AutomationMode, DecisionState, RuleAction
from mailflow.modules.documents import invoice_fields

#: Document types that may ever be archived without a person. A type that is
#: unclear, unsupported or simply not a settlement document is not on the list -
#: filing it automatically would be filing a guess.
AUTO_ARCHIVABLE_TYPES = frozenset({"invoice", "credit_note"})

#: How far in the future an invoice date may plausibly lie. Some suppliers date
#: a few days ahead; a year ahead is a parsing error.
MAX_FUTURE_DAYS = 14
#: And how far back before it stops looking like current business.
MAX_AGE_DAYS = 366 * 3

#: Extractor findings that a gate here already checks itself, and identically.
#:
#: `no_validation_issues` is a catch-all over everything `invoice_fields.validate`
#: reports. For these three the catch-all is a second voice on a question that
#: already has one, so the reviewer would read the same fact twice:
#:
#: * ``amount_mismatch`` - `amounts_consistent` computes net + tax against gross
#:   with the same 0.02 tolerance, so the two can never disagree;
#: * ``due_before_invoice`` - `due_after_invoice` is its exact complement, down
#:   to the same sentence;
#: * ``missing_invoice_number`` - `invoice_number` asks the same question, and
#:   the extractor only raises the code for the types that gate applies to.
#:
#: The rest are deliberately absent, because a similar wording is not the same
#: check: ``negative_amount`` also fires on a negative *net or tax*, which
#: `sign_matches_type` never looks at, and ``invalid_currency`` is about the
#: format of a currency the `currency` gate only checks the presence of.
#: ``invalid_iban`` and ``invalid_vat_id`` have no gate of their own at all.
_ALREADY_ITS_OWN_GATE = frozenset(
    {"amount_mismatch", "due_before_invoice", "missing_invoice_number"}
)


@dataclass(frozen=True, slots=True)
class DecisionSnapshot:
    """Everything the gates look at. Assembled by the service, never queried here."""

    mode: AutomationMode
    automatic_confirmed: bool
    auto_archive_enabled: bool
    require_project: bool
    min_confidence: float

    document_type: str
    confidence: float
    requires_manual_review: bool
    extraction_ok: bool
    analysis_error_code: str | None

    attachment_stored: bool
    content_hash: str | None
    type_mismatch: bool
    duplicate_of: UUID | None
    already_archived: bool
    hash_already_archived: bool

    invoice_number: str | None
    invoice_date: date | None
    due_date: date | None
    currency: str | None
    net_amount: Decimal | None
    tax_amount: Decimal | None
    gross_amount: Decimal | None
    validation_issue_codes: tuple[str, ...] = ()

    issuer_identified: bool = False
    customer_id: UUID | None = None
    project_id: UUID | None = None
    customer_confidence: float = 0.0
    project_confidence: float = 0.0
    assignment_conflicts: int = 0
    #: The reviewer already decided; that outranks everything the machine thinks.
    human_confirmed: bool = False
    human_rejected: bool = False

    rule_action: RuleAction | None = None
    rule_id: UUID | None = None
    rule_version: int | None = None
    #: Set when two equally ranked rules wanted different things. No rule is
    #: applied in that case, and the document has to reach a person.
    rule_conflict: tuple[str, ...] = ()

    locked: bool = False
    today: date | None = None

    def fingerprint(self) -> str:
        """A hash of every input that could change the verdict.

        Compared immediately before archiving. If a rule, a customer or the
        document itself moved in the meantime, the recorded decision no longer
        describes reality and is discarded rather than acted on.
        """
        material = "|".join(
            str(value)
            for value in (
                self.mode, self.automatic_confirmed, self.auto_archive_enabled,
                self.require_project, self.min_confidence, self.document_type,
                self.confidence, self.requires_manual_review, self.extraction_ok,
                self.attachment_stored, self.content_hash, self.type_mismatch,
                self.duplicate_of, self.already_archived, self.hash_already_archived,
                self.invoice_number, self.invoice_date, self.due_date, self.currency,
                self.net_amount, self.tax_amount, self.gross_amount,
                sorted(self.validation_issue_codes), self.issuer_identified,
                self.customer_id, self.project_id, self.customer_confidence,
                self.project_confidence, self.assignment_conflicts,
                self.human_confirmed, self.human_rejected,
                self.rule_action, self.rule_id, self.rule_version,
                sorted(self.rule_conflict), self.locked,
            )
        )
        return hashlib.sha256(material.encode()).hexdigest()


@dataclass(slots=True)
class Gate:
    name: str
    passed: bool
    detail: str
    #: A failed blocking gate rules out automatic archiving. A failed
    #: non-blocking gate is a warning the reviewer sees.
    blocking: bool = True
    #: This gate found nothing that another gate has not already reported.
    #:
    #: It still ran, still holds its verdict and still appears in the checklist -
    #: only the *reason list* skips it, because a reviewer counting "3 Punkte zu
    #: klären" should not be counting one fact twice. Deliberately absent from
    #: `as_dict`: it is a presentation detail of this module, not part of the
    #: gate snapshot the API hands out.
    restates_other_gates: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "gate": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "blocking": self.blocking,
        }


@dataclass(slots=True)
class Decision:
    state: DecisionState
    gates: list[Gate] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    fingerprint: str = ""

    @property
    def blocking_reasons(self) -> list[str]:
        return [
            gate.detail
            for gate in self.gates
            if gate.blocking and not gate.passed and not gate.restates_other_gates
        ]

    @property
    def warnings(self) -> list[str]:
        return [
            gate.detail
            for gate in self.gates
            if not gate.blocking and not gate.passed and not gate.restates_other_gates
        ]

    @property
    def gate_dicts(self) -> list[dict[str, object]]:
        return [gate.as_dict() for gate in self.gates]


def _amounts_consistent(snapshot: DecisionSnapshot) -> bool | None:
    if snapshot.net_amount is None or snapshot.tax_amount is None:
        return None
    if snapshot.gross_amount is None:
        return None
    return abs((snapshot.net_amount + snapshot.tax_amount) - snapshot.gross_amount) <= Decimal(
        "0.02"
    )


def evaluate(snapshot: DecisionSnapshot) -> Decision:
    """Run every gate and return the resulting state.

    The order of the checks does not affect the outcome - all of them run - but
    it is arranged from "is this thing even processable" outwards to "may we act
    on it", which is the order a person would ask the questions in.
    """
    gates: list[Gate] = []
    reasons: list[str] = []

    def gate(
        name: str,
        passed: bool,
        detail: str,
        *,
        blocking: bool = True,
        restates: bool = False,
    ) -> None:
        gates.append(
            Gate(
                name=name,
                passed=passed,
                detail=detail,
                blocking=blocking,
                restates_other_gates=restates,
            )
        )

    # ---- terminal states first --------------------------------------------
    if snapshot.already_archived:
        return Decision(
            state=DecisionState.archived,
            gates=[Gate("already_archived", True, "Das Dokument ist bereits archiviert.")],
            reasons=["Bereits archiviert."],
            fingerprint=snapshot.fingerprint(),
        )
    if snapshot.human_rejected:
        return Decision(
            state=DecisionState.blocked,
            gates=[Gate("human_rejected", False, "Das Dokument wurde abgelehnt.")],
            reasons=["Von einer Person abgelehnt."],
            fingerprint=snapshot.fingerprint(),
        )
    if snapshot.locked:
        return Decision(
            state=DecisionState.blocked,
            gates=[Gate("locked", False, "Das Dokument ist manuell gesperrt.")],
            reasons=["Manuell gesperrt."],
            fingerprint=snapshot.fingerprint(),
        )

    # ---- rules disagreeing with each other ---------------------------------
    # Blocking rather than a warning: an unresolved conflict means no rule was
    # applied, so an automatic assignment here would be a guess. The reviewer
    # decides, and the fix is to change one of the rules.
    gate("no_rule_conflict", not snapshot.rule_conflict,
         "Mehrere gleichrangige Regeln schlagen unterschiedliche Zuordnungen vor: "
         + ", ".join(f"„{name}“" for name in snapshot.rule_conflict)
         if snapshot.rule_conflict
         else "Es liegt kein Regelkonflikt vor.")

    # ---- is the artefact usable at all ------------------------------------
    gate("attachment_stored", snapshot.attachment_stored,
         "Der Anhang wurde noch nicht vollständig abgerufen.")
    gate("content_hash", bool(snapshot.content_hash),
         "Für den Anhang liegt keine Prüfsumme vor.")
    gate("no_processing_error", snapshot.analysis_error_code is None,
         f"Bei der Verarbeitung ist ein Fehler aufgetreten: {snapshot.analysis_error_code}."
         if snapshot.analysis_error_code
         else "Die Verarbeitung ist ohne Fehler abgeschlossen.")
    gate("extraction", snapshot.extraction_ok,
         "Der Dokumentinhalt konnte nicht ausgewertet werden.")
    gate("type_matches_claim", not snapshot.type_mismatch,
         "Der tatsächliche Dateityp weicht von der Angabe des Absenders ab.",
         blocking=False)

    # ---- duplicates --------------------------------------------------------
    gate("not_a_duplicate", snapshot.duplicate_of is None,
         "Ein inhaltlich identischer Anhang wurde bereits verarbeitet.",
         blocking=False)
    gate("hash_not_archived", not snapshot.hash_already_archived,
         "Ein Dokument mit identischem Inhalt ist bereits archiviert.")

    # ---- classification ----------------------------------------------------
    supported = snapshot.document_type in AUTO_ARCHIVABLE_TYPES
    gate("document_type_supported", supported,
         f"Der Dokumenttyp „{snapshot.document_type}“ wird nicht automatisch abgelegt.")
    threshold = max(snapshot.min_confidence, 0.0)
    gate("confidence", snapshot.confidence >= threshold,
         f"Die Einstufung ist zu unsicher ({snapshot.confidence:.2f} < {threshold:.2f}).")
    gate("no_manual_review_flag", not snapshot.requires_manual_review,
         "Das Dokument ist als prüfbedürftig markiert.")

    # ---- invoice fields ----------------------------------------------------
    gate("invoice_number", bool(snapshot.invoice_number),
         "Es wurde keine Rechnungsnummer erkannt.")
    gate("invoice_date", snapshot.invoice_date is not None,
         "Es wurde kein Rechnungsdatum erkannt.")
    gate("currency", bool(snapshot.currency), "Es wurde keine Währung erkannt.")
    gate("gross_amount", snapshot.gross_amount is not None,
         "Es wurde kein Bruttobetrag erkannt.")

    consistent = _amounts_consistent(snapshot)
    gate("amounts_consistent", consistent is not False,
         "Netto und Steuer ergeben nicht den Bruttobetrag.")
    if consistent is None:
        gate("amounts_complete", False,
             "Netto, Steuer und Brutto sind nicht vollständig erkannt.")

    # A credit note legitimately carries a negative total; an invoice does not.
    negative = (snapshot.gross_amount or Decimal(0)) < 0
    gate("sign_matches_type",
         not negative or snapshot.document_type == "credit_note",
         "Der Betrag ist negativ, das Dokument ist aber keine Gutschrift.")

    today = snapshot.today or date.today()
    if snapshot.invoice_date is not None:
        gate("invoice_date_plausible",
             snapshot.invoice_date <= today + timedelta(days=MAX_FUTURE_DAYS)
             and snapshot.invoice_date >= today - timedelta(days=MAX_AGE_DAYS),
             "Das Rechnungsdatum ist unplausibel.")
    if snapshot.invoice_date is not None and snapshot.due_date is not None:
        gate("due_after_invoice", snapshot.due_date >= snapshot.invoice_date,
             "Das Fälligkeitsdatum liegt vor dem Rechnungsdatum.")

    # This gate is a catch-all over the extractor's findings, and three of those
    # findings already have a gate of their own that says the same thing. Left
    # alone it reports the contradiction a second time, so a reviewer reads
    # "Netto und Steuer ergeben nicht den Bruttobetrag" *and* "Die erkannten
    # Rechnungsbeträge stimmen rechnerisch nicht überein" and counts two points
    # to clear where there is one.
    #
    # So it names only what no other gate covers, and when that leaves nothing
    # it steps out of the reason list entirely - while still running, still
    # failing and still standing in the checklist with its full sentence.
    uncovered = tuple(
        code
        for code in snapshot.validation_issue_codes
        if code not in _ALREADY_ITS_OWN_GATE
    )
    # The codes are ours; the sentence is the reviewer's. Translated through the
    # one table that owns the vocabulary, so a code never reaches a person.
    gate("no_validation_issues", not snapshot.validation_issue_codes,
         invoice_fields.describe_validation_issues(
             uncovered or snapshot.validation_issue_codes),
         restates=bool(snapshot.validation_issue_codes) and not uncovered)

    # ---- attribution -------------------------------------------------------
    gate("issuer_identified", snapshot.issuer_identified,
         "Der Lieferant konnte nicht eindeutig erkannt werden.", blocking=False)
    gate("customer_assigned", snapshot.customer_id is not None,
         "Es ist kein Kunde zugeordnet.")
    gate("project_assigned",
         snapshot.project_id is not None or not snapshot.require_project,
         "Es ist kein Projekt zugeordnet.")
    gate("no_assignment_conflict", snapshot.assignment_conflicts == 0,
         "Es gibt mehrere gleich plausible Zuordnungen.")

    # The assignment must rest on something stronger than a weak guess: either a
    # rule the tenant activated, a decision a person made, or a match that stood
    # on its own above the threshold.
    strong_attribution = (
        snapshot.human_confirmed
        or snapshot.rule_action in {RuleAction.assign, RuleAction.allow_auto_archive}
        or (
            snapshot.customer_confidence >= snapshot.min_confidence
            and (
                snapshot.project_id is None
                or snapshot.project_confidence >= snapshot.min_confidence
            )
        )
    )
    gate("attribution_strong", strong_attribution,
         "Die Zuordnung beruht nicht auf einer Regel oder einem ausreichend "
         "eindeutigen Merkmal.")

    blocking_failures = [g for g in gates if g.blocking and not g.passed]

    # ---- state -------------------------------------------------------------
    if blocking_failures:
        state = DecisionState.ready_for_review
        reasons = [g.detail for g in blocking_failures]
    else:
        reasons = ["Alle fachlichen Prüfungen sind bestanden."]
        if snapshot.rule_id is not None:
            reasons.append("Die Zuordnung stützt sich auf eine aktive Regel.")

        rule_blocks = snapshot.rule_action is RuleAction.always_review
        if rule_blocks:
            gate("rule_forces_review", False,
                 "Eine Regel verlangt für dieses Dokument eine manuelle Prüfung.")
            state = DecisionState.ready_for_review
            reasons = ["Eine Regel verlangt eine manuelle Prüfung."]
        else:
            automatic_allowed = (
                snapshot.mode is AutomationMode.automatic
                and snapshot.automatic_confirmed
                and snapshot.auto_archive_enabled
                and snapshot.rule_action is not RuleAction.propose_only
            )
            gate("mode_permits_automatic", automatic_allowed,
                 "Der Mandant ist nicht im automatischen Modus.", blocking=False)
            if automatic_allowed:
                state = DecisionState.auto_archivable
                reasons.append("Der Mandant hat die automatische Archivierung aktiviert.")
            elif snapshot.mode is AutomationMode.safe:
                # In safe mode nothing is offered as a one-click release: the
                # tenant asked for the full manual path.
                state = DecisionState.ready_for_review
                reasons.append("Der Mandant ist im Modus „Sicher“; die Prüfung bleibt manuell.")
            else:
                state = DecisionState.ready_for_quick_approval

    return Decision(
        state=state,
        gates=gates,
        reasons=reasons,
        fingerprint=snapshot.fingerprint(),
    )


def may_auto_archive(decision: Decision, snapshot: DecisionSnapshot) -> bool:
    """The final word, checked again immediately before writing.

    Deliberately re-derives the verdict instead of trusting the stored state:
    the stored state is a record of a past evaluation, and between then and now
    a rule or a customer may have changed.
    """
    fresh = evaluate(snapshot)
    return (
        fresh.state is DecisionState.auto_archivable
        and fresh.fingerprint == decision.fingerprint
    )
