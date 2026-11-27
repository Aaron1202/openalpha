import json
import unittest

from openalpha.providers.base import DataUnavailable
from openalpha.providers.cninfo import (
    ANNOUNCEMENT_URL,
    SEARCH_URL,
    CNInfoAnnouncementProvider,
)

SEARCH_FIXTURE = [
    {
        "code": "000001",
        "orgId": "gssz0000001",
        "zwjc": "测试股份",
        "category": "A股",
    }
]
ANNOUNCEMENT_FIXTURE = {
    "announcements": [
        {
            "secCode": "000001",
            "secName": "测试股份",
            "announcementTitle": "关于<em>测试</em>事项的公告",
            "announcementTime": 1735689600000,
            "adjunctUrl": "finalpage/2025-01-01/test.PDF",
        }
    ]
}


def fixture_fetcher(url, form):
    if url == SEARCH_URL:
        code = form.get("keyWord", "")
        results = [dict(SEARCH_FIXTURE[0], code=code, orgId=f"test{code}")]
        return json.dumps(results).encode()
    if url == ANNOUNCEMENT_URL:
        return json.dumps(ANNOUNCEMENT_FIXTURE).encode()
    return b"{}"


class CNInfoTests(unittest.TestCase):
    def test_returns_primary_evidence_with_source_and_date(self):
        provider = CNInfoAnnouncementProvider(fetcher=fixture_fetcher)
        evidence = provider.fetch("000001")
        self.assertEqual(len(evidence), 1)
        item = evidence[0]
        self.assertEqual(item.quality, "primary")
        self.assertEqual(item.as_of, "2025-01-01")
        self.assertIn("static.cninfo.com.cn", item.source)
        self.assertIn("关于测试事项的公告", item.statement)

    def test_annual_report_category_and_sse_column(self):
        captured = {}

        def fetcher(url, form):
            captured.update(form)
            return fixture_fetcher(url, form)

        provider = CNInfoAnnouncementProvider(
            report_type="annual", page_size=3, fetcher=fetcher
        )
        provider.fetch("600519.SH")
        self.assertEqual(captured["category"], "category_ndbg_szsh")
        self.assertEqual(captured["column"], "sse")
        self.assertEqual(captured["pageSize"], "3")

    def test_no_announcements_raises_data_unavailable(self):
        def fetcher(url, form):
            if url == SEARCH_URL:
                return json.dumps(SEARCH_FIXTURE).encode()
            return json.dumps({"announcements": None}).encode()

        with self.assertRaises(DataUnavailable):
            CNInfoAnnouncementProvider(fetcher=fetcher).fetch("000001")

    def test_non_a_share_rejected(self):
        with self.assertRaises(DataUnavailable):
            CNInfoAnnouncementProvider(fetcher=fixture_fetcher).fetch("00700.HK")

    def test_invalid_report_type_rejected(self):
        with self.assertRaises(ValueError):
            CNInfoAnnouncementProvider(report_type="monthly")


if __name__ == "__main__":
    unittest.main()
