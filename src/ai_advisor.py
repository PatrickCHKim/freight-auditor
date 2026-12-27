"""Gemini AI advisor for shortlisted freight quote comparison and flagged-quote outreach drafts.

Safety & Cost Controls:
- Only pre-filtered, EUR-normalized shortlisted quotes from ``src/filter_quotes.py`` are sent to Gemini.
- API keys are loaded strictly from caller/environment/Streamlit secrets (never hardcoded).
- Never sends emails; generates editable draft text strictly for human review.
- Falls back cleanly with a clear error message if offline, rate-limited, or unconfigured.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types
except ImportError:  # pragma: no cover - allows clean import before pip install google-genai
    genai = None  # type: ignore[assignment]
    genai_errors = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

MODEL_CHAIN: List[str] = [
    "gemini-helium",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
]
MODEL_ID: str = os.getenv("GEMINI_MODEL_ID", MODEL_CHAIN[0])
GEMINI_TIMEOUT_MS: int = 30_000
MAX_LIVE_AI_RUNS_PER_SESSION: int = 3


class GeminiChainExhaustedError(RuntimeError):
    """Raised when every model in MODEL_CHAIN fails."""

    def __init__(self, tried_models: Sequence[str], last_error: Exception) -> None:
        self.tried_models = list(tried_models)
        self.last_error = last_error
        super().__init__(
            f"All Gemini models failed (tried: {', '.join(self.tried_models)}): {last_error}"
        )


@dataclass(frozen=True)
class ShortlistAnalysisResult:
    """Structured result for shortlist comparison."""

    summary_markdown: str
    mode: str  # "demo", "live", or "fallback"
    model: str
    error: Optional[str] = None
    used_live_call: bool = False


@dataclass(frozen=True)
class EmailDraft:
    """Editable clarification or negotiation email draft (never auto-sent)."""

    quote_id: str
    carrier: str
    lane: str
    subject: str
    body: str
    flag_codes: List[str]
    mode: str  # "demo", "live", or "fallback"
    model: str
    error: Optional[str] = None
    used_live_call: bool = False


def _fmt_eur(value: Optional[float]) -> str:
    if value is None:
        return "N/A"
    return f"€{value:,.2f}"


def _serialize_shortlisted_quote(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Extract only normalized, relevant fields from a shortlisted quote for Gemini."""
    return {
        "quote_id": quote.get("quote_id"),
        "carrier": quote.get("carrier"),
        "lane": quote.get("lane"),
        "equipment_type": quote.get("equipment_type"),
        "incoterms": quote.get("incoterms"),
        "transit_days": quote.get("transit_days"),
        "original_currency": quote.get("currency"),
        "base_freight_eur": quote.get("base_freight_eur"),
        "fuel_surcharge_eur": quote.get("fuel_surcharge_eur"),
        "adr_hazmat_fee_eur": quote.get("adr_hazmat_fee_eur"),
        "toll_fee_eur": quote.get("toll_fee_eur"),
        "handling_fee_eur": quote.get("handling_fee_eur"),
        "other_surcharges_eur": quote.get("other_surcharges_eur"),
        "total_surcharges_eur": quote.get("total_surcharges_eur"),
        "total_quoted_eur": quote.get("total_quoted_eur"),
        "invoiced_amount_eur": quote.get("invoiced_amount_eur"),
        "invoice_variance_eur": quote.get("invoice_variance_eur"),
        "valid_until": quote.get("valid_until"),
        "audit_score": quote.get("score"),
        "flags": quote.get("flags", []),
        "notes": quote.get("notes", ""),
    }


def _serialize_flagged_quote(quote: Dict[str, Any]) -> Dict[str, Any]:
    """Extract normalized audit findings for a single flagged quote."""
    return {
        "quote_id": quote.get("quote_id"),
        "carrier": quote.get("carrier"),
        "lane": quote.get("lane"),
        "incoterms": quote.get("incoterms"),
        "transit_days": quote.get("transit_days"),
        "original_currency": quote.get("currency"),
        "total_quoted_eur": quote.get("total_quoted_eur"),
        "total_surcharges_eur": quote.get("total_surcharges_eur"),
        "other_surcharges_eur": quote.get("other_surcharges_eur"),
        "invoiced_amount_eur": quote.get("invoiced_amount_eur"),
        "invoice_variance_eur": quote.get("invoice_variance_eur"),
        "lane_median_eur": quote.get("lane_median_eur"),
        "valid_until": quote.get("valid_until"),
        "audit_score": quote.get("score"),
        "flags": quote.get("flags", []),
        "notes": quote.get("notes", ""),
    }


