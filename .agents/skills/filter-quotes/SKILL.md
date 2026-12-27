---
name: filter-quotes
description: Apply fast deterministic Python rules to score quotes and flag red flags (missing Incoterms, hidden surcharges, outlier pricing) before calling any AI.
---

# Filter Quotes

- Implement all quote scoring and red-flag detection in plain Python inside `src/` before any AI API is invoked.
- Flag missing or ambiguous Incoterms, unexpected or unitemized/hidden surcharges, and expired or incomplete quote fields.
- Detect pricing outliers using deterministic statistical or threshold checks (e.g., percentage above median EUR landed cost or disproportionate surcharge ratios).
- Compute a transparent deterministic score and shortlist the top candidate quotes so only qualified rows proceed to AI comparison.
- Validate rules against sample quotes in `data/` and verify modified modules with `python -m py_compile`.
