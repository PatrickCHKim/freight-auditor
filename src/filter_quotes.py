"""Deterministic freight quote normalizer, red-flag auditor, scorer, and shortlister."""

from __future__ import annotations

import csv
import re
import statistics
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.currency import FXRates, convert_to_eur, fetch_eur_rates

VALID_ROAD_INCOTERMS = {"EXW", "FCA", "CPT", "CIP", "DAP", "DPU", "DDP"}
MARITIME_ONLY_INCOTERMS = {"FOB", "CFR", "CIF", "FAS"}

HIDDEN_SURCHARGE_KEYWORDS = (
    "excl",
    "excluding",
    "not included",
    "tbd",
    "subject to",
    "extra",
    "waiting time",
    "demurrage",
    "detention",
    "additional",
    "plus toll",
    "fuel index",
    "adr fee tbd",
    "at cost",
)

SURCHARGE_FIELDS = (
    "fuel_surcharge",
    "adr_hazmat_fee",
    "toll_fee",
    "handling_fee",
    "other_surcharges",
)

TEXT_FIELD_ALIASES = {
    "quote id": "quote_id",
    "quote_id": "quote_id",
    "carrier": "carrier",
    "lane": "lane",
    "equipment": "equipment_type",
    "equipment type": "equipment_type",
    "equipment_type": "equipment_type",
    "incoterms": "incoterms",
    "transit days": "transit_days",
    "transit_days": "transit_days",
    "transit": "transit_days",
    "currency": "currency",
    "base freight": "base_freight",
    "base_freight": "base_freight",
    "base": "base_freight",
    "fuel surcharge": "fuel_surcharge",
    "fuel_surcharge": "fuel_surcharge",
    "fuel": "fuel_surcharge",
    "adr fee": "adr_hazmat_fee",
    "adr_hazmat_fee": "adr_hazmat_fee",
    "adr": "adr_hazmat_fee",
    "hazmat": "adr_hazmat_fee",
    "toll fee": "toll_fee",
    "toll_fee": "toll_fee",
    "tolls": "toll_fee",
    "handling fee": "handling_fee",
    "handling_fee": "handling_fee",
    "handling": "handling_fee",
    "other surcharges": "other_surcharges",
    "other_surcharges": "other_surcharges",
    "other": "other_surcharges",
    "misc": "other_surcharges",
    "valid until": "valid_until",
    "valid_until": "valid_until",
    "validity": "valid_until",
    "invoiced amount": "invoiced_amount",
    "invoiced_amount": "invoiced_amount",
    "invoiced": "invoiced_amount",
    "notes": "notes",
}


@dataclass(frozen=True)
class AuditFlag:
    """Represents a single deterministic audit finding on a freight quote."""

    code: str
    tier: str  # "Tier 1", "Tier 2", or "Pricing"
    penalty: int
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "tier": self.tier,
            "penalty": self.penalty,
            "message": self.message,
        }


def _parse_optional_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return default
    # Strip leading currency symbols if pasted from email text
    text = re.sub(r"^[€$£]\s*", "", text)
    try:
        return float(text)
    except ValueError:
        return default


def _parse_optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    match = re.match(r"^(-?\d+)", text)
    if not match:
        return None
    return int(match.group(1))