def _is_timeout_error(exc: Exception) -> bool:
    """Return True if the exception represents a client or gateway timeout."""
    if isinstance(exc, TimeoutError):
        return True
    name = type(exc).__name__.lower()
    lowered = str(exc).lower()
    return (
        "timeout" in name
        or "timeout" in lowered
        or "timed out" in lowered
        or "deadline_exceeded" in lowered
        or "deadline exceeded" in lowered
        or "504" in lowered
    )


def _is_thinking_config_error(exc: Exception) -> bool:
    """Return True if a model rejected ThinkingConfig / thinking_level."""
    lowered = str(exc).lower()
    return (
        "thinking_config" in lowered
        or "thinkingconfig" in lowered
        or "thinking_level" in lowered
        or "thinkinglevel" in lowered
        or ("thinking" in lowered and ("not supported" in lowered or "unsupported" in lowered or "invalid" in lowered or "400" in lowered))
    )


def _is_rate_limit_error(exc: Exception) -> bool:
    """Return True if the exception indicates HTTP 429 / quota / rate limiting."""
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status_code == 429:
        return True
    lowered = str(exc).lower()
    return "429" in lowered or "resource_exhausted" in lowered or "quota" in lowered or "rate limit" in lowered


def _is_server_error(exc: Exception) -> bool:
    """Return True if the exception is a Gemini ServerError (e.g., 503 UNAVAILABLE)."""
    server_error_cls = getattr(genai_errors, "ServerError", None) if genai_errors is not None else None
    if server_error_cls is not None and isinstance(exc, server_error_cls):
        return True
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(status_code, int) and 500 <= status_code < 600:
        return True
    name = type(exc).__name__.lower()
    lowered = str(exc).lower()
    return (
        "servererror" in name
        or "503" in lowered
        or "unavailable" in lowered
        or "overloaded" in lowered
        or "500" in lowered
        or "502" in lowered
    )


def _should_fallback_to_next_model(exc: Exception) -> bool:
    """Return True if we should immediately advance to the next model in MODEL_CHAIN."""
    if _is_timeout_error(exc) or _is_server_error(exc) or _is_rate_limit_error(exc):
        return True
    client_error_cls = getattr(genai_errors, "ClientError", None) if genai_errors is not None else None
    if client_error_cls is not None and isinstance(exc, client_error_cls):
        if _is_rate_limit_error(exc):
            return True
        lowered = str(exc).lower()
        if "404" in lowered or "not found" in lowered:
            return True
    return False


def _classify_single_error(exc: Exception) -> str:
    """Return a short reason string for a single Gemini exception."""
    text = str(exc)
    lowered = text.lower()
    if _is_rate_limit_error(exc):
        return "rate limit or free-tier quota reached (HTTP 429 / RESOURCE_EXHAUSTED)"
    if _is_server_error(exc):
        return "Gemini service temporarily unavailable (5xx ServerError / 503 UNAVAILABLE)"
    if _is_timeout_error(exc):
        return f"request timed out after {GEMINI_TIMEOUT_MS // 1000}s"
    if (
        "api_key" in lowered
        or "api key" in lowered
        or "401" in lowered
        or "403" in lowered
        or "permission" in lowered
        or "unauthenticated" in lowered
    ):
        return "API authentication failed — verify GEMINI_API_KEY in Streamlit secrets or environment variables"
    if (
        "connection" in lowered
        or "network" in lowered
        or "dns" in lowered
        or "name or service" in lowered
        or "offline" in lowered
    ):
        return "unable to reach Gemini API (network offline or unreachable)"
    if "not found" in lowered or "404" in lowered:
        return "requested Gemini model was not found for this API key"
    return f"{type(exc).__name__}: {text}"


