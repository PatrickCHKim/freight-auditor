# Freight Quote & Invoice Auditor — Specification (`SPEC.md`)

## 1. Goal & Data Flow

Build a portfolio-ready **Freight Quote & Invoice Auditor** in Python + Streamlit tailored to **EU road freight for EV / lithium-ion battery truck transport (ADR Class 9)**. Supply chain teams receive multi-currency carrier quotes (CSV spreadsheets or raw email text) and invoices containing hidden ADR/toll fees, missing Incoterms, expired rates, or overbilled invoices. The app applies **Filter First** deterministic Python auditing before invoking Gemini AI on only the top shortlisted quotes.

### End-to-End Pipeline (Mapped to `.agents/skills/`)

```text
[1. collect-quotes]  CSV upload / plain-text paste / Demo Mode data
         │           Parse into unified schema + convert to EUR via Frankfurter v2 API (with offline fallback)
         ▼
[2. filter-quotes]   Plain-Python deterministic audit (ZERO AI calls)
         │           Tier 1 & Tier 2 red flags + invoice variance + >20% lane-median outlier check + 0–100 score
         │           ├──► Top 3 eligible quotes ──► [3. compare-shortlist] Gemini trade-off analysis (or Demo cache)
         │           └──► Flagged quotes        ──► [4. draft-outreach]    Deterministic email drafts (+ optional Gemini polish)
         ▼
[5. build-dashboard] Streamlit UI (`app.py`): KPIs, comparison table, EUR cost breakdown, AI shortlist, copy-ready drafts
```

### Target Folder Map (per `AGENTS.md`)

- `app.py` — Streamlit web UI (decoupled from business logic)
- `src/` — Core modules:
  - `src/fx.py` — Frankfurter v2 FX client + offline fallback rates
  - `src/parser.py` — CSV & plain-text quote parsers into normalized records
  - `src/auditor.py` — Deterministic red-flag rules, invoice variance check, scoring, and top-3 shortlisting
  - `src/ai_advisor.py` — Gemini shortlist comparison + Demo Mode pre-baked fallback + 3-call cap helper
  - `src/outreach.py` — Deterministic clarification/dispute email templates + optional Gemini polish (never auto-sent)
- `data/` — Demo Mode EU EV/battery carrier quotes (`sample_ev_road_quotes.csv`, `sample_text_quote.txt`, `demo_ai_summary.json`)

---

## 2. Exact Input Schemas

### A. CSV Input Schema

All monetary fields are entered in the row's `currency`. Itemized surcharge columns are required in the schema so hidden/unitemized fees are auditable.

| Column | Type | Required | Description | Example |
| :--- | :--- | :---: | :--- | :--- |
| `quote_id` | `str` | Yes | Unique quote reference ID | `Q-2026-01` |
| `carrier` | `str` | Yes | Carrier / 3PL name | `EuroVolt Logistics` |
| `lane` | `str` | Yes | Origin → Destination EU corridor | `Wroclaw, PL -> Munich, DE` |
| `equipment_type` | `str` | No | Truck / ADR specification | `FTL 13.6m ADR Class 9` |
| `incoterms` | `str` | No* | Incoterms 2020 code (*blank triggers Tier 2 flag) | `DAP` |
| `transit_days` | `int` | Yes | Quoted door-to-door transit time (days) | `2` |
| `currency` | `str` | Yes | ISO-4217 currency code (`EUR`, `PLN`, `GBP`, `CHF`, `CZK`, `HUF`, `SEK`, `USD`) | `PLN` |
| `base_freight` | `float` | Yes | Linehaul base rate | `8200.00` |
| `fuel_surcharge` | `float` | No | Diesel / BAF surcharge (defaults to `0.0`) | `650.00` |
| `adr_hazmat_fee` | `float` | No | ADR Class 9 / EV battery hazmat fee (defaults to `0.0`) | `450.00` |
| `toll_fee` | `float` | No | EU highway / Maut tolls (defaults to `0.0`) | `320.00` |
| `handling_fee` | `float` | No | Loading / tail-lift / documentation fee (defaults to `0.0`) | `150.00` |
| `other_surcharges` | `float` | No | Unitemized / misc surcharges (defaults to `0.0`; >0 triggers Tier 1 flag) | `0.00` |
| `valid_until` | `str` | No* | Quote expiration date `YYYY-MM-DD` (*blank/expired triggers Tier 2 flag) | `2027-01-15` |
| `invoiced_amount` | `float` | No | Optional total billed amount on carrier invoice (same `currency`) | `10250.00` |
| `notes` | `str` | No | Free-text carrier remarks scanned for hidden surcharge clauses | `All-in incl. ADR & tolls` |

