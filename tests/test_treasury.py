from datetime import date
from io import BytesIO
from urllib.error import URLError

import pytest

from api import treasury

XML = b"""
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata"
      xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
  <entry><content><m:properties>
    <d:INDEX_DATE>2026-11-27T00:00:00</d:INDEX_DATE>
    <d:ROUND_B1_CLOSE_4WK_2>4.12</d:ROUND_B1_CLOSE_4WK_2>
    <d:ROUND_B1_YIELD_4WK_2>4.19</d:ROUND_B1_YIELD_4WK_2>
    <d:MATURITY_DATE_4WK>2026-12-24T00:00:00</d:MATURITY_DATE_4WK>
    <d:ROUND_B1_YIELD_8WK_2>4.20</d:ROUND_B1_YIELD_8WK_2>
    <d:MATURITY_DATE_8WK>2027-01-21T00:00:00</d:MATURITY_DATE_8WK>
    <d:ROUND_B1_YIELD_52WK_2 m:null="true"/>
  </m:properties></content></entry>
</feed>
"""


def test_benchmark_uses_the_shortest_covering_bill_and_coupon_equivalent_rate():
    bills = treasury.parse_bills(XML)
    assert len(bills) == 2
    result = treasury.benchmark(bills, date(2026, 11, 28), 10)
    assert result["maturity_date"] == "2026-12-24"
    assert result["observation_date"] == "2026-11-27"
    assert result["rate_pct"] == 4.19
    assert result["holding_return_pct"] == pytest.approx(4.19 * 10 / 365, abs=1e-6)
    assert treasury.benchmark(bills, date(2026, 11, 28), 27)["maturity_weeks"] == 8
    assert treasury.benchmark(bills, date(2026, 11, 26), 10) is None
    assert treasury.benchmark(bills, date(2026, 12, 5), 10) is None
    assert treasury.benchmark(bills, date(2026, 11, 28), 60) is None


def test_fetch_uses_official_api_and_falls_back_across_month_boundary(monkeypatch):
    def respond(request, timeout):
        url = request.full_url
        assert url.startswith(treasury.FEED)
        assert request.get_header("Accept") == "application/xml"
        assert timeout == 8
        if url.endswith("202612"):
            raise URLError("temporary failure")
        assert url.endswith("202611")
        return BytesIO(XML)

    treasury.load_month.cache_clear()
    monkeypatch.setattr(treasury, "urlopen", respond)
    try:
        assert treasury.current_benchmark(date(2026, 12, 1), 10)["observation_date"] == "2026-11-27"
    finally:
        treasury.load_month.cache_clear()
