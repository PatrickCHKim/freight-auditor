---
name: draft-outreach
description: Generate concise clarification or negotiation email drafts for flagged quotes (never send automatically).
---

# Draft Outreach

- Generate concise, professional email drafts targeting specific red flags on a quote (e.g., missing Incoterms, hidden/high surcharges, or outlier rates).
- Never auto-send emails or integrate SMTP/auto-dispatch; output editable draft text strictly for human review and manual copy/send.
- Build deterministic templates in `src/` first, and only use Gemini for optional polishing within the per-session live AI call cap.
- Include concrete reference details in each draft (carrier name, lane, flagged line items in EUR, and requested clarification or target rate).
- Test draft generation against flagged sample quotes in `data/` and run `python -m py_compile` on modified Python files.
