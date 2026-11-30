import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from time import monotonic
from urllib.request import Request, urlopen
from xml.etree import ElementTree

FEED = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
        "?data=daily_treasury_bill_rates&field_tdr_date_value_month=")
SOURCE = "https://home.treasury.gov/treasury-daily-interest-rate-xml-feed"
TENORS = (4, 6, 8, 13, 17, 26, 52)
MAX_HOLDING_DAYS = 366
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Bill:
    observation_date: date
    maturity_date: date
    maturity_weeks: int
    rate_pct: Decimal


def parse_bills(xml: bytes) -> tuple[Bill, ...]:
    bills = []
    for row in ElementTree.fromstring(xml).iterfind(".//{*}properties"):
        try:
            observed = date.fromisoformat(row.findtext("{*}INDEX_DATE", "")[:10])
        except ValueError:
            continue
        for weeks in TENORS:
            try:
                maturity = date.fromisoformat(row.findtext(f"{{*}}MATURITY_DATE_{weeks}WK", "")[:10])
                rate = Decimal(row.findtext(f"{{*}}ROUND_B1_YIELD_{weeks}WK_2", ""))
            except (ValueError, InvalidOperation):
                continue
            if rate.is_finite() and maturity > observed:
                bills.append(Bill(observed, maturity, weeks, rate))
    return tuple(bills)


@lru_cache(maxsize=8)
def load_month(month: str, refresh_window: int) -> tuple[Bill, ...]:
    request = Request(FEED + month, headers={"User-Agent": "ArbCheck/1.0", "Accept": "application/xml"})
    try:
        with urlopen(request, timeout=8) as response:
            return parse_bills(response.read())
    except (OSError, ElementTree.ParseError) as exc:
        logger.warning("Treasury bill feed unavailable for %s: %s", month, exc)
        return ()


def benchmark(bills, as_of: date, holding_days: int) -> dict | None:
    if not 1 <= holding_days <= MAX_HOLDING_DAYS:
        return None
    end = as_of + timedelta(days=holding_days)
    candidates = [bill for bill in bills
                  if timedelta(0) <= as_of - bill.observation_date <= timedelta(days=7)
                  and bill.maturity_date >= end]
    if not candidates:
        return None
    bill = min(candidates, key=lambda bill: (-bill.observation_date.toordinal(), bill.maturity_date))
    return {
        "rate_pct": float(bill.rate_pct),
        "maturity_weeks": bill.maturity_weeks,
        "maturity_date": bill.maturity_date.isoformat(),
        "observation_date": bill.observation_date.isoformat(),
        "holding_days": holding_days,
        "holding_return_pct": float(round(bill.rate_pct * holding_days / 365, 6)),
        "source_url": SOURCE,
    }


def current_benchmark(as_of: date, holding_days: int) -> dict | None:
    if not 1 <= holding_days <= MAX_HOLDING_DAYS:
        return None
    refresh = int(monotonic() // 900)
    current_month = as_of.strftime("%Y%m")
    result = benchmark(load_month(current_month, refresh), as_of, holding_days)
    previous_month = (as_of - timedelta(days=7)).strftime("%Y%m")
    if result is None and previous_month != current_month:
        return benchmark(load_month(previous_month, refresh), as_of, holding_days)
    return result