def _classify_gemini_error(exc: Exception) -> str:
    """Return a concise, human-friendly error message for Gemini API failures."""
    if isinstance(exc, GeminiChainExhaustedError):
        tried = ", ".join(exc.tried_models)
        reason = _classify_single_error(exc.last_error)
        return (
            f"All Gemini models failed (tried: {tried}). Last error: {reason}. "
            "Showing deterministic fallback instead."
        )
    reason = _classify_single_error(exc)
    return f"Gemini API call failed ({reason}). Showing deterministic fallback instead."


def _build_generation_config(use_thinking: bool = True) -> Any:
    """Build GenerateContentConfig with LOW thinking level for fast responses."""
    if types is None or not use_thinking:
        return None
    return types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(
            thinking_level=types.ThinkingLevel.LOW,
        ),
    )


def _resolve_model_chain(
    model_id: str,
    model_chain: Optional[Sequence[str]] = None,
) -> List[str]:
    """Build an ordered, deduplicated list of models starting with `model_id`."""
    base_chain = list(model_chain) if model_chain is not None else list(MODEL_CHAIN)
    ordered: List[str] = []
    for candidate in [model_id, *base_chain]:
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    return ordered


def _call_gemini(
    prompt: str,
    api_key: str,
    model_id: str = MODEL_ID,
    model_chain: Optional[Sequence[str]] = None,
) -> Tuple[str, str]:
    """Loop through MODEL_CHAIN with a 30s timeout and LOW thinking config.

    - If a model rejects ThinkingConfig, retries that same model without thinking_config.
    - On ServerError (e.g. 503), ClientError rate limits (429), or timeouts, advances
      immediately to the next model in the chain.
    - Returns ``(response_text, actual_model_used)``.
    - Raises ``GeminiChainExhaustedError`` if all models in the chain fail.
    """
    if genai is None or types is None:
        raise RuntimeError(
            "The 'google-genai' package is not installed. Run `pip install google-genai` to enable Live AI Mode."
        )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS),
    )

    def _invoke(target_model: str, use_thinking: bool) -> str:
        config = _build_generation_config(use_thinking=use_thinking)
        kwargs: Dict[str, Any] = {
            "model": target_model,
            "contents": prompt,
        }
        if config is not None:
            kwargs["config"] = config
        response = client.models.generate_content(**kwargs)
        text = getattr(response, "text", None)
        if not text or not text.strip():
            raise ValueError(f"Gemini model '{target_model}' returned an empty response.")
        return text.strip()

    chain = _resolve_model_chain(model_id, model_chain=model_chain)
    tried_models: List[str] = []
    last_error: Optional[Exception] = None

    for candidate_model in chain:
        tried_models.append(candidate_model)
        try:
            return _invoke(candidate_model, use_thinking=True), candidate_model
        except Exception as exc:
            # If this model rejects ThinkingConfig, retry the same model without thinking_config
            if _is_thinking_config_error(exc):
                try:
                    return _invoke(candidate_model, use_thinking=False), candidate_model
                except Exception as retry_exc:
                    exc = retry_exc

            last_error = exc
            if _should_fallback_to_next_model(exc):
                continue
            raise

    raise GeminiChainExhaustedError(
        tried_models=tried_models,
        last_error=last_error or RuntimeError("No models available in MODEL_CHAIN."),
    )


