# Project Rules: Freight Quote & Invoice Auditor

## 1. Folder Map
- `app.py`: Streamlit web interface
- `src/`: Python logic (API calls, quote scoring, Gemini calls)
- `data/`: Sample carrier quotes (CSV/text) for Demo Mode
- `.agents/skills/`: Modular job cards (`SKILL.md` files)

## 2. How to Verify Code
- Run `python -m py_compile` on every modified Python file.
- Test logic on sample data in `data/` before marking a task done.
- Report exact commands run and any gaps found.

## 3. Model Routing
- Use Gemini 4 Neon (High) for specs and architecture decisions.
- Use Gemini 4 Neon (Medium) for coding, edits, and tests.
- Filter data with plain Python rules before calling any AI API.

## 4. Safety Rules
- Never store API keys or secrets in code or commit them to Git.
- Never auto-send emails; only draft text for human review.
- Keep live AI calls capped per session so free-tier limits are never breached.
