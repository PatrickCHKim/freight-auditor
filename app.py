"""Streamlit dashboard for the Freight Quote & Invoice Auditor."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st

from src.ai_advisor import (
    MAX_LIVE_AI_RUNS_PER_SESSION,
    MODEL_ID,
    EmailDraft,
    ShortlistAnalysisResult,
    compare_shortlist,
    draft_outreach_email,
)
from src.filter_quotes import audit_quotes, load_quotes_csv

DEFAULT_SAMPLE_CSV = Path(__file__).resolve().parent / "data" / "sample_quotes.csv"


def _get_gemini_api_key() -> str:
    """Read GEMINI_API_KEY strictly from Streamlit secrets or environment variables."""
    try:
        secret_val = st.secrets.get("GEMINI_API_KEY", "")
        if secret_val and str(secret_val).strip():
            return str(secret_val).strip()
    except Exception:
        pass
    return os.getenv("GEMINI_API_KEY", "").strip()


def _init_session_state() -> None:
    if "live_ai_runs" not in st.session_state:
        st.session_state["live_ai_runs"] = 0
    if "live_shortlist_result" not in st.session_state:
        st.session_state["live_shortlist_result"] = None
    if "live_email_drafts" not in st.session_state:
        st.session_state["live_email_drafts"] = {}


def _remaining_live_runs() -> int:
    used = int(st.session_state.get("live_ai_runs", 0))
    return max(0, MAX_LIVE_AI_RUNS_PER_SESSION - used)


def _record_live_run() -> None:
    st.session_state["live_ai_runs"] = min(
        MAX_LIVE_AI_RUNS_PER_SESSION,
        int(st.session_state.get("live_ai_runs", 0)) + 1,
    )


def _load_uploaded_csv(uploaded_file: Any) -> List[Dict[str, Any]]:
    """Persist uploaded CSV briefly to a temp file and parse via src/filter_quotes.load_quotes_csv."""
    raw_bytes = uploaded_file.getvalue()
    with tempfile.NamedTemporaryFile(mode="wb", suffix=".csv", delete=False) as tmp:
        tmp.write(raw_bytes)
        tmp_path = Path(tmp.name)
    try:
        return load_quotes_csv(tmp_path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _format_eur(val: Optional[float]) -> str:
    return "N/A" if val is None else f"€{val:,.2f}"


def _format_flag_badges_text(flags: List[Dict[str, Any]]) -> str:
    if not flags:
        return "✅ Clean"
    badges: List[str] = []
    for flag in flags:
        tier = flag.get("tier", "")
        code = flag.get("code", "")
        if tier == "Tier 1":
            badges.append(f"🔴 {code}")
        elif tier == "Pricing":
            badges.append(f"🟠 {code}")
        else:
            badges.append(f"🟡 {code}")
    return " | ".join(badges)


def _format_status_badge(status: str) -> str:
    mapping = {
        "shortlisted": "🟢 Shortlisted",
        "flagged": "🟠 Flagged",
        "rejected": "🔴 Rejected",
        "not_shortlisted": "⚪ Not Shortlisted",
    }
    return mapping.get(status, status)


def _build_comparison_dataframe(quotes: List[Dict[str, Any]]) -> pd.DataFrame:
    rows = []
    for q in quotes:
        inv_var = q.get("invoice_variance_eur")
        inv_pct = q.get("invoice_variance_pct")
        if inv_var is None:
            inv_var_str = "—"
        elif abs(inv_var) < 0.01:
            inv_var_str = "€0.00 (0.0%)"
        else:
            inv_var_str = f"{inv_var:+,.2f} € ({inv_pct:+.1f}%)"

        rows.append(
            {
                "Status": _format_status_badge(q.get("status", "")),
                "Quote ID": q.get("quote_id", ""),
                "Carrier": q.get("carrier", ""),
                "Lane": q.get("lane", ""),
                "Incoterms": q.get("incoterms") or "—",
                "Transit (d)": q.get("transit_days"),
                "Orig. Currency": q.get("currency", ""),
                "Base (EUR)": q.get("base_freight_eur"),
                "Surcharges (EUR)": q.get("total_surcharges_eur"),
                "Total Quoted (EUR)": q.get("total_quoted_eur"),
                "Invoice Variance": inv_var_str,
                "Score": q.get("score", 0),
                "Red Flags": _format_flag_badges_text(q.get("flags", [])),
            }
        )
    return pd.DataFrame(rows)


def main() -> None:
    st.set_page_config(
        page_title="Freight Quote & Invoice Auditor",
        page_icon="🚚",
        layout="wide",
    )
    _init_session_state()

    st.title("🚚 Freight Quote & Invoice Auditor")
    st.caption(
        "Filter-First deterministic auditing for multi-currency EU road freight (EV / ADR Class 9) "
        "— only top shortlisted quotes are sent to Gemini AI."
    )

    # --- Sidebar Controls ---
    with st.sidebar:
        st.header("⚙️ Controls")

        demo_mode = st.toggle(
            "Demo Mode (Zero API Calls)",
            value=True,
            help=(
                "ON: Uses pre-saved AI shortlist analysis & deterministic email drafts with zero API calls. "
                "OFF: Enables Live AI Mode using GEMINI_API_KEY (capped at 3 runs/session)."
            ),
        )

        if demo_mode:
            st.success("Mode: **Demo Mode** (0 live API calls)")
        else:
            api_key = _get_gemini_api_key()
            remaining = _remaining_live_runs()
            st.info(f"Mode: **Live AI Mode** (`{MODEL_ID}`)")
            st.metric(
                label="Live AI Session Budget",
                value=f"{remaining} / {MAX_LIVE_AI_RUNS_PER_SESSION} remaining",
            )
            if not api_key:
                st.warning(
                    "No `GEMINI_API_KEY` detected in `st.secrets` or environment variables. "
                    "Live calls will fall back cleanly until a key is configured."
                )
            elif remaining == 0:
                st.error("Session cap reached (3/3 live AI runs used). Switch to Demo Mode or start a new session.")

        st.divider()
        st.subheader("📂 Quote Data Source")
        uploaded_file = st.file_uploader(
            "Upload custom carrier quotes CSV",
            type=["csv"],
            help="Leave empty to audit the built-in `data/sample_quotes.csv` dataset.",
        )

        st.divider()
        st.subheader("📏 Audit Thresholds")
        max_transit_days = st.number_input(
            "Max Transit SLA (days)",
            min_value=1,
            max_value=14,
            value=3,
            step=1,
        )
        use_budget_cap = st.checkbox("Enforce Budget Cap (EUR)", value=False)
        budget_cap_eur: Optional[float] = None
        if use_budget_cap:
            budget_cap_eur = float(
                st.number_input(
                    "Budget Cap (EUR)",
                    min_value=100.0,
                    max_value=50000.0,
                    value=2600.0,
                    step=50.0,
                )
            )
        st.caption("Outlier threshold: **>20% above lane median EUR** (fixed deterministic rule).")

    # --- Load & Audit Quotes (Always Deterministic First) ---
    try:
        if uploaded_file is not None:
            raw_quotes = _load_uploaded_csv(uploaded_file)
            source_label = f"Uploaded CSV: `{uploaded_file.name}` ({len(raw_quotes)} quotes)"
        else:
            raw_quotes = load_quotes_csv(DEFAULT_SAMPLE_CSV)
            source_label = f"Default Sample: `data/sample_quotes.csv` ({len(raw_quotes)} quotes)"
    except Exception as exc:
        st.error(f"Failed to load CSV quotes: {exc}")
        st.stop()

    if not raw_quotes:
        st.warning("No quote rows found in the provided CSV.")
        st.stop()

    report = audit_quotes(
        raw_quotes,
        max_transit_days=int(max_transit_days),
        budget_cap_eur=budget_cap_eur,
    )

    all_quotes: List[Dict[str, Any]] = report["all_quotes"]
    shortlisted: List[Dict[str, Any]] = report["shortlisted"]
    flagged: List[Dict[str, Any]] = report["flagged"]
    fx_info: Dict[str, Any] = report["fx"]

    # Source & FX status bar
    fx_badge = (
        f"🟢 Live Frankfurter v2 FX ({fx_info['date']})"
        if fx_info["source"] == "live"
        else f"🟡 Offline Static FX Fallback ({fx_info['date']})"
    )
    st.caption(f"**Data:** {source_label}  |  **FX:** {fx_badge}  |  **Audit Date:** {report['audit_date']}")

    # --- Top KPI Row ---
    tier1_count = sum(q.get("tier1_flag_count", 0) for q in all_quotes)
    overcharge_total = sum(
        q["invoice_variance_eur"]
        for q in all_quotes
        if "INVOICE_OVERCHARGE" in q.get("flag_codes", []) and q.get("invoice_variance_eur")
    )
    leader = shortlisted[0] if shortlisted else None

    kpi1, kpi2, kpi3, kpi4 = st.columns(4)
    kpi1.metric("Quotes Audited", len(all_quotes), f"{len(shortlisted)} shortlisted")
    kpi2.metric("Tier 1 Critical Flags", tier1_count, f"{len(flagged)} quotes flagged")
    kpi3.metric("Invoice Overcharges Detected", _format_eur(overcharge_total))
    kpi4.metric(
        "Shortlist Leader",
        leader["carrier"] if leader else "None",
        f"{_format_eur(leader['total_quoted_eur'])} ({leader['score']}/100)" if leader else "No eligible quotes",
    )

    # --- Section 1: Normalized EUR Comparison Table ---
    st.subheader("1. Normalized EUR Comparison Table & Red-Flag Audit")
    comparison_df = _build_comparison_dataframe(all_quotes)
    st.dataframe(
        comparison_df,
        width="stretch",
        hide_index=True,
        column_config={
            "Base (EUR)": st.column_config.NumberColumn(format="€%.2f"),
            "Surcharges (EUR)": st.column_config.NumberColumn(format="€%.2f"),
            "Total Quoted (EUR)": st.column_config.NumberColumn(format="€%.2f"),
            "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d/100"),
        },
    )

    if report["lane_medians_eur"]:
        median_text = "  |  ".join(
            f"**{lane}**: {_format_eur(val)}" for lane, val in report["lane_medians_eur"].items()
        )
        st.caption(f"Lane Median Benchmark (EUR): {median_text}")

    # --- Section 2: Cost Breakdown & Score Audit ---
    st.subheader("2. EUR Cost Breakdown & Score Penalties")
    col_chart, col_scores = st.columns([3, 2])

    with col_chart:
        chart_rows = []
        for q in all_quotes:
            if q.get("total_quoted_eur") is None:
                continue
            chart_rows.append(
                {
                    "Carrier": f"{q['quote_id']} {q['carrier']}",
                    "Base Freight": q.get("base_freight_eur") or 0.0,
                    "Fuel": q.get("fuel_surcharge_eur") or 0.0,
                    "ADR Hazmat": q.get("adr_hazmat_fee_eur") or 0.0,
                    "Tolls": q.get("toll_fee_eur") or 0.0,
                    "Handling": q.get("handling_fee_eur") or 0.0,
                    "Other (Unitemized)": q.get("other_surcharges_eur") or 0.0,
                }
            )
        if chart_rows:
            chart_df = pd.DataFrame(chart_rows).set_index("Carrier")
            st.bar_chart(chart_df, horizontal=True)
        else:
            st.info("No complete EUR-normalized quotes available to chart.")

    with col_scores:
        st.markdown("**Score Breakdown (Starts at 100 pts)**")
        for q in all_quotes:
            flags = q.get("flags", [])
            label = f"{_format_status_badge(q['status'])} | {q['quote_id']} — {q['carrier']} ({q['score']}/100)"
            with st.expander(label, expanded=bool(flags and q["tier1_flag_count"] > 0)):
                if not flags:
                    st.success("No deterministic red flags triggered (100/100).")
                else:
                    for flag in flags:
                        tier = flag["tier"]
                        icon = "🔴" if tier == "Tier 1" else ("🟠" if tier == "Pricing" else "🟡")
                        st.markdown(
                            f"{icon} **[{tier}] `{flag['code']}` (-{flag['penalty']} pts):** {flag['message']}"
                        )

    # --- Section 3: AI Shortlist Comparison (Shortlisted Quotes Only) ---
    st.divider()
    st.subheader("3. AI Shortlist Comparison (Top Shortlisted Quotes Only)")
    st.caption(
        f"Filter-First gate active: only the **{len(shortlisted)} shortlisted quotes** "
        f"(out of {len(all_quotes)} total) are eligible for Gemini comparison."
    )

    if demo_mode:
        analysis_result: ShortlistAnalysisResult = compare_shortlist(shortlisted, live=False)
        st.info("Showing **Demo Mode** pre-saved shortlist analysis (zero API calls).")
        st.markdown(analysis_result.summary_markdown)
    else:
        remaining = _remaining_live_runs()
        run_btn = st.button(
            f"✨ Run Live Gemini Shortlist Comparison ({remaining}/{MAX_LIVE_AI_RUNS_PER_SESSION} left)",
            disabled=(remaining == 0 or not shortlisted),
            type="primary",
        )
        if run_btn:
            api_key = _get_gemini_api_key()
            with st.spinner(f"Calling Gemini (`{MODEL_ID}`) on top {len(shortlisted)} shortlisted quotes..."):
                res = compare_shortlist(
                    shortlisted,
                    live=True,
                    api_key=api_key,
                    model_id=MODEL_ID,
                )
            if res.used_live_call:
                _record_live_run()
            st.session_state["live_shortlist_result"] = res

        cached_res: Optional[ShortlistAnalysisResult] = st.session_state.get("live_shortlist_result")
        if cached_res is not None:
            if cached_res.error:
                st.warning(cached_res.error)
            else:
                st.success(f"Live Gemini analysis generated using `{cached_res.model}`.")
            st.markdown(cached_res.summary_markdown)
        else:
            st.info(
                "Click **Run Live Gemini Shortlist Comparison** above to analyze the top shortlisted quotes, "
                "or toggle **Demo Mode** ON to view pre-saved analysis."
            )

    # --- Section 4: Clarification & Negotiation Email Drafts ---
    st.divider()
    st.subheader("4. Carrier Clarification & Negotiation Email Drafts")
    st.warning(
        "🛡️ **Safety Guardrail:** Drafts are generated strictly for human review and manual copy/send. "
        "This app **never** sends emails automatically."
    )

    if not flagged:
        st.success("All quotes passed without flags — no carrier clarification emails needed.")
    else:
        flagged_options = {
            f"{q['quote_id']} — {q['carrier']} ({len(q['flags'])} flags | Score {q['score']}/100)": q
            for q in flagged
        }
        selected_label = st.selectbox(
            "Select a flagged quote to review its email draft:",
            options=list(flagged_options.keys()),
        )
        selected_quote = flagged_options[selected_label]
        selected_qid = selected_quote["quote_id"]

        st.markdown(f"**Triggered Flags:** {_format_flag_badges_text(selected_quote['flags'])}")

        if demo_mode:
            draft: EmailDraft = draft_outreach_email(selected_quote, live=False)
        else:
            remaining = _remaining_live_runs()
            polish_btn = st.button(
                f"✨ Draft / Polish Email with Gemini ({remaining}/{MAX_LIVE_AI_RUNS_PER_SESSION} left)",
                disabled=(remaining == 0),
                key=f"polish_btn_{selected_qid}",
            )
            if polish_btn:
                api_key = _get_gemini_api_key()
                with st.spinner(f"Drafting outreach email with Gemini (`{MODEL_ID}`)..."):
                    live_draft = draft_outreach_email(
                        selected_quote,
                        live=True,
                        api_key=api_key,
                        model_id=MODEL_ID,
                    )
                if live_draft.used_live_call:
                    _record_live_run()
                st.session_state["live_email_drafts"][selected_qid] = live_draft

            draft = st.session_state["live_email_drafts"].get(selected_qid) or draft_outreach_email(
                selected_quote, live=False
            )
            if draft.error:
                st.warning(draft.error)
            elif draft.mode == "live":
                st.success(f"Live Gemini draft generated using `{draft.model}`.")

        edited_subject = st.text_input(
            "Email Subject (editable)",
            value=draft.subject,
            key=f"subj_{selected_qid}_{draft.mode}",
        )
        edited_body = st.text_area(
            "Email Body (editable — copy manually to your email client)",
            value=draft.body,
            height=280,
            key=f"body_{selected_qid}_{draft.mode}",
        )
        with st.expander("📋 Copy-Ready Plain Text"):
            st.code(f"Subject: {edited_subject}\n\n{edited_body}", language="text")


if __name__ == "__main__":
    main()
