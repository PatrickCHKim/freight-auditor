"""Currency conversion client backed by the free Frankfurter v2 API with offline fallback."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

FRANKFURTER_V2_URL = "https://api.frankfurter.dev/v2/rates?base=EUR"

# Static offline fallback rates: 1 EUR = rate * currency
FALLBACK_RATES_FROM_EUR: Dict[str, float] = {
    "EUR": 1.0,
    "USD": 1.08,
    "GBP": 0.85,
    "PLN": 4.28,
    "CHF": 0.94,
    "CZK": 25.10,
    "HUF": 395.00,
    "SEK": 11.40,
}
FALLBACK_DATE = "offline-static"


@dataclass(frozen=True)
class FXRates:
    """Normalized EUR-based exchange rate snapshot (1 EUR = rate * quote_currency)."""

    rates: Dict[str, float]
    date: str
    source: str  # "live" or "offline_fallback"
    error: Optional[str] = None

    def get_rate(self, currency: str) -> Optional[float]:
        """Return how many units of `currency` equal 1 EUR, or None if unsupported."""
        code = (currency or "").strip().upper()
        if not code:
            return None
        return self.rates.get(code)


_CACHED_FX: Optional[FXRates] = None


def clear_fx_cache() -> None:
    """Clear the in-memory FX rate cache."""
    global _CACHED_FX
    _CACHED_FX = None


def get_fallback_rates(reason: Optional[str] = None) -> FXRates:
    """Return the clean offline fallback exchange rates dictionary."""
    return FXRates(
        rates=dict(FALLBACK_RATES_FROM_EUR),
        date=FALLBACK_DATE,
        source="offline_fallback",
        error=reason,
    )


def fetch_eur_rates(
    force_refresh: bool = False,
    timeout: float = 5.0,
    api_url: str = FRANKFURTER_V2_URL,
) -> FXRates:
    """Fetch EUR-base exchange rates from Frankfurter v2 API with offline fallback.

    The Frankfurter v2 endpoint returns a JSON array of objects:
    ``[{"date": "YYYY-MM-DD", "base": "EUR", "quote": "USD", "rate": 1.08}, ...]``
    """
    global _CACHED_FX
    if _CACHED_FX is not None and not force_refresh:
        return _CACHED_FX

    request = urllib.request.Request(
        api_url,
        headers={"Accept": "application/json", "User-Agent": "freight-auditor/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))

        if not isinstance(payload, list) or not payload:
            raise ValueError("Unexpected Frankfurter v2 response format (expected non-empty list).")

        rates: Dict[str, float] = {"EUR": 1.0}
        latest_date = ""
        for entry in payload:
            if not isinstance(entry, dict):
                continue
            quote = str(entry.get("quote", "")).strip().upper()
            rate = entry.get("rate")
            entry_date = str(entry.get("date", "")).strip()
            if quote and isinstance(rate, (int, float)) and rate > 0:
                rates[quote] = float(rate)
                if entry_date > latest_date:
                    latest_date = entry_date

        if len(rates) <= 1:
            raise ValueError("No valid FX rates parsed from Frankfurter v2 payload.")

        fx_snapshot = FXRates(
            rates=rates,
            date=latest_date or "unknown",
            source="live",
        )
        _CACHED_FX = fx_snapshot
        return fx_snapshot
    except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError, OSError) as exc:
        fallback = get_fallback_rates(reason=str(exc))
        _CACHED_FX = fallback
        return fallback


def convert_to_eur(
    amount: Optional[float],
    currency: str,
    fx_rates: Optional[FXRates] = None,
) -> Tuple[Optional[float], Optional[float]]:
    """Convert an amount in `currency` to EUR.

    Returns ``(amount_eur, rate_to_eur)`` where ``1 EUR = rate_to_eur * currency``.
    Returns ``(None, None)`` if the currency is unsupported, or ``(None, rate)`` if amount is None.
    """
    rates = fx_rates or fetch_eur_rates()
    rate = rates.get_rate(currency)
    if rate is None or rate <= 0:
        return None, None
    if amount is None:
        return None, rate
    return round(float(amount) / rate, 2), rate
