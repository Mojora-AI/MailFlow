"""Explainable customer and project matching.

The matcher answers three questions and shows its work for each: which customer,
which project, and how sure. It is ordinary deterministic scoring - no model, no
learning, nothing that changes behaviour between two identical inputs.

Rules that shape the result:

* **Hard identifiers win.** A VAT id or a customer number is an identity claim;
  a name is a resemblance. They score in different leagues.
* **Agreement raises confidence, disagreement is surfaced.** Two independent
  signals pointing at the same customer is much stronger than one. Two signals
  pointing at *different* customers is reported as a conflict rather than
  resolved.
* **A tie is never broken silently.** Equal top scores produce a conflict and no
  preselection, because picking the first row would be a decision the system is
  not entitled to make.
* **Inactive records are never proposed.** They may still be chosen by a person.
* **A project belongs to its customer.** A project of a different customer is not
  offered once a customer is established.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from mailflow.modules.customers.models import Customer, CustomerStatus
from mailflow.modules.projects.models import Project, ProjectStatus

#: Weights. Hard identifiers sit an order of magnitude above resemblance.
W_VAT_ID = 0.60
W_CUSTOMER_NUMBER = 0.55
W_EXACT_NAME = 0.35
W_NAME_CONTAINED = 0.22
#: A domain in `known_email_domains` was typed in by an administrator: it is an
#: explicit statement that this domain belongs to this customer, not something
#: the system inferred. It therefore reaches preselection on its own - while
#: still ranking below the two real identifiers above it.
W_EMAIL_DOMAIN = 0.55
W_PREVIOUS_DECISION = 0.20

W_PROJECT_NUMBER = 0.60
W_PROJECT_REFERENCE = 0.45
W_ORDER_NUMBER = 0.30
W_PROJECT_NAME = 0.25
W_PROJECT_IN_SUBJECT = 0.20
W_ONLY_PROJECT_OF_CUSTOMER = 0.15

#: Below this nothing is preselected in the UI.
PRESELECT_THRESHOLD = 0.55


@dataclass(slots=True)
class MatchSignal:
    signal: str
    value: str
    weight: float
    target_id: str
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "signal": self.signal,
            "value": self.value[:120],
            "weight": round(self.weight, 3),
            "target": self.target_id,
            "detail": self.detail,
        }


@dataclass(slots=True)
class MatchResult:
    customer_id: UUID | None = None
    project_id: UUID | None = None
    customer_confidence: float = 0.0
    project_confidence: float = 0.0
    signals: list[MatchSignal] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    conflicts: list[dict[str, object]] = field(default_factory=list)

    @property
    def signal_dicts(self) -> list[dict[str, object]]:
        return [signal.as_dict() for signal in self.signals]


@dataclass(slots=True)
class MatchInput:
    """Everything the matcher may look at, already normalised."""

    issuer_name: str | None = None
    issuer_vat_id: str | None = None
    recipient_name: str | None = None
    recipient_vat_id: str | None = None
    customer_number: str | None = None
    project_reference: str | None = None
    order_number: str | None = None
    sender_address: str | None = None
    recipient_addresses: tuple[str, ...] = ()
    mail_subject: str | None = None
    filename: str | None = None
    gross_amount: Decimal | None = None


def _normalise(value: str | None) -> str:
    if not value:
        return ""
    folded = value.casefold()
    for source, target in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        folded = folded.replace(source, target)
    # Legal-form suffixes are noise for matching: "Muster GmbH" and "Muster" are
    # the same company for a reviewer's purposes.
    folded = re.sub(
        r"\b(gmbh|ag|kg|ohg|ug|mbh|e\.?k\.?|gesmbh|se|ltd|inc|bv|nv|sarl|s\.?a\.?)\b",
        " ",
        folded,
    )
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def _identifier(value: str | None) -> str:
    if not value:
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", value).upper()


def _domain(address: str | None) -> str:
    if not address or "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().casefold()


def match_customer(
    candidates: list[Customer],
    data: MatchInput,
    *,
    previous_customer_ids: tuple[UUID, ...] = (),
) -> tuple[UUID | None, float, list[MatchSignal], list[str], list[dict[str, object]]]:
    scores: dict[UUID, float] = {}
    signals: list[MatchSignal] = []
    reasons: dict[UUID, list[str]] = {}

    def score(customer: Customer, weight: float, signal: MatchSignal, reason: str) -> None:
        scores[customer.id] = scores.get(customer.id, 0.0) + weight
        signals.append(signal)
        reasons.setdefault(customer.id, []).append(reason)

    # An invoice we receive is issued by the supplier and addressed to us, so
    # both parties are checked against the customer list: whether the business
    # partner is the issuer or the recipient depends on the direction of the
    # document, and that is not something to assume.
    vat_ids = {_identifier(data.issuer_vat_id), _identifier(data.recipient_vat_id)} - {""}
    names = [n for n in (data.issuer_name, data.recipient_name) if n]
    document_number = _identifier(data.customer_number)
    domains = {
        _domain(data.sender_address),
        *{_domain(address) for address in data.recipient_addresses},
    } - {""}

    for customer in candidates:
        if customer.status is not CustomerStatus.active:
            # Never proposed. A reviewer may still select it by hand.
            continue

        customer_number = _identifier(customer.customer_number)
        if document_number and customer_number and document_number == customer_number:
            score(
                customer,
                W_CUSTOMER_NUMBER,
                MatchSignal("customer_number", document_number, W_CUSTOMER_NUMBER,
                            str(customer.id), "Kundennummer stimmt überein"),
                f"Die Kundennummer {customer.customer_number} stimmt überein.",
            )

        # `known_email_domains` doubles as an identifier store in this schema:
        # a VAT id may be recorded there as `vat:ATU12345678`.
        for entry in customer.known_email_domains:
            token = entry.strip()
            if token.lower().startswith("vat:"):
                recorded = _identifier(token[4:])
                if recorded and recorded in vat_ids:
                    score(
                        customer,
                        W_VAT_ID,
                        MatchSignal("vat_id", recorded, W_VAT_ID, str(customer.id),
                                    "UID-Nummer stimmt überein"),
                        f"Die UID-Nummer {recorded} ist diesem Kunden zugeordnet.",
                    )
                continue
            if token.casefold() in domains:
                score(
                    customer,
                    W_EMAIL_DOMAIN,
                    MatchSignal("email_domain", token, W_EMAIL_DOMAIN, str(customer.id),
                                "E-Mail-Domain stimmt überein"),
                    f"Die E-Mail-Domain {token} gehört zu diesem Kunden.",
                )

        normalised_customer = _normalise(customer.name)
        if not normalised_customer:
            continue
        for name in names:
            normalised_name = _normalise(name)
            if not normalised_name:
                continue
            if normalised_name == normalised_customer:
                score(
                    customer,
                    W_EXACT_NAME,
                    MatchSignal("name_exact", name, W_EXACT_NAME, str(customer.id),
                                "Name stimmt exakt überein"),
                    f"Der Name „{name}“ stimmt mit dem Kundennamen überein.",
                )
            elif (
                len(normalised_customer) >= 4
                and normalised_customer in normalised_name
            ):
                score(
                    customer,
                    W_NAME_CONTAINED,
                    MatchSignal("name_contained", name, W_NAME_CONTAINED, str(customer.id),
                                "Kundenname kommt im Dokument vor"),
                    f"Der Kundenname kommt in „{name}“ vor.",
                )

        if customer.id in previous_customer_ids:
            # A signal, not a rule: earlier decisions inform, they do not decide.
            score(
                customer,
                W_PREVIOUS_DECISION,
                MatchSignal("previous_decision", str(customer.id), W_PREVIOUS_DECISION,
                            str(customer.id), "Frühere bestätigte Zuordnung"),
                "Dieser Kunde wurde bei einer früheren E-Mail desselben Absenders bestätigt.",
            )

    if not scores:
        return None, 0.0, signals, [], []

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best_id, best_score = ranked[0]
    confidence = min(round(best_score, 3), 0.97)

    conflicts: list[dict[str, object]] = []
    contenders = [
        {"customer_id": str(other_id), "score": round(other_score, 3)}
        for other_id, other_score in ranked[1:]
        if other_score >= best_score - 0.05
    ]
    if contenders:
        conflicts.append(
            {
                "kind": "ambiguous_customer",
                "message": "Mehrere Kunden passen gleich gut. Bitte manuell auswählen.",
                "candidates": [{"customer_id": str(best_id), "score": round(best_score, 3)},
                               *contenders],
            }
        )
        # No preselection when the field is tied.
        return None, confidence, signals, reasons.get(best_id, []), conflicts

    return best_id, confidence, signals, reasons.get(best_id, []), conflicts


def match_project(
    candidates: list[Project],
    data: MatchInput,
    *,
    customer_id: UUID | None,
    previous_project_ids: tuple[UUID, ...] = (),
) -> tuple[UUID | None, float, list[MatchSignal], list[str], list[dict[str, object]]]:
    scores: dict[UUID, float] = {}
    signals: list[MatchSignal] = []
    reasons: dict[UUID, list[str]] = {}

    # A project of a *different* customer is not a candidate once the customer is
    # established: proposing one would cross a business boundary silently.
    pool = [
        project
        for project in candidates
        if project.status is ProjectStatus.active
        and (customer_id is None or project.customer_id == customer_id)
    ]

    def score(project: Project, weight: float, signal: MatchSignal, reason: str) -> None:
        scores[project.id] = scores.get(project.id, 0.0) + weight
        signals.append(signal)
        reasons.setdefault(project.id, []).append(reason)

    reference = _identifier(data.project_reference)
    order = _identifier(data.order_number)
    subject = _normalise(data.mail_subject)
    filename = _normalise(data.filename)

    for project in pool:
        number = _identifier(project.project_number)
        if number:
            if reference and reference == number:
                score(
                    project,
                    W_PROJECT_NUMBER,
                    MatchSignal("project_number", reference, W_PROJECT_NUMBER, str(project.id),
                                "Projektnummer stimmt überein"),
                    f"Die Projektnummer {project.project_number} steht im Dokument.",
                )
            elif reference and number in reference:
                score(
                    project,
                    W_PROJECT_REFERENCE,
                    MatchSignal("project_reference", reference, W_PROJECT_REFERENCE,
                                str(project.id), "Projektreferenz enthält die Projektnummer"),
                    f"Die Projektreferenz enthält die Projektnummer {project.project_number}.",
                )
            if order and number and (order == number or number in order):
                score(
                    project,
                    W_ORDER_NUMBER,
                    MatchSignal("order_number", order, W_ORDER_NUMBER, str(project.id),
                                "Bestellnummer verweist auf das Projekt"),
                    f"Die Bestellnummer verweist auf {project.project_number}.",
                )
            haystack = f"{subject} {filename}"
            if len(number) >= 4 and number.casefold() in _identifier(haystack).casefold():
                score(
                    project,
                    W_PROJECT_IN_SUBJECT,
                    MatchSignal("project_in_envelope", number, W_PROJECT_IN_SUBJECT,
                                str(project.id), "Projektnummer im Betreff oder Dateinamen"),
                    "Die Projektnummer kommt im Betreff oder Dateinamen vor.",
                )

        normalised_project = _normalise(project.name)
        if len(normalised_project) >= 4 and (
            normalised_project in subject or normalised_project in filename
        ):
            score(
                project,
                W_PROJECT_NAME,
                MatchSignal("project_name", project.name, W_PROJECT_NAME, str(project.id),
                            "Projektname im Betreff oder Dateinamen"),
                f"Der Projektname „{project.name}“ kommt vor.",
            )

        if project.id in previous_project_ids:
            score(
                project,
                W_PREVIOUS_DECISION,
                MatchSignal("previous_decision", str(project.id), W_PREVIOUS_DECISION,
                            str(project.id), "Frühere bestätigte Zuordnung"),
                "Dieses Projekt wurde bei einer früheren E-Mail bestätigt.",
            )

    # A customer with exactly one active project is a weak but genuine hint. It
    # is deliberately not enough to preselect on its own.
    if not scores and customer_id is not None and len(pool) == 1:
        only = pool[0]
        score(
            only,
            W_ONLY_PROJECT_OF_CUSTOMER,
            MatchSignal("only_project", only.name, W_ONLY_PROJECT_OF_CUSTOMER, str(only.id),
                        "Einziges aktives Projekt dieses Kunden"),
            "Es ist das einzige aktive Projekt dieses Kunden.",
        )

    if not scores:
        return None, 0.0, signals, [], []

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    best_id, best_score = ranked[0]
    confidence = min(round(best_score, 3), 0.97)

    conflicts: list[dict[str, object]] = []
    contenders = [
        {"project_id": str(other_id), "score": round(other_score, 3)}
        for other_id, other_score in ranked[1:]
        if other_score >= best_score - 0.05
    ]
    if contenders:
        conflicts.append(
            {
                "kind": "ambiguous_project",
                "message": "Mehrere Projekte passen gleich gut. Bitte manuell auswählen.",
                "candidates": [{"project_id": str(best_id), "score": round(best_score, 3)},
                               *contenders],
            }
        )
        return None, confidence, signals, reasons.get(best_id, []), conflicts

    return best_id, confidence, signals, reasons.get(best_id, []), conflicts


def match(
    customers: list[Customer],
    projects: list[Project],
    data: MatchInput,
    *,
    previous_customer_ids: tuple[UUID, ...] = (),
    previous_project_ids: tuple[UUID, ...] = (),
) -> MatchResult:
    customer_id, customer_confidence, customer_signals, customer_reasons, customer_conflicts = (
        match_customer(customers, data, previous_customer_ids=previous_customer_ids)
    )
    project_id, project_confidence, project_signals, project_reasons, project_conflicts = (
        match_project(
            projects, data, customer_id=customer_id, previous_project_ids=previous_project_ids
        )
    )

    reasons = list(customer_reasons) + list(project_reasons)
    if customer_id is None and not customer_conflicts:
        reasons.append("Es konnte kein Kunde zugeordnet werden.")
    if project_id is None and not project_conflicts:
        reasons.append("Es konnte kein Projekt zugeordnet werden.")

    return MatchResult(
        customer_id=customer_id if customer_confidence >= PRESELECT_THRESHOLD else None,
        project_id=project_id if project_confidence >= PRESELECT_THRESHOLD else None,
        customer_confidence=customer_confidence,
        project_confidence=project_confidence,
        signals=customer_signals + project_signals,
        reasons=reasons,
        conflicts=customer_conflicts + project_conflicts,
    )
