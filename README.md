# 🚚 Freight Quote & Invoice Auditor

> **Live App:** [Launch Streamlit Dashboard (Freight Auditor)](https://freight-auditor-knjwyqnepnxwac5aamtczh.streamlit.app/)

A Python and Streamlit decision-support tool that audits multi-currency road freight quotes and carrier invoices—built for European EV / lithium-ion battery (ADR Class 9) transport corridors.

---

## What Supply Chain Problem It Solves

Logistics and procurement teams routinely compare carrier quotes that arrive in different currencies, bury extra fees in fine print, omit valid road Incoterms, or get invoiced higher than originally quoted.

Reviewing these manually in spreadsheets is slow and easy to get wrong—while sending every raw quote directly to an AI model wastes API quota and invites inconsistent math. This tool solves both problems with a **Filter-First** design: plain Python handles all currency conversion, invoice auditing, and red-flag scoring first, and AI is reserved strictly for comparing the top shortlisted carriers and polishing outreach emails.

---

## How the 5-Stage Pipeline Works

1. **Multi-Currency Normalization (Live FX API)**
   Loads carrier quotes (built-in sample dataset or custom CSV upload) and converts every line item—base freight, fuel, ADR hazmat, tolls, handling, misc fees, and invoiced totals—into **EUR** using the free [Frankfurter v2 exchange-rate API](https://api.frankfurter.dev/v2/rates?base=EUR), with a built-in static fallback if offline.

2. **Deterministic Filter-First Rules (Zero AI Cost)**
   Before any AI call is made, Python scores each quote from **0 to 100** and surfaces clear red flags:
   - **Critical (Tier 1):** Invoice overcharges (>2% and >€25 over quote), non-all-in surcharge clauses in notes (`TBD`, `at cost`, `waiting time`), surcharges exceeding 25% of base freight, unitemized "other" fees, or missing required fields (blocked from shortlist).
   - **Compliance & SLA (Tier 2):** Missing or maritime-only Incoterms (e.g., `FOB` on road freight), expired validity dates, and transit times exceeding the lane SLA.
   - **Pricing Benchmarks:** Quotes priced more than **20% above the lane median** in EUR (plus an optional budget cap).

3. **Shortlist Comparison (3-Model Gemini Fallback Chain)**
   Only the **top 3 eligible quotes** are sent to Google Gemini to weigh total landed cost, transit time, FX exposure, and compliance risk. Live calls run through a resilient 3-model chain—`gemini-helium` → `gemini-3.8-flash` → `gemini-3.5-flash-lite`—with a 30-second timeout per request, automatic fallback on rate limits or temporary outages, and a hard **3 live runs per session** cap.

4. **Interactive Streamlit Dashboard**
   Opens in **Demo Mode** by default (zero API keys required) so recruiters and stakeholders can explore the full workflow immediately:
   - Executive KPI summary (quotes audited, critical flags, invoice overcharges detected, shortlist leader)
   - Normalized EUR comparison table with color-coded red-flag badges and score bars
   - Stacked EUR cost breakdown chart and expandable per-quote penalty breakdown
   - One-click toggle to **Live AI Mode** when a `GEMINI_API_KEY` is configured

5. **Human-Reviewed Outreach Drafts (Never Auto-Sent)**
   Automatically drafts concise clarification, rate-negotiation, or credit-note emails for every flagged carrier, citing exact EUR variances and missing terms. Drafts are editable and copy-ready for human review—the app **never** sends emails automatically.

---

## Project Structure

```text
freight-auditor/
├── app.py                  # Streamlit dashboard (Demo Mode + Live AI Mode)
├── src/
│   ├── currency.py         # Frankfurter v2 FX client + offline fallback
│   ├── filter_quotes.py    # Deterministic scoring, red flags, invoice check, shortlister
│   └── ai_advisor.py       # 3-model Gemini fallback chain + outreach draft generator
├── data/
│   └── sample_quotes.csv   # Sample EU EV/battery road freight quotes with planted traps
└── requirements.txt
```

---

## Run Locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

- **Demo Mode** works out of the box with no API key.
- To enable **Live AI Mode**, set `GEMINI_API_KEY` as an environment variable or in `.streamlit/secrets.toml` (ignored by Git).
