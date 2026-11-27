"""巨潮资讯网公告 provider（一手来源）。

巨潮资讯网是证监会指定的上市公司信息披露平台。本 provider 只转换公告标题、
披露日期和原文链接，不推断公告内容，也不内置任何财务数字。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..models import Evidence
from .base import DataUnavailable

SEARCH_URL = "http://www.cninfo.com.cn/new/information/topSearch/query"
ANNOUNCEMENT_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
PDF_BASE = "http://static.cninfo.com.cn/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; OpenAlpha/0.2)",
    "Referer": "http://www.cninfo.com.cn/",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
}
BEIJING = timezone(timedelta(hours=8))

REPORT_CATEGORIES = {
    "annual": "category_ndbg_szsh",
    "semiannual": "category_bndbg_szsh",
    "quarterly": "category_yjdbg_szsh",
}

Fetcher = Callable[[str, dict[str, str]], bytes]


def _default_fetcher(url: str, form: dict[str, str], timeout: float = 10.0) -> bytes:
    request = Request(url, data=urlencode(form).encode("utf-8"), headers=HEADERS)
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - 固定官方域名
        return response.read()


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _column_for(code: str) -> str:
    if code.startswith("6"):
        return "sse"
    if code.startswith(("4", "8")):
        return "bj"
    return "szse"


class CNInfoAnnouncementProvider:
    """从巨潮资讯网获取公告/定期报告列表。

    report_type 为 None 时取全部公告；也可指定 annual / semiannual / quarterly。
    """

    name = "cninfo_announcement"
    quality = "primary"

    def __init__(
        self,
        *,
        report_type: str | None = None,
        page_size: int = 10,
        timeout: float = 10.0,
        fetcher: Fetcher | None = None,
    ) -> None:
        if report_type is not None and report_type not in REPORT_CATEGORIES:
            raise ValueError(
                f"未知报告类型: {report_type}；支持: {', '.join(REPORT_CATEGORIES)}"
            )
        self.report_type = report_type
        self.page_size = page_size
        self.timeout = timeout
        self.fetcher = fetcher

    def _post(self, url: str, form: dict[str, str]) -> Any:
        try:
            if self.fetcher is not None:
                raw = self.fetcher(url, form)
            else:
                raw = _default_fetcher(url, form, self.timeout)
            return json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise DataUnavailable(f"巨潮资讯接口不可用: {exc}") from exc

    def _search_security(self, code: str) -> dict[str, str]:
        result = self._post(SEARCH_URL, {"keyWord": code, "maxNum": "10"})
        if not isinstance(result, list):
            raise DataUnavailable("巨潮资讯证券搜索返回格式异常")
        for item in result:
            if str(item.get("code", "")).strip() == code:
                return {
                    "code": code,
                    "org_id": str(item.get("orgId", "")),
                    "name": str(item.get("zwjc", "")),
                }
        raise DataUnavailable(f"巨潮资讯未覆盖证券代码 {code}")

    def fetch(self, ticker: str) -> list[Evidence]:
        code = re.sub(r"\.(SH|SZ|BJ)$", "", ticker.strip().upper())
        if not re.fullmatch(r"\d{6}", code):
            raise DataUnavailable(
                f"{ticker} 不是 A 股 6 位代码，当前数据源未覆盖该标的"
            )

        security = self._search_security(code)
        form: dict[str, str] = {
            "pageNum": "1",
            "pageSize": str(self.page_size),
            "column": _column_for(code),
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{code},{security['org_id']}",
            "searchkey": "",
            "secid": "",
            "category": REPORT_CATEGORIES.get(self.report_type, ""),
            "trade": "",
            "seDate": "",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "true",
        }
        payload = self._post(ANNOUNCEMENT_URL, form)
        items = payload.get("announcements") if isinstance(payload, dict) else None
        if not items:
            raise DataUnavailable(f"巨潮资讯当前数据源未覆盖 {code} 的该类公告")

        evidence: list[Evidence] = []
        for item in items:
            pdf_path = str(item.get("adjunctUrl", "")).strip()
            title = _strip_tags(str(item.get("announcementTitle", "")))
            if not pdf_path or not title:
                continue
            timestamp = item.get("announcementTime")
            try:
                as_of = datetime.fromtimestamp(
                    int(timestamp) / 1000, tz=BEIJING
                ).date().isoformat()
            except (TypeError, ValueError):
                continue  # 时点缺失的公告不进入报告
            source = f"巨潮资讯网公告原文 {PDF_BASE}{pdf_path}"
            statement = (
                f"{item.get('secName', security['name'])}"
                f"（{item.get('secCode', code)}）公告：{title}"
            )
            evidence.append(
                Evidence(
                    statement=statement,
                    source=source,
                    as_of=as_of,
                    metric="announcement",
                    quality="primary",
                )
            )
        if not evidence:
            raise DataUnavailable(f"巨潮资讯返回的 {code} 公告缺少标题、链接或时点")
        return evidence
