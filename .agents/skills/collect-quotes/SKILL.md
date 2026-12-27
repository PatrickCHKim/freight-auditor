---
name: collect-quotes
description: Parse carrier CSV/text quotes and convert currencies to EUR via a free public exchange-rate API.
---

# Collect Quotes

- Read carrier quotes from CSV or plain-text files in `data/` (for Demo Mode) or user-uploaded inputs, keeping parsing logic inside `src/`.
- Normalize extracted fields into a consistent schema (carrier, lane, Incoterms, transit days, base freight, surcharges, currency, and validity date).
- Fetch live FX rates from a free, keyless public exchange-rate API (with a clean fallback/cache for Demo Mode or offline runs) and never hardcode secrets.
- Convert all monetary line items and totals to EUR while preserving the original currency and exchange rate used for auditability.
- Verify the parser and currency conversion against sample files in `data/` and run `python -m py_compile` on modified files.