### B. Plain-Text Quote Parser Format

`src/parser.py` also parses single or multi-block plain-text carrier quotes (delimited by `---` or blank-line blocks) using case-insensitive `Key: Value` lines into the exact same schema above.

Supported keys / aliases: `Quote ID`, `Carrier`, `Lane`, `Equipment`, `Incoterms`, `Transit Days` (`Transit`), `Currency`, `Base Freight` (`Base`), `Fuel Surcharge` (`Fuel`), `ADR Fee` (`ADR`, `Hazmat`), `Toll Fee` (`Tolls`), `Handling Fee` (`Handling`), `Other Surcharges` (`Other`, `Misc`), `Valid Until` (`Validity`), `Invoiced Amount` (`Invoiced`), `Notes`. Missing numeric surcharge fields default to `0.0`; missing required fields stay `None` so deterministic rules flag them.

### C. Normalized Audit Fields (Computed in `src/fx.py` + `src/parser.py`)

Every parsed quote retains its original values plus EUR-converted audit fields:
- `fx_rate_to_eur` (`1 EUR = rate * currency`; `1.0` for EUR), `fx_date`, `fx_source` (`"live"` or `"offline_fallback"`)
- `base_freight_eur`, `fuel_surcharge_eur`, `adr_hazmat_fee_eur`, `toll_fee_eur`, `handling_fee_eur`, `other_surcharges_eur`
- `total_surcharges_eur` = sum of all 5 surcharge columns in EUR
- `total_quoted_eur` = `base_freight_eur + total_surcharges_eur`
- `invoiced_amount_eur` (optional), `invoice_variance_eur` = `invoiced_amount_eur - total_quoted_eur`, `invoice_variance_pct`

---

## 3. Deterministic Scoring & Flagging Rules (Filter First)

All scoring and red-flag detection run in plain Python (`src/auditor.py`) **before any Gemini API call**. Each quote starts at **100 points** and deducts penalties per triggered flag (clamped to `[0, 100]`).

### Tier 1 — High Priority Red Flags (Surfaced First)

| Code | Rule / Trigger | Penalty | Notes |
| :--- | :--- | :---: | :--- |
| `MISSING_KEY_FIELDS` | Missing/empty `carrier`, `lane`, or `currency`; unsupported currency; or missing/`<= 0` `base_freight` or `transit_days`. | **-35** | **Blocks quote from AI shortlist.** |
| `INVOICE_OVERCHARGE` | `invoiced_amount` provided AND `invoice_variance_eur > max(25.0, 0.02 * total_quoted_eur)` (>2% and >€25 over quoted total). | **-25** | Captures exact overcharge in EUR and %. |
| `HIDDEN_SURCHARGE_NOTES` | `notes` (case-insensitive) contains hidden-cost triggers: `excl`, `excluding`, `not included`, `tbd`, `subject to`, `extra`, `waiting time`, `demurrage`, `detention`, `additional`, `plus toll`, `fuel index`, `adr fee tbd`, `at cost`. | **-20** | Flags non-all-in carrier caveats. |
| `HIGH_SURCHARGE_RATIO` | `base_freight_eur > 0` AND `(total_surcharges_eur / base_freight_eur) > 0.25` (surcharges >25% of base freight). | **-20** | Catches base-rate bait-and-switch. |
| `UNITEMIZED_FEES` | `other_surcharges_eur > 0`. | **-15** | Flags lump-sum fees lacking line-item detail. |