def build_demo_shortlist_analysis(shortlisted: Sequence[Dict[str, Any]]) -> str:
    """Build a realistic pre-saved/deterministic shortlist trade-off analysis (zero API calls)."""
    if not shortlisted:
        return (
            "### Shortlist Trade-Off Analysis (Demo / Deterministic)\n\n"
            "No eligible quotes passed the deterministic filter. Resolve missing key fields "
            "before requesting an AI comparison."
        )

    leader = shortlisted[0]
    runner_up = shortlisted[1] if len(shortlisted) > 1 else None
    third = shortlisted[2] if len(shortlisted) > 2 else None

    lines = [
        "### Executive Recommendation (Demo Mode — Pre-Saved Analysis)",
        "",
        (
            f"**Recommended Primary Carrier: {leader['carrier']} (`{leader['quote_id']}`)** — "
            f"delivers the lowest normalized landed cost at **{_fmt_eur(leader.get('total_quoted_eur'))}** "
            f"with a **{leader.get('transit_days')}-day** transit window, **{leader.get('incoterms')}** terms, "
            f"and a **{leader.get('score')}/100** deterministic audit score."
        ),
        "",
        "#### Side-by-Side Trade-Offs (Shortlisted Quotes Only)",
    ]

    for idx, q in enumerate(shortlisted, start=1):
        curr = q.get("currency", "EUR")
        fx_note = "Zero FX exposure (quoted in EUR)" if curr == "EUR" else f"FX exposure ({curr} converted to EUR)"
        inv_var = q.get("invoice_variance_eur")
        if inv_var is None:
            inv_note = "No invoice submitted yet"
        elif abs(inv_var) < 0.01:
            inv_note = "Invoice matches quote (€0.00 variance)"
        else:
            inv_note = f"Invoice variance: {inv_var:+,.2f} EUR"
        lines.append(
            f"{idx}. **{q['carrier']} (`{q['quote_id']}`)** — {_fmt_eur(q.get('total_quoted_eur'))} "
            f"| {q.get('transit_days')}d transit | {q.get('incoterms')} | Score {q.get('score')}/100. "
            f"{fx_note}; {inv_note}."
        )

    lines.append("")
    lines.append("#### Risk & Operational Assessment")

    if runner_up:
        diff = (runner_up.get("total_quoted_eur") or 0.0) - (leader.get("total_quoted_eur") or 0.0)
        lines.append(
            f"- **Cost vs. Terms:** {leader['carrier']} saves **{_fmt_eur(abs(diff))}** per FTL compared to "
            f"{runner_up['carrier']} (`{runner_up['quote_id']}`). If you require full door-to-door customs/duty "
            f"coverage (`{runner_up.get('incoterms')}`) or a backup capacity slot, keep {runner_up['carrier']} as secondary."
        )
    if third:
        lines.append(
            f"- **Transit Buffer:** {third['carrier']} (`{third['quote_id']}`) meets the 3-day SLA "
            f"at {_fmt_eur(third.get('total_quoted_eur'))}, but adds extra transit time and {third.get('currency')} FX exposure."
        )

    lines.append(
        "- **Compliance & ADR Class 9:** All shortlisted carriers passed deterministic checks with clean road "
        "Incoterms, valid rate windows, and itemized ADR/toll surcharges under the 25% surcharge ratio threshold."
    )
    return "\n".join(lines)