def _clean_str(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _parse_iso_date(value: str) -> Optional[date]:
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _coerce_raw_row(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    quote_id = _clean_str(raw.get("quote_id")) or f"Q-ROW-{index:02d}"
    return {
        "quote_id": quote_id,
        "carrier": _clean_str(raw.get("carrier")),
        "lane": _clean_str(raw.get("lane")),
        "equipment_type": _clean_str(raw.get("equipment_type")),
        "incoterms": _clean_str(raw.get("incoterms")).upper(),
        "transit_days": _parse_optional_int(raw.get("transit_days")),
        "currency": _clean_str(raw.get("currency")).upper(),
        "base_freight": _parse_optional_float(raw.get("base_freight"), default=None),
        "fuel_surcharge": _parse_optional_float(raw.get("fuel_surcharge"), default=0.0) or 0.0,
        "adr_hazmat_fee": _parse_optional_float(raw.get("adr_hazmat_fee"), default=0.0) or 0.0,
        "toll_fee": _parse_optional_float(raw.get("toll_fee"), default=0.0) or 0.0,
        "handling_fee": _parse_optional_float(raw.get("handling_fee"), default=0.0) or 0.0,
        "other_surcharges": _parse_optional_float(raw.get("other_surcharges"), default=0.0) or 0.0,
        "valid_until": _clean_str(raw.get("valid_until")),
        "invoiced_amount": _parse_optional_float(raw.get("invoiced_amount"), default=None),
        "notes": _clean_str(raw.get("notes")),
    }


def load_quotes_csv(csv_path: str | Path) -> List[Dict[str, Any]]:
    """Load carrier quotes from a CSV file into normalized raw quote dictionaries."""
    path = Path(csv_path)
    quotes: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for idx, row in enumerate(reader, start=1):
            quotes.append(_coerce_raw_row(row, idx))
    return quotes


def parse_plain_text_quotes(text: str) -> List[Dict[str, Any]]:
    """Parse single or multi-block `Key: Value` plain-text carrier quotes."""
    blocks = re.split(r"(?:\r?\n\s*---\s*\r?\n|\r?\n\s*\r?\n)", text.strip())
    parsed: List[Dict[str, Any]] = []
    for idx, block in enumerate(blocks, start=1):
        raw: Dict[str, Any] = {}
        for line in block.splitlines():
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            canonical = TEXT_FIELD_ALIASES.get(key.strip().lower())
            if canonical:
                raw[canonical] = val.strip()
        if raw:
            parsed.append(_coerce_raw_row(raw, idx))
    return parsed


def normalize_quotes_to_eur(
    quotes: Iterable[Dict[str, Any]],
    fx_rates: Optional[FXRates] = None,
) -> Tuple[List[Dict[str, Any]], FXRates]:
    """Convert all monetary fields in each quote to EUR while keeping original amounts."""
    rates = fx_rates or fetch_eur_rates()
    normalized: List[Dict[str, Any]] = []

    for quote in quotes:
        item = dict(quote)
        currency = _clean_str(item.get("currency")).upper()
        item["currency"] = currency

        rate = rates.get_rate(currency)
        item["fx_rate_to_eur"] = rate
        item["fx_date"] = rates.date
        item["fx_source"] = rates.source

        base_eur, _ = convert_to_eur(item.get("base_freight"), currency, rates)
        item["base_freight_eur"] = base_eur

        surcharge_total_eur = 0.0
        for field in SURCHARGE_FIELDS:
            val_eur, _ = convert_to_eur(item.get(field, 0.0), currency, rates)
            item[f"{field}_eur"] = val_eur
            if val_eur is not None:
                surcharge_total_eur += val_eur

        item["total_surcharges_eur"] = round(surcharge_total_eur, 2) if rate is not None else None

        if base_eur is not None and item["total_surcharges_eur"] is not None:
            item["total_quoted_eur"] = round(base_eur + item["total_surcharges_eur"], 2)
        else:
            item["total_quoted_eur"] = None

        invoiced_eur, _ = convert_to_eur(item.get("invoiced_amount"), currency, rates)
        item["invoiced_amount_eur"] = invoiced_eur

        if invoiced_eur is not None and item["total_quoted_eur"] is not None:
            variance = round(invoiced_eur - item["total_quoted_eur"], 2)
            item["invoice_variance_eur"] = variance
            item["invoice_variance_pct"] = (
                round((variance / item["total_quoted_eur"]) * 100.0, 2)
                if item["total_quoted_eur"] > 0
                else None
            )
        else:
            item["invoice_variance_eur"] = None
            item["invoice_variance_pct"] = None

        normalized.append(item)

    return normalized, rates


def _check_missing_key_fields(quote: Dict[str, Any]) -> Optional[AuditFlag]:
    missing: List[str] = []
    if not quote.get("carrier"):
        missing.append("carrier")
    if not quote.get("lane"):
        missing.append("lane")
    if not quote.get("currency"):
        missing.append("currency")
    elif quote.get("fx_rate_to_eur") is None:
        missing.append(f"unsupported currency ({quote['currency']})")

    base_freight = quote.get("base_freight")
    if base_freight is None or base_freight <= 0:
        missing.append("base_freight")

    transit_days = quote.get("transit_days")
    if transit_days is None or transit_days <= 0:
        missing.append("transit_days")

    if not missing:
        return None
    return AuditFlag(
        code="MISSING_KEY_FIELDS",
        tier="Tier 1",
        penalty=35,
        message=f"Missing or invalid required fields: {', '.join(missing)}. Blocked from shortlist.",
    )


def _find_hidden_surcharge_hits(notes: str) -> List[str]:
    lowered = notes.lower()
    return [kw for kw in HIDDEN_SURCHARGE_KEYWORDS if kw in lowered]


def audit_quotes(
    quotes: Iterable[Dict[str, Any]],
    max_transit_days: int = 3,
    budget_cap_eur: Optional[float] = None,
    audit_date: Optional[date] = None,
    shortlist_size: int = 3,
    fx_rates: Optional[FXRates] = None,
) -> Dict[str, Any]:
    """Normalize quotes to EUR, evaluate deterministic audit rules, score, and shortlist."""
    effective_date = audit_date or date.today()
    normalized, rates = normalize_quotes_to_eur(quotes, fx_rates=fx_rates)

    # Pass 1: Identify missing key fields so invalid quotes do not skew per-lane median pricing
    missing_flags: Dict[int, Optional[AuditFlag]] = {}
    lane_totals: Dict[str, List[float]] = {}
    for idx, quote in enumerate(normalized):
        missing_flag = _check_missing_key_fields(quote)
        missing_flags[idx] = missing_flag
        total_eur = quote.get("total_quoted_eur")
        lane = quote.get("lane", "")
        if missing_flag is None and lane and total_eur is not None and total_eur > 0:
            lane_totals.setdefault(lane, []).append(total_eur)

    lane_medians_eur: Dict[str, float] = {
        lane: round(statistics.median(totals), 2)
        for lane, totals in lane_totals.items()
        if len(totals) >= 2
    }

    # Pass 2: Evaluate all deterministic rules and compute 0-100 score
    audited: List[Dict[str, Any]] = []
    for idx, quote in enumerate(normalized):
        flags: List[AuditFlag] = []

        # Tier 1: Missing key fields
        missing_flag = missing_flags[idx]
        if missing_flag is not None:
            flags.append(missing_flag)

        # Tier 1: Invoice overcharge (>2% AND >€25 over quoted total)
        variance_eur = quote.get("invoice_variance_eur")
        total_eur = quote.get("total_quoted_eur")
        if variance_eur is not None and total_eur is not None and total_eur > 0:
            threshold = max(25.0, 0.02 * total_eur)
            if variance_eur > threshold:
                variance_pct = quote.get("invoice_variance_pct", 0.0)
                flags.append(
                    AuditFlag(
                        code="INVOICE_OVERCHARGE",
                        tier="Tier 1",
                        penalty=25,
                        message=(
                            f"Invoiced €{quote['invoiced_amount_eur']:,.2f} vs quoted "
                            f"€{total_eur:,.2f} (+€{variance_eur:,.2f} / +{variance_pct:.1f}%)."
                        ),
                    )
                )

        # Tier 1: Hidden surcharge clauses in notes
        note_hits = _find_hidden_surcharge_hits(quote.get("notes", ""))
        if note_hits:
            flags.append(
                AuditFlag(
                    code="HIDDEN_SURCHARGE_NOTES",
                    tier="Tier 1",
                    penalty=20,
                    message=f"Notes contain non-all-in surcharge caveats: {', '.join(note_hits)}.",
                )
            )

        # Tier 1: High surcharge ratio (>25% of base freight)
        base_eur = quote.get("base_freight_eur")
        surcharges_eur = quote.get("total_surcharges_eur")
        if base_eur is not None and base_eur > 0 and surcharges_eur is not None:
            ratio = surcharges_eur / base_eur
            quote["surcharge_ratio_pct"] = round(ratio * 100.0, 1)
            if ratio > 0.25:
                flags.append(
                    AuditFlag(
                        code="HIGH_SURCHARGE_RATIO",
                        tier="Tier 1",
                        penalty=20,
                        message=(
                            f"Surcharges (€{surcharges_eur:,.2f}) are {ratio * 100:.1f}% "
                            f"of base freight (€{base_eur:,.2f}), exceeding 25% limit."
                        ),
                    )
                )
        else:
            quote["surcharge_ratio_pct"] = None

        # Tier 1: Unitemized fees
        other_eur = quote.get("other_surcharges_eur")
        if other_eur is not None and other_eur > 0:
            flags.append(
                AuditFlag(
                    code="UNITEMIZED_FEES",
                    tier="Tier 1",
                    penalty=15,
                    message=f"Contains €{other_eur:,.2f} in unitemized 'other_surcharges'.",
                )
            )

        # Tier 2: Incoterms issue (blank, ambiguous, or maritime-only on EU road freight)
        incoterm = quote.get("incoterms", "")
        if not incoterm:
            flags.append(
                AuditFlag(
                    code="INCOTERMS_ISSUE",
                    tier="Tier 2",
                    penalty=15,
                    message="Missing Incoterms 2020 code.",
                )
            )
        elif incoterm in MARITIME_ONLY_INCOTERMS:
            flags.append(
                AuditFlag(
                    code="INCOTERMS_ISSUE",
                    tier="Tier 2",
                    penalty=15,
                    message=f"Maritime-only Incoterm '{incoterm}' misused for EU road freight.",
                )
            )
        elif incoterm not in VALID_ROAD_INCOTERMS:
            flags.append(
                AuditFlag(
                    code="INCOTERMS_ISSUE",
                    tier="Tier 2",
                    penalty=15,
                    message=f"Ambiguous or invalid road Incoterm '{incoterm}'.",
                )
            )

        # Tier 2: Expired or missing validity date
        valid_until_str = quote.get("valid_until", "")
        valid_until_date = _parse_iso_date(valid_until_str)
        if valid_until_date is None:
            flags.append(
                AuditFlag(
                    code="EXPIRED_QUOTE",
                    tier="Tier 2",
                    penalty=15,
                    message="Missing or invalid quote validity date (expected YYYY-MM-DD).",
                )
            )
        elif valid_until_date < effective_date:
            flags.append(
                AuditFlag(
                    code="EXPIRED_QUOTE",
                    tier="Tier 2",
                    penalty=15,
                    message=f"Quote expired on {valid_until_date.isoformat()} (audit date: {effective_date.isoformat()}).",
                )
            )

        # Tier 2: Transit SLA breach
        transit_days = quote.get("transit_days")
        if transit_days is not None and transit_days > max_transit_days:
            flags.append(
                AuditFlag(
                    code="TRANSIT_SLA_BREACH",
                    tier="Tier 2",
                    penalty=10,
                    message=f"Quoted transit {transit_days} days exceeds {max_transit_days}-day SLA.",
                )
            )

        # Pricing: >20% above lane median EUR
        lane = quote.get("lane", "")
        lane_median = lane_medians_eur.get(lane)
        quote["lane_median_eur"] = lane_median
        if (
            missing_flag is None
            and lane_median is not None
            and total_eur is not None
            and total_eur > 1.20 * lane_median
        ):
            pct_above = ((total_eur - lane_median) / lane_median) * 100.0
            flags.append(
                AuditFlag(
                    code="PRICE_OUTLIER",
                    tier="Pricing",
                    penalty=20,
                    message=(
                        f"Total €{total_eur:,.2f} is {pct_above:.1f}% above lane median "
                        f"€{lane_median:,.2f} (>20% threshold)."
                    ),
                )
            )

        # Pricing: Optional budget cap
        if budget_cap_eur is not None and total_eur is not None and total_eur > budget_cap_eur:
            flags.append(
                AuditFlag(
                    code="OVER_BUDGET",
                    tier="Pricing",
                    penalty=10,
                    message=f"Total €{total_eur:,.2f} exceeds budget cap of €{budget_cap_eur:,.2f}.",
                )
            )

        total_penalty = sum(flag.penalty for flag in flags)
        score = max(0, min(100, 100 - total_penalty))
        blocked = missing_flag is not None

        quote["score"] = score
        quote["flags"] = [flag.to_dict() for flag in flags]
        quote["flag_codes"] = [flag.code for flag in flags]
        quote["tier1_flag_count"] = sum(1 for flag in flags if flag.tier == "Tier 1")
        quote["tier2_flag_count"] = sum(1 for flag in flags if flag.tier == "Tier 2")
        quote["eligible_for_shortlist"] = not blocked
        audited.append(quote)

    # Pass 3: Shortlist selection (exclude MISSING_KEY_FIELDS, rank by score DESC, cost ASC, transit ASC)
    eligible = [q for q in audited if q["eligible_for_shortlist"]]
    eligible.sort(
        key=lambda q: (
            -q["score"],
            q["total_quoted_eur"] if q["total_quoted_eur"] is not None else float("inf"),
            q["transit_days"] if q["transit_days"] is not None else 9999,
        )
    )

    shortlisted = eligible[:shortlist_size]
    shortlisted_ids = {q["quote_id"] for q in shortlisted}

    flagged: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []

    for quote in audited:
        if quote["quote_id"] in shortlisted_ids:
            quote["status"] = "shortlisted"
        elif not quote["eligible_for_shortlist"]:
            quote["status"] = "rejected"
            rejected.append(quote)
        else:
            quote["status"] = "flagged" if quote["flags"] else "not_shortlisted"
            rejected.append(quote)

        if quote["flags"]:
            flagged.append(quote)

    # Sort all_quotes for presentation: shortlisted first, then by score DESC
    audited.sort(
        key=lambda q: (
            0 if q["status"] == "shortlisted" else (1 if q["eligible_for_shortlist"] else 2),
            -q["score"],
            q["total_quoted_eur"] if q["total_quoted_eur"] is not None else float("inf"),
        )
    )

    return {
        "fx": {
            "source": rates.source,
            "date": rates.date,
            "error": rates.error,
            "sample_rates": {
                cur: rates.rates[cur]
                for cur in ("EUR", "USD", "GBP", "PLN", "CHF")
                if cur in rates.rates
            },
        },
        "audit_date": effective_date.isoformat(),
        "lane_medians_eur": lane_medians_eur,
        "all_quotes": audited,
        "shortlisted": shortlisted,
        "flagged": flagged,
        "rejected": rejected,
    }


def _print_audit_report(result: Dict[str, Any]) -> None:
    fx = result["fx"]
    print(f"=== FX Rates ({fx['source']} | date: {fx['date']}) ===")
    for cur, rate in fx["sample_rates"].items():
        print(f"  1 EUR = {rate:.4f} {cur}")
    if fx["error"]:
        print(f"  [Fallback reason: {fx['error']}]")

    print(f"\n=== Lane Medians (EUR) | Audit Date: {result['audit_date']} ===")
    for lane, median in result["lane_medians_eur"].items():
        print(f"  {lane}: €{median:,.2f}")

    print(f"\n=== Shortlisted Quotes (Top {len(result['shortlisted'])}) ===")
    for q in result["shortlisted"]:
        print(
            f"  [{q['quote_id']}] {q['carrier']} ({q['currency']}) | "
            f"Total: €{q['total_quoted_eur']:,.2f} | Transit: {q['transit_days']}d | "
            f"Incoterms: {q['incoterms']} | Score: {q['score']}/100 | Flags: {q['flag_codes']}"
        )

    print(f"\n=== Flagged / Rejected Quotes ({len(result['rejected'])}) ===")
    for q in result["rejected"]:
        total_str = (
            f"€{q['total_quoted_eur']:,.2f}"
            if q["total_quoted_eur"] is not None
            else "N/A (incomplete)"
        )
        print(
            f"  [{q['quote_id']}] {q['carrier']} ({q['currency']}) | Status: {q['status'].upper()} | "
            f"Total: {total_str} | Score: {q['score']}/100"
        )
        for flag in q["flags"]:
            print(f"      - [{flag['tier']}] {flag['code']} (-{flag['penalty']}): {flag['message']}")


if __name__ == "__main__":
    default_csv = Path(__file__).resolve().parent.parent / "data" / "sample_quotes.csv"
    raw_quotes = load_quotes_csv(default_csv)
    report = audit_quotes(raw_quotes)
    _print_audit_report(report)
