# 4. Two validation layers: Pydantic for shape, domain rules for meaning

**Status:** accepted

**Context.** Structured outputs guarantee JSON shape, not that a total adds up.

**Decision.**

- *Shape* (`extraction/schema.py`): types, enums, dates, two-decimal amounts. Failing means the
  output is unusable: one retry with the errors, then `needs_review` with no data.
- *Meaning* (`invoices/validators.py`): RUT check digit, totals, dates, required fields. Failing
  means the data may be wrong but is useful, so it is **kept** and flagged.

Issues have a severity. An `error` blocks a member from confirming; a `warning` (low confidence, no
VAT breakdown) only informs. In the wire schema missing values are `""` instead of `null`, which
keeps the JSON schema free of unions, and amounts are strings so no float is ever involved.

**Consequences.** The same rules run again after every manual correction. Error text sent back to
the model or stored never goes to the logs.