def compare_shortlist(
    shortlisted: Sequence[Dict[str, Any]],
    *,
    live: bool = False,
    api_key: Optional[str] = None,
    model_id: str = MODEL_ID,
) -> ShortlistAnalysisResult:
    """Compare ONLY the shortlisted quotes weighing total landed cost, transit time, and risk.

    When ``live=False`` (Demo Mode), returns realistic pre-saved analysis with zero API calls.
    When ``live=True``, calls Gemini via ``google-genai`` and falls back cleanly on any error.
    """
    shortlist_list = list(shortlisted)
    demo_summary = build_demo_shortlist_analysis(shortlist_list)

    if not live:
        return ShortlistAnalysisResult(
            summary_markdown=demo_summary,
            mode="demo",
            model="demo-presaved",
            error=None,
            used_live_call=False,
        )

    if not shortlist_list:
        return ShortlistAnalysisResult(
            summary_markdown=demo_summary,
            mode="fallback",
            model=model_id,
            error="No shortlisted quotes available to send to Gemini.",
            used_live_call=False,
        )

    resolved_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        return ShortlistAnalysisResult(
            summary_markdown=demo_summary,
            mode="fallback",
            model=model_id,
            error=(
                "GEMINI_API_KEY is not configured. Add it to `.streamlit/secrets.toml` or set the "
                "GEMINI_API_KEY environment variable to run Live AI Mode."
            ),
            used_live_call=False,
        )

    payload = [_serialize_shortlisted_quote(q) for q in shortlist_list]
    prompt = (
        "You are a senior European road freight & EV battery (ADR Class 9) procurement auditor.\n"
        "Below are ONLY the top pre-filtered, EUR-normalized shortlisted carrier quotes. "
        "Do not invent figures outside this JSON.\n\n"
        f"SHORTLISTED_QUOTES_JSON:\n{json.dumps(payload, indent=2)}\n\n"
        "Provide a concise, executive-ready markdown comparison covering:\n"
        "1. **Recommended Primary Carrier** (clear winner + 1-2 sentence rationale).\n"
        "2. **Total Landed Cost Trade-Off** (compare EUR totals, surcharge share, and FX currency exposure).\n"
        "3. **Transit Time & SLA Fit** (compare transit days and production-line reliability).\n"
        "4. **Compliance & Operational Risk** (Incoterms 2020 suitability, ADR Class 9 notes, invoice variance, quote validity).\n"
        "5. **Recommended Backup Carrier** and one concrete negotiation point.\n"
        "Keep it crisp (under 250 words) using bullet points."
    )

    try:
        text, used_model = _call_gemini(prompt=prompt, api_key=resolved_key, model_id=model_id)
        return ShortlistAnalysisResult(
            summary_markdown=text,
            mode="live",
            model=used_model,
            error=None,
            used_live_call=True,
        )
    except Exception as exc:
        return ShortlistAnalysisResult(
            summary_markdown=demo_summary,
            mode="fallback",
            model=model_id,
            error=_classify_gemini_error(exc),
            used_live_call=True,
        )


