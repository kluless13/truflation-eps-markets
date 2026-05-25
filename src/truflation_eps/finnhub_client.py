"""Finnhub client — earnings actuals + estimates by announcement date.

Used as the third primitive source for settlement-rules quorum, replacing
Yahoo Finance (which was unreliable). Finnhub's `/calendar/earnings`
endpoint returns one row per scheduled earnings announcement with:
  - announcement date (matches the 8-K filing date)
  - eps_actual (non-GAAP for tickers that headline non-GAAP — see note)
  - eps_estimated
  - hour marker ('bmo' / 'amc' / 'dmh')
  - fiscal quarter / year labels

Per-ticker convention note (verified May 25 2026 against current data):
  - NVDA, TSLA: returns non-GAAP press-release headline ✓ matches our rule
  - AAPL, MSFT, AMZN, META: returns GAAP press-release headline ✓ matches
  - GOOGL: returns the LSEG/IBES adjusted figure (e.g. $2.62), not the
    GAAP press-release headline ($5.11). Under our 2-of-3 quorum, GOOGL
    still settles via EDGAR + FMP agreement; Finnhub becomes the dissenting
    source on that ticker. Settles automatically as `edgar_fmp_agree`.

Free tier is sufficient for our use case: 60 calls/min, US stocks
covered, this endpoint included. Forward EPS estimates (a separate
endpoint) require paid tier — we get those from FMP instead.

Env: FINNHUB_API_KEY (token query param).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

FINNHUB_BASE = "https://finnhub.io/api/v1"


@dataclass(frozen=True)
class FinnhubEarningsRow:
    symbol: str
    date: str                       # ISO YYYY-MM-DD — announcement date
    eps_estimated: Optional[float]
    eps_actual: Optional[float]
    revenue_estimated: Optional[float]
    revenue_actual: Optional[float]
    hour: Optional[str]             # 'bmo' | 'amc' | 'dmh' | None
    fiscal_quarter: Optional[int]
    fiscal_year: Optional[int]


def _to_float(v) -> Optional[float]:
    try:
        f = float(v)
        if f != f:  # NaN
            return None
        return f
    except (TypeError, ValueError):
        return None


def _to_int(v) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class FinnhubClient:
    """Thin wrapper around Finnhub's `/calendar/earnings` endpoint.

    Free tier is sufficient. Authentication is via `?token=...` query param.
    """

    def __init__(self, api_key: Optional[str] = None, timeout: float = 15.0):
        self.api_key = api_key or os.environ.get("FINNHUB_API_KEY")
        if not self.api_key:
            raise RuntimeError(
                "FINNHUB_API_KEY missing (set in .env or pass to constructor)"
            )
        self.timeout = timeout

    def _get(self, path: str, params: dict) -> dict:
        p = {**params, "token": self.api_key}
        with httpx.Client(timeout=self.timeout) as c:
            r = c.get(f"{FINNHUB_BASE}/{path}", params=p)
            r.raise_for_status()
            return r.json()

    def earnings_calendar(
        self,
        symbol: str,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> list[FinnhubEarningsRow]:
        """Return all earnings announcements for `symbol` in the window.

        Default window: 5 years back from today through 90 days forward —
        wide enough to cover any historical-extractor-validation use case
        and any upcoming scheduled event.
        """
        from_d = (from_date or (date.today() - timedelta(days=365 * 5))).isoformat()
        to_d = (to_date or (date.today() + timedelta(days=90))).isoformat()

        data = self._get("calendar/earnings", {
            "symbol": symbol,
            "from": from_d,
            "to": to_d,
        })
        rows = data.get("earningsCalendar", []) if isinstance(data, dict) else []
        if not isinstance(rows, list):
            return []

        out: list[FinnhubEarningsRow] = [
            FinnhubEarningsRow(
                symbol=symbol.upper(),
                date=r.get("date", ""),
                eps_estimated=_to_float(r.get("epsEstimate")),
                eps_actual=_to_float(r.get("epsActual")),
                revenue_estimated=_to_float(r.get("revenueEstimate")),
                revenue_actual=_to_float(r.get("revenueActual")),
                hour=r.get("hour"),
                fiscal_quarter=_to_int(r.get("quarter")),
                fiscal_year=_to_int(r.get("year")),
            )
            for r in rows
        ]
        # Sort newest first to match YahooClient's ordering
        out.sort(key=lambda r: r.date, reverse=True)
        return out
