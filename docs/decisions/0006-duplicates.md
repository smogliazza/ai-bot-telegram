# 6. How duplicates are handled

**Status:** accepted

**Context.** Duplicates must be reported, not stored twice. The image hash is known on arrival, but
RUT + series + number only after extraction, when the second row already exists.

**Decision.**

- Same image: no new row. If the earlier one was discarded, sending it again reopens it.
- Same RUT + series + number: the new row becomes `rejected` with `duplicate_of` set, and the bot
  says so. It is kept because the model may have misread a digit; correcting the number returns it
  to `needs_review`.
- A partial unique index over non-rejected invoices backs this up against races.

**Consequences.** There is never more than one live invoice per RUT + series + number, and nothing
is lost. Leading zeros in the number are ignored when comparing.