### Tier 2 — Medium Priority Red Flags

| Code | Rule / Trigger | Penalty | Notes |
| :--- | :--- | :---: | :--- |
| `INCOTERMS_ISSUE` | Blank `incoterms`, ambiguous (`TBD`, `Standard`, etc.), or maritime-only (`FOB`, `CFR`, `CIF`, `FAS`) misused on EU road freight. Valid road Incoterms 2020: `EXW`, `FCA`, `CPT`, `CIP`, `DAP`, `DPU`, `DDP`. | **-15** | Highlights road compliance risk. |
| `EXPIRED_QUOTE` | `valid_until` missing, invalid date format, or `< audit_date`. | **-15** | `audit_date` defaults to today (or fixed reference date in Demo Mode so samples never drift). |
| `TRANSIT_SLA_BREACH` | `transit_days > max_transit_days` (default `3` days for intra-EU EV battery corridor; configurable in UI). | **-10** | Flags slow delivery risk for EV production lines. |

### Pricing Outlier & Budget Rules

| Code | Rule / Trigger | Penalty | Notes |
| :--- | :--- | :---: | :--- |
| `PRICE_OUTLIER` | `total_quoted_eur > 1.20 * lane_median_eur` (>20% above lane median EUR, computed per `lane` across valid quotes when lane count ≥ 2). | **-20** | Core deterministic price benchmark. |
| `OVER_BUDGET` | Optional user-supplied `budget_cap_eur` is set AND `total_quoted_eur > budget_cap_eur`. | **-10** | Optional filter control in Streamlit sidebar. |

### Shortlist Gate (Before AI)

1. Exclude quotes flagged with `MISSING_KEY_FIELDS`.
2. Rank remaining quotes by: `score DESC`, then `total_quoted_eur ASC`, then `transit_days ASC`.
3. Select the **top 3** quotes as `shortlist` — only these 3 EUR-normalized, flag-annotated rows are sent to Gemini.

---

## 4. Build Tickets

### Ticket 1: Sample Data, Parsers & Currency API (`collect-quotes`)
- **Deliverables:**
  - `data/sample_ev_road_quotes.csv`: 7–8 realistic EU EV/battery truck quotes on `Wroclaw, PL -> Munich, DE` across `EUR`, `PLN`, `CHF`, `GBP`, `CZK`, including planted traps:
    - 2–3 clean/competitive quotes for the shortlist
    - 1 quote with hidden toll/ADR caveat in `notes` + unitemized `other_surcharges` (>25% surcharge ratio)
    - 1 quote with an `invoiced_amount` overcharge (>€200 / >8% above quoted rate)
    - 1 quote with maritime-misused `FOB` Incoterm + expired `valid_until` + transit SLA breach
    - 1 pricing outlier (>20% above lane median EUR)
    - 1 quote with missing key fields (`base_freight` or `transit_days` blank) to prove shortlist exclusion
  - `data/sample_text_quote.txt`: sample plain-text carrier email quote for EU EV battery transport.
  - `src/fx.py`: queries `GET https://api.frankfurter.dev/v2/rates?base=EUR` (parses JSON array of `{date, base, quote, rate}`; converts `amount_eur = amount / rate`, with `EUR = 1.0`). Uses short timeout, in-memory cache, and clean static offline fallback rates (`EUR, PLN, GBP, CHF, CZK, HUF, SEK, USD`) returning `fx_source` (`"live"` vs `"offline_fallback"`).
  - `src/parser.py`: parses CSV files and plain-text quotes into the unified schema and applies EUR conversion via `src/fx.py`.
- **Verification:** `python -m py_compile src/fx.py src/parser.py` + test run parsing both files in `data/` and verifying EUR conversions and offline fallback.

### Ticket 2: Deterministic Filter, Invoice Variance & Scoring Engine (`filter-quotes`)
- **Deliverables:**
  - `src/auditor.py`: implements all Tier 1 flags, Tier 2 flags, `PRICE_OUTLIER` (>20% above per-lane median EUR), optional `OVER_BUDGET`, invoice variance calculation, 0–100 scoring, and top-3 shortlist selection.
  - Supports configurable `max_transit_days` (default `3`), optional `budget_cap_eur`, and `audit_date` (for deterministic testing / Demo Mode).
