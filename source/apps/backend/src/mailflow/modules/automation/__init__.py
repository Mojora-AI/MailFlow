"""Background automation: scheduling, rules and the decision gates.

This module is what turns MailFlow from a review tool into a process. It does
that without loosening a single safety property:

* **Automatic archiving is opt-in per tenant and never a default.** A migration
  cannot switch a tenant into it, and the mode change is authorised and audited.
* **A rule can only ever narrow what happens, never widen it.** Every gate in
  :mod:`.decisions` is evaluated regardless of which rule matched; a rule that
  says "archive this" still fails if the amounts contradict each other.
* **Automatic decisions are recorded as the system's**, with the rule id and the
  exact rule version that was in force - so "why is this document here" always
  has an answer that does not depend on today's configuration.
* **Nothing about Microsoft 365 changes.** The scheduler triggers the same
  read-only import a person triggers.
"""
