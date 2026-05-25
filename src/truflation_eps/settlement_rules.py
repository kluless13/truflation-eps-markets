"""Settlement Rules §3 quorum logic — three-source agreement decision.

For Mag 7 EPS markets, the composite settlement stream finalizes only when
at least two of three primitive streams (EDGAR / FMP / Finnhub) return the
same value within $0.01. Pure function over three floats. Lives in the
library so all callers (scripts, future daemon, audit tools) apply the
exact same rule.

The committed value is whichever value the agreeing sources returned. No
averaging. For full 3-of-3 agreement, the EDGAR value is treated as the
canonical regulatory-primary reference.

Source layer notes:
  - EDGAR: XBRL `us-gaap/EarningsPerShareDiluted` for GAAP-settling
    tickers; 8-K Item 2.02 / Exhibit 99.1 parse for non-GAAP-settling
    tickers (NVDA, TSLA).
  - FMP: `epsActual` from /stable/earnings, tracks press-release headline.
  - Finnhub: /calendar/earnings, tracks LSEG/IBES consensus convention
    (matches FMP for most tickers; diverges for GOOGL where IBES tracks
    adjusted while press-release headlines GAAP — still resolves under
    2-of-3 quorum via EDGAR + FMP agreement).

This module previously named the third source "yahoo" while Yahoo Finance
was the secondary; renamed to "finnhub" on May 25 2026 when the source
swap landed.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

# Settlement Rules §3 tolerance, USD/share.
TOLERANCE = 0.01


def canonical_key(symbol: str, period_end_date_str: str) -> tuple[str, int, int]:
    """Map a fiscal-period-end date to (symbol, calendar_year, calendar_quarter).

    This is the canonical event identity for cross-source EPS reconciliation —
    the key that two sources reporting on the same fiscal quarter will reduce
    to even when their raw date strings differ.

    Why this matters: FMP's `/stable/earnings` returns the announcement date
    as its `date` field, while Yahoo's `earnings_history` returns the
    fiscal-period-end. Naïve dict-key joins on raw date strings treat these
    as two separate events. Both sources are describing the same fiscal
    quarter — the canonical key reduces them to the same tuple.

    Calendar-quarter keying avoids per-ticker fiscal-calendar lookups:
    works the same for NVDA's Jan-ending fiscal, AAPL's Sep-ending fiscal,
    and the calendar-quarter reporters (META/GOOGL/AMZN/TSLA).

    Correctness check across known events:
      NVDA Q1 FY27:  2026-04-26 → (NVDA, 2026, 2)  (Yahoo reports 2026-04-30 → same)
      AAPL Q2 FY26:  2026-03-28 → (AAPL, 2026, 1)  (Yahoo reports 2026-03-31 → same)
      META Q4 FY25:  2025-12-31 → (META, 2025, 4)  (Yahoo reports 2025-12-31 → same)

    Supports the fix proposed for the trufnetwork/adapters issue
    https://github.com/truflation/website/issues/3936 — the production
    reconciler's dict-key union join breaks for the same reason this
    function exists.
    """
    d = date.fromisoformat(period_end_date_str)
    return (symbol, d.year, (d.month - 1) // 3 + 1)


def determine_quorum(
    edgar: Optional[float],
    fmp: Optional[float],
    finnhub: Optional[float],
    tol: float = TOLERANCE,
) -> tuple[str, Optional[float]]:
    """Apply Settlement Rules §3 quorum logic to three EPS values.

    Returns (outcome, committed_value).

    Outcomes:
      - 'no_edgar'           — EDGAR side returned None (e.g. 8-K extractor
                               miss, XBRL fetch error, or no 8-K Item 2.02)
      - 'all_3_agree'        — all three within ±tol of each other
      - 'edgar_fmp_agree'    — EDGAR and FMP agree; Finnhub diverges/absent
      - 'edgar_finnhub_agree'— EDGAR and Finnhub agree; FMP diverges/absent
      - 'fmp_finnhub_agree'  — FMP and Finnhub agree; EDGAR diverges
      - 'no_quorum'          — no two of the three agree within tol

    Per Settlement Rules §3, the committed_value is the value the agreeing
    sources returned (no averaging). For 'all_3_agree' we return the EDGAR
    value as the canonical regulatory-primary reference. For 'no_quorum'
    and 'no_edgar' the committed_value is None — the market is paused.
    """
    if edgar is None:
        return "no_edgar", None

    pairs = {
        "edgar_fmp":     (fmp is not None and abs(edgar - fmp) <= tol),
        "edgar_finnhub": (finnhub is not None and abs(edgar - finnhub) <= tol),
        "fmp_finnhub":   (fmp is not None and finnhub is not None
                          and abs(fmp - finnhub) <= tol),
    }

    if pairs["edgar_fmp"] and pairs["edgar_finnhub"] and pairs["fmp_finnhub"]:
        return "all_3_agree", edgar
    if pairs["edgar_fmp"]:
        return "edgar_fmp_agree", edgar
    if pairs["edgar_finnhub"]:
        return "edgar_finnhub_agree", edgar
    if pairs["fmp_finnhub"]:
        return "fmp_finnhub_agree", fmp
    return "no_quorum", None
