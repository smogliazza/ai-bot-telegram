# 3. Claude vision behind a provider interface

**Status:** accepted

**Context.** Photos of Uruguayan invoices vary a lot. The domain should not depend on a vendor.

**Decision.** `ExtractionProvider` is a one-method protocol: document in, raw text plus usage out.
`ClaudeProvider` uses the official SDK with structured outputs; `FakeProvider` returns fixed answers.
The provider does **not** validate: validation, retry and persistence live in `extraction/service.py`
and are the same for any vendor. Default model: `claude-opus-5-6`, changed with `EXTRACTION_MODEL`.
Refusals and truncated answers are treated as invalid output and end in `needs_review`.

**Consequences.** Invoice images leave our infrastructure. The default model requires 30-day data
retention at Anthropic; members should know this. Measure a cheaper model with
`manage.py eval_extraction` before switching. The fake provider returns an *empty* extraction for
images it does not know, so development never produces invented data.
