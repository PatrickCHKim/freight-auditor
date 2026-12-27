---
name: compare-shortlist
description: Send only shortlisted quotes to Gemini API to weigh total landed cost, transit time, and risk.
---

# Compare Shortlist

- Pass only the pre-filtered, shortlisted quotes (already normalized to EUR and annotated with deterministic flags) from `src/` to the Gemini API.
- Load the Gemini API key exclusively from environment variables or Streamlit secrets—never store keys in code or commit them to Git.
- Enforce a strict per-session cap on live Gemini API calls (and provide a Demo Mode fallback) so free-tier limits are never breached.
- Prompt Gemini to return a structured trade-off summary weighing total landed cost, transit time, and operational/compliance risks with a clear recommendation.
- Test the comparison flow on shortlisted sample data from `data/` and run `python -m py_compile` on updated Python files.