def build_deterministic_email_draft(quote: Dict[str, Any]) -> EmailDraft:
    """Generate a concrete, human-reviewable clarification/negotiation email for a flagged quote."""
    quote_id = quote.get("quote_id", "N/A")
    carrier = quote.get("carrier") or "Carrier Team"
    lane = quote.get("lane") or "the requested EU corridor"
    flags = quote.get("flags", [])
    flag_codes = [f.get("code", "") for f in flags if f.get("code")]

    has_overcharge = "INVOICE_OVERCHARGE" in flag_codes
    has_outlier = "PRICE_OUTLIER" in flag_codes
    has_missing = "MISSING_KEY_FIELDS" in flag_codes

    if has_overcharge:
        subject = f"Invoice Variance & Credit Note Request — {quote_id} ({lane})"
        opening = (
            f"We audited your invoice for quote {quote_id} on {lane} and identified a billing variance "
            "against the agreed quote."
        )
    elif has_missing:
        subject = f"Incomplete Quote Clarification Needed — {quote_id} ({lane})"
        opening = (
            f"Thank you for submitting quote {quote_id} for {lane}. Before we can include your offer "
            "in our carrier shortlist, we need missing commercial details confirmed."
        )
    elif has_outlier:
        subject = f"Rate Review & Commercial Clarification — {quote_id} ({lane})"
        opening = (
            f"Thank you for your proposal {quote_id} for {lane}. Following our lane benchmark audit, "
            "we would like to clarify several commercial items before final selection."
        )
    else:
        subject = f"Quote Clarification Request — {quote_id} ({lane})"
        opening = (
            f"Thank you for submitting quote {quote_id} for {lane}. During our automated quote audit, "
            "we flagged a few items that require written confirmation before proceeding."
        )

    bullet_lines: List[str] = []
    action_items: List[str] = []

    for flag in flags:
        code = flag.get("code", "")
        if code == "INVOICE_OVERCHARGE":
            bullet_lines.append(
                f"- **Invoice Overcharge:** Invoiced {_fmt_eur(quote.get('invoiced_amount_eur'))} vs. "
                f"quoted {_fmt_eur(quote.get('total_quoted_eur'))} "
                f"(+{_fmt_eur(quote.get('invoice_variance_eur'))} / +{quote.get('invoice_variance_pct', 0):.1f}%)."
            )
            action_items.append(
                "Please issue a revised invoice or credit note matching the quoted total, or provide signed approval for the variance."
            )
        elif code == "HIDDEN_SURCHARGE_NOTES":
            bullet_lines.append(
                f"- **Non-All-In Clauses:** Notes state \"{quote.get('notes', '')}\", which leaves extra charges open-ended."
            )
            action_items.append(
                "Confirm a fixed, all-in rate covering ADR Class 9, tolls, and standard loading/unloading windows."
            )
        elif code == "HIGH_SURCHARGE_RATIO":
            bullet_lines.append(
                f"- **High Surcharge Ratio:** Surcharges total {_fmt_eur(quote.get('total_surcharges_eur'))} "
                f"({quote.get('surcharge_ratio_pct')}% of base freight {_fmt_eur(quote.get('base_freight_eur'))})."
            )
            action_items.append("Provide a full breakdown justifying the surcharge ratio above 25%.")
        elif code == "UNITEMIZED_FEES":
            bullet_lines.append(
                f"- **Unitemized Fees:** Quote includes {_fmt_eur(quote.get('other_surcharges_eur'))} under 'other_surcharges'."
            )
            action_items.append("Itemize the 'other_surcharges' line item or remove it from the quote.")
        elif code == "INCOTERMS_ISSUE":
            incoterm = quote.get("incoterms") or "blank"
            bullet_lines.append(
                f"- **Incoterms 2020:** Currently listed as '{incoterm}', which is missing or not valid for EU road freight."
            )
            action_items.append("Confirm road-compliant Incoterms 2020 (preferred: DAP or DDP).")
        elif code == "EXPIRED_QUOTE":
            bullet_lines.append(
                f"- **Quote Validity:** Listed expiration date '{quote.get('valid_until') or 'missing'}' is expired or invalid."
            )
            action_items.append("Confirm updated rate validity for at least 30 days.")
        elif code == "TRANSIT_SLA_BREACH":
            bullet_lines.append(
                f"- **Transit Time SLA:** Quoted {quote.get('transit_days')} days exceeds our 3-day EV corridor target."
            )
            action_items.append("Confirm whether dedicated FTL transit within 2–3 days is available.")
        elif code == "PRICE_OUTLIER":
            bullet_lines.append(
                f"- **Benchmark Variance:** Total {_fmt_eur(quote.get('total_quoted_eur'))} sits significantly "
                f"above our lane median ({_fmt_eur(quote.get('lane_median_eur'))})."
            )
            action_items.append(
                f"Review pricing to see if you can align closer to the {_fmt_eur(quote.get('lane_median_eur'))} lane benchmark."
            )
        elif code == "MISSING_KEY_FIELDS":
            bullet_lines.append(f"- **Missing Required Fields:** {flag.get('message', 'Required fields missing.')}")
            action_items.append("Resubmit a complete quote including firm base freight and transit days.")
        elif code == "OVER_BUDGET":
            bullet_lines.append(f"- **Budget Cap:** {flag.get('message', 'Exceeds target budget.')}")
            action_items.append("Confirm if a revised rate within our target budget is possible.")
        else:
            bullet_lines.append(f"- **{code}:** {flag.get('message', '')}")

    if not bullet_lines:
        bullet_lines.append("- Please confirm all-in EUR pricing, road Incoterms, and current validity.")
    if not action_items:
        action_items.append("Please reply with an updated written quote by EOD tomorrow.")

    # Deduplicate action items preserving order
    unique_actions = list(dict.fromkeys(action_items))

    body_lines = [
        f"Hello {carrier} Pricing Team,",
        "",
        opening,
        "",
        "Items identified:",
        *bullet_lines,
        "",
        "Requested next steps:",
        *[f"{idx}. {item}" for idx, item in enumerate(unique_actions, start=1)],
        "",
        "Please reply with your updated confirmation so we can finalize our carrier allocation.",
        "",
        "Best regards,",
        "Supply Chain Procurement Team",
    ]

    return EmailDraft(
        quote_id=str(quote_id),
        carrier=str(carrier),
        lane=str(lane),
        subject=subject,
        body="\n".join(body_lines),
        flag_codes=flag_codes,
        mode="demo",
        model="demo-template",
        error=None,
        used_live_call=False,
    )


