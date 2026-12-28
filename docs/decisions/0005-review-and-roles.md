# 5. Nothing is confirmed automatically, and members can confirm only clean invoices

**Status:** accepted

**Context.** The brief gives members Confirm/Correct/Discard buttons, but says that
*administración* is who confirms.

**Decision.** Every extraction ends in `needs_review`. A member may confirm their **own** invoice when
it has no errors. Anything with errors needs *administración*, who may confirm it anyway if the
issue date, currency and total are present (the CSV cannot work without them). Editing a confirmed
invoice sends it back to `needs_review`. Deleting through the API discards; rows are never removed.

**Consequences.** Every exported row was accepted by a person. Easy invoices do not queue up for
*administración*.