- **Verification:** `python -m py_compile src/auditor.py` + test script against `data/sample_ev_road_quotes.csv` and `data/sample_text_quote.txt` asserting every planted trap triggers its exact flag code, priority tier, penalty, and expected top-3 shortlist.

### Ticket 3: Gemini AI Shortlist Comparison & Outreach Drafts (`compare-shortlist`, `draft-outreach`)
- **Deliverables:**
  - `src/ai_advisor.py`:
    - Loads `GEMINI_API_KEY` exclusively from environment variables or Streamlit secrets (never hardcoded).
    - Accepts **only the top-3 shortlisted quotes** (normalized EUR breakdown + deterministic flags) and prompts Gemini (`google-genai`) for a concise structured trade-off summary weighing total landed cost, transit time, ADR/Incoterm risk, and a clear carrier recommendation.
    - Enforces a strict **3 live calls/session** budget guard and falls back cleanly to `data/demo_ai_summary.json` in Demo Mode (zero API key required).
  - `src/outreach.py`:
    - Deterministic Python email templates per flagged quote referencing carrier name, quote ID, lane, exact EUR discrepancies (invoice overcharge, unitemized fees, hidden surcharge notes, Incoterms, expired date, or >20% outlier gap), and clear requested action (itemized breakdown, credit note, or revised rate).
    - Optional Gemini polish action that shares the same 3-call session cap.
    - **Never auto-sends emails** (draft text only for human copy/review).
  - `data/demo_ai_summary.json`: realistic pre-baked AI shortlist summary matching the Demo Mode dataset.
- **Verification:** `python -m py_compile src/ai_advisor.py src/outreach.py` + offline/Demo test generating shortlist summary and email drafts for all flagged quotes in `data/`.

### Ticket 4: Streamlit Dashboard with Recruiter Demo Mode & Session Limits (`build-dashboard`)
- **Deliverables:**
  - `app.py`, `requirements.txt`, `.env.example` (placeholder key only, never real secrets).
  - **Zero-Setup Recruiter Demo Mode** (enabled by default on load):
    - Loads EU EV/battery sample CSV + optional toggle to include `sample_text_quote.txt`, displays FX status badge (`Live Frankfurter v2` vs `Offline Fallback`), and shows pre-baked AI shortlist recommendation + ready-to-copy outreach drafts with zero API keys needed.
  - **Sidebar Controls:**
    - Input mode selector: `Demo Mode (EU EV Battery Road)` / `Upload CSV` / `Paste Plain-Text Quote`
    - Audit thresholds: `Max Transit SLA (days)` (default `3`), optional `Budget Cap (EUR)`, `Outlier Threshold` (20% above lane median displayed)
    - Live AI session tracker: `Live AI Calls: X / 3 remaining` (stored in `st.session_state`; buttons disable cleanly at `0 / 3`)
  - **Main Dashboard Views:**
    - Top KPI row: Quotes Audited, Tier 1 Critical Flags, Invoice Overcharges Detected (€), Recommended Shortlist Leader
    - Comparison Table: sorted by deterministic score / EUR landed cost, with color-coded Tier 1 (Critical) and Tier 2 (Warning) flag badges and invoice variance column
    - Cost Breakdown View: stacked EUR breakdown per quote (`base_freight_eur` vs. itemized surcharges vs. `invoiced_amount_eur`)
    - AI Shortlist Comparison Panel: top-3 comparison table + Gemini trade-off recommendation (Demo pre-baked by default; "Run Live Gemini Comparison" button when API key is configured and budget > 0)
    - Outreach Drafts Panel: quote selector for flagged carriers, editable subject & body text areas, optional "Polish with Gemini" button (within 3-call cap), and explicit **"Draft only — copy and send manually"** guardrail banner.
- **Verification:** `python -m py_compile app.py` + headless verification confirming all modules import cleanly and render against `data/`.
