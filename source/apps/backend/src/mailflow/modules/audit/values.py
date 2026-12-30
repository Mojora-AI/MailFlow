"""Data-minimised descriptions of a value a person changed.

The trail has to answer "what did this correction actually change" without
becoming a second copy of the invoice. Hard rule 21 of this project is that no
document content and no invoice value reaches the audit trail, and that rule is
not negotiable just because the previous and the new value would be convenient
to read there.

So a change is recorded as a *description* of the two values rather than the
values themselves:

* ``kind`` - what sort of value this field holds, so a reader knows whether a
  length of 10 is a date, an amount or a name;
* ``state`` - ``absent`` (never recognised), ``empty`` (deliberately cleared) or
  ``set``;
* ``length`` - how long the value was;
* ``fingerprint`` - a short digest of the normalised value.

What that buys and what it deliberately does not: the fingerprint lets someone
who already knows a value *confirm* that it was the one in the field, which is
what an auditor reconstructing a dispute needs. It does not disclose a value
nobody knows - there is no way back from the digest, and the actual before/after
text stays where it belongs, on ``InvoiceFieldValue.raw_value`` and
``manual_value`` behind the document permissions.
"""

from __future__ import annotations

import hashlib
from typing import Any, Final

#: What sort of value each correctable field carries. Anything not listed is
#: free text - the safe assumption, because text is the kind that is described
#: most conservatively.
FIELD_KINDS: Final[dict[str, str]] = {
    "invoice_number": "identifier",
    "order_number": "identifier",
    "customer_number": "identifier",
    "project_reference": "identifier",
    "payment_reference": "identifier",
    "issuer_vat_id": "identifier",
    "recipient_vat_id": "identifier",
    "iban": "identifier",
    "invoice_date": "date",
    "service_date": "date",
    "due_date": "date",
    "net_amount": "amount",
    "tax_amount": "amount",
    "gross_amount": "amount",
    "currency": "code",
    "issuer_name": "name",
    "recipient_name": "name",
    "issuer_address": "address",
    "recipient_address": "address",
    "notes": "text",
}

#: How many field changes one audit entry carries. A correction request is
#: capped at 30 fields by the schema; the entry stays readable well below that,
#: and the count of what was left out is recorded next to it.
MAX_DESCRIBED_CHANGES: Final = 20

#: Long enough that two different business values practically never collide,
#: short enough that it reads as what it is - a marker, not a value.
_DIGEST_CHARS: Final = 12


def kind_of(field_key: str) -> str:
    return FIELD_KINDS.get(field_key, "text")


def fingerprint(value: str) -> str:
    """A short, stable digest of a normalised value.

    Whitespace-collapsed and case-folded first, so ``RE-1`` and `` re-1 `` are
    recognisably the same value and a purely cosmetic edit does not read as a
    change of substance.
    """
    normalised = " ".join(value.split()).casefold()
    return hashlib.sha256(normalised.encode()).hexdigest()[:_DIGEST_CHARS]


def describe(value: str | None) -> dict[str, Any]:
    """One value, reduced to what may safely be written down.

    ``None`` and ``""`` are kept apart on purpose: "was never recognised" and
    "a person deliberately cleared it" are different statements, and the second
    one is a decision worth recording.
    """
    if value is None:
        return {"state": "absent"}
    text = value.strip()
    if not text:
        return {"state": "empty"}
    return {"state": "set", "length": len(text), "fingerprint": fingerprint(text)}


def describe_change(field_key: str, before: str | None, after: str | None) -> dict[str, Any]:
    """The before/after pair for one corrected field."""
    previous = describe(before)
    current = describe(after)
    return {
        "field": field_key,
        "kind": kind_of(field_key),
        "from": previous,
        "to": current,
        "changed": previous != current,
    }


def describe_changes(
    changes: list[tuple[str, str | None, str | None]],
) -> dict[str, Any]:
    """Audit metadata for a set of corrected fields.

    Returns the descriptions plus the counts, so an entry that had to leave
    something out says so rather than looking complete.
    """
    ordered = sorted(changes, key=lambda entry: entry[0])
    described = [
        describe_change(field, before, after)
        for field, before, after in ordered[:MAX_DESCRIBED_CHANGES]
    ]
    return {
        "changes": described,
        "changed_count": sum(1 for entry in described if entry["changed"]),
        "changes_omitted": max(0, len(ordered) - MAX_DESCRIBED_CHANGES),
    }
