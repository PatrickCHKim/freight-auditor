---
name: build-dashboard
description: Display the comparison table, flags, and cost breakdown cleanly in Streamlit.
---

# Build Dashboard

- Build the user interface in `app.py` while keeping parsing, scoring, and API logic decoupled inside `src/`.
- Support both Demo Mode (loading sample quotes from `data/`) and user-uploaded quotes, with clear session controls showing remaining AI call budget.
- Render a clean comparison table sorted by score or EUR landed cost, visually highlighting red flags (missing Incoterms, hidden surcharges, outlier pricing).
- Display a per-quote cost breakdown (base freight vs. surcharges in EUR) alongside the Gemini shortlist comparison summary.
- Verify `app.py` with `python -m py_compile` and confirm all views render cleanly with sample data in `data/`.