def draft_outreach_email(
    quote: Dict[str, Any],
    *,
    live: bool = False,
    api_key: Optional[str] = None,
    model_id: str = MODEL_ID,
) -> EmailDraft:
    """Draft a concise clarification/negotiation email for a single flagged quote (never sent)."""
    fallback_draft = build_deterministic_email_draft(quote)

    if not live:
        return fallback_draft

    resolved_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        return EmailDraft(
            quote_id=fallback_draft.quote_id,
            carrier=fallback_draft.carrier,
            lane=fallback_draft.lane,
            subject=fallback_draft.subject,
            body=fallback_draft.body,
            flag_codes=fallback_draft.flag_codes,
            mode="fallback",
            model=model_id,
            error=(
                "GEMINI_API_KEY is not configured. Using deterministic email draft instead."
            ),
            used_live_call=False,
        )

    payload = _serialize_flagged_quote(quote)
    prompt = (
        "You are a concise, professional European freight procurement manager.\n"
        "Draft a polite, firm clarification or negotiation email for the flagged carrier quote below.\n"
        "Do NOT invent any numbers or claims outside this JSON.\n\n"
        f"FLAGGED_QUOTE_JSON:\n{json.dumps(payload, indent=2)}\n\n"
        "Return ONLY valid JSON with exactly two string keys: \"subject\" and \"body\".\n"
        "Requirements:\n"
        "- Reference carrier name, quote_id, lane, and exact EUR figures from the JSON.\n"
        "- Address every audit flag clearly and ask for a specific written action.\n"
        "- Keep the body under 160 words, ready for human review before manual sending."
    )

    try:
        raw_text, used_model = _call_gemini(prompt=prompt, api_key=resolved_key, model_id=model_id)
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`")
            if cleaned.lower().startswith("json"):
                cleaned = cleaned[4:].strip()
        parsed = json.loads(cleaned)
        subject = str(parsed.get("subject", "")).strip() or fallback_draft.subject
        body = str(parsed.get("body", "")).strip() or fallback_draft.body
        return EmailDraft(
            quote_id=fallback_draft.quote_id,
            carrier=fallback_draft.carrier,
            lane=fallback_draft.lane,
            subject=subject,
            body=body,
            flag_codes=fallback_draft.flag_codes,
            mode="live",
            model=used_model,
            error=None,
            used_live_call=True,
        )
    except Exception as exc:
        return EmailDraft(
            quote_id=fallback_draft.quote_id,
            carrier=fallback_draft.carrier,
            lane=fallback_draft.lane,
            subject=fallback_draft.subject,
            body=fallback_draft.body,
            flag_codes=fallback_draft.flag_codes,
            mode="fallback",
            model=model_id,
            error=_classify_gemini_error(exc),
            used_live_call=True,
        )


def draft_outreach_emails(
    flagged_quotes: Sequence[Dict[str, Any]],
    *,
    live: bool = False,
    api_key: Optional[str] = None,
    model_id: str = MODEL_ID,
) -> List[EmailDraft]:
    """Generate clarification/negotiation email drafts for all flagged quotes (never auto-sent)."""
    return [
        draft_outreach_email(q, live=live, api_key=api_key, model_id=model_id)
        for q in flagged_quotes
    ]


if __name__ == "__main__":
    from pathlib import Path
    from src.filter_quotes import audit_quotes, load_quotes_csv

    sample_csv = Path(__file__).resolve().parent.parent / "data" / "sample_quotes.csv"
    audit_report = audit_quotes(load_quotes_csv(sample_csv))

    print("=== Demo Mode Shortlist Comparison ===")
    comparison = compare_shortlist(audit_report["shortlisted"], live=False)
    print(f"Mode: {comparison.mode} | Model: {comparison.model}")
    print(comparison.summary_markdown)

    print("\n=== Demo Mode Outreach Drafts ===")
    drafts = draft_outreach_emails(audit_report["flagged"], live=False)
    print(f"Generated {len(drafts)} email drafts for flagged quotes.")
    for d in drafts:
        print(f"\n--- [{d.quote_id}] {d.carrier} | Subject: {d.subject} ---")
        print(d.body)
