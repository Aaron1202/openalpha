"""本地组合台账：持仓与现金由使用者显式录入，估值只调用行情 provider。

设计约束：不在本模块内保存价格、不推断缺市值；provider 失败时对应持仓写入
gaps，其他持仓仍可估值。所有写入使用原子替换，避免并发写坏文件。
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

QuoteFn = Callable[[str], dict[str, Any]]


@dataclass
class Holding:
    ticker: str
    quantity: float
    cost: float

    def __post_init__(self) -> None:
        ticker = str(self.ticker or "").strip()
        if not ticker:
            raise ValueError("ticker 不能为空")
        if not isinstance(self.quantity, (int, float)) or isinstance(self.quantity, bool):
            raise ValueError("quantity 必须是数字")
        if not isinstance(self.cost, (int, float)) or isinstance(self.cost, bool):
            raise ValueError("cost 必须是数字")
        if self.quantity <= 0:
            raise ValueError("quantity 必须大于 0")
        if self.cost < 0:
            raise ValueError("cost 不能为负数")
        self.ticker = ticker.upper()
        self.quantity = float(self.quantity)
        self.cost = float(self.cost)


@dataclass
class Portfolio:
    id: str
    name: str
    cash: float = 0.0
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    holdings: list[Holding] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.name = str(self.name or "").strip() or "未命名组合"
        if not isinstance(self.cash, (int, float)) or isinstance(self.cash, bool):
            raise ValueError("cash 必须是数字")
        if self.cash < 0:
            raise ValueError("cash 不能为负数")
        self.cash = float(self.cash)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["holdings"] = [asdict(item) for item in self.holdings]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Portfolio":
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or "未命名组合"),
            cash=float(data.get("cash") or 0),
            created_at=str(data.get("created_at") or ""),
            holdings=[Holding(**item) for item in data.get("holdings") or []],
        )


class PortfolioStore:
    def __init__(self, path: str | Path | None = None) -> None:
        default = Path(".openalpha/portfolios.json")
        self.path = Path(path or os.getenv("OPENALPHA_PORTFOLIO_FILE", str(default)))

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        return {str(key): value for key, value in payload.items() if isinstance(value, dict)}

    def _write(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".portfolio-", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def list(self) -> list[dict[str, Any]]:
        return [Portfolio.from_dict(item).to_dict() for item in self._read().values()]

    def get(self, portfolio_id: str) -> Portfolio | None:
        item = self._read().get(str(portfolio_id))
        return Portfolio.from_dict(item) if item else None

    def create(self, name: str, cash: float = 0.0) -> Portfolio:
        portfolio = Portfolio(id=uuid.uuid4().hex[:12], name=name, cash=cash)
        data = self._read()
        data[portfolio.id] = portfolio.to_dict()
        self._write(data)
        return portfolio

    def add_holding(
        self, portfolio_id: str, *, ticker: str, quantity: float, cost: float
    ) -> Portfolio:
        holding = Holding(ticker=ticker, quantity=quantity, cost=cost)
        data = self._read()
        item = data.get(str(portfolio_id))
        if not item:
            raise KeyError(portfolio_id)
        portfolio = Portfolio.from_dict(item)
        portfolio.holdings = [
            existing for existing in portfolio.holdings if existing.ticker != holding.ticker
        ]
        portfolio.holdings.append(holding)
        data[portfolio.id] = portfolio.to_dict()
        self._write(data)
        return portfolio

    def remove_holding(self, portfolio_id: str, ticker: str) -> Portfolio:
        data = self._read()
        item = data.get(str(portfolio_id))
        if not item:
            raise KeyError(portfolio_id)
        portfolio = Portfolio.from_dict(item)
        portfolio.holdings = [
            existing
            for existing in portfolio.holdings
            if existing.ticker != str(ticker).strip().upper()
        ]
        data[portfolio.id] = portfolio.to_dict()
        self._write(data)
        return portfolio

    def delete(self, portfolio_id: str) -> bool:
        data = self._read()
        if str(portfolio_id) not in data:
            return False
        del data[str(portfolio_id)]
        self._write(data)
        return True

    def valuation(self, portfolio_id: str, quote_fn: QuoteFn) -> dict[str, Any]:
        portfolio = self.get(str(portfolio_id))
        if portfolio is None:
            raise KeyError(portfolio_id)
        gaps: list[str] = []
        rows: list[dict[str, Any]] = []
        market_value = 0.0
        cost_total = 0.0
        for holding in portfolio.holdings:
            try:
                quote = quote_fn(holding.ticker)
                price = float(quote["price"])
            except (KeyError, TypeError, ValueError, RuntimeError) as exc:
                gaps.append(f"{holding.ticker}：{exc}")
                rows.append(
                    {
                        "ticker": holding.ticker,
                        "quantity": holding.quantity,
                        "cost": holding.cost,
                        "price": None,
                        "market_value": None,
                        "pnl": None,
                        "source": None,
                        "as_of": None,
                    }
                )
                continue
            value = holding.quantity * price
            pnl = (price - holding.cost) * holding.quantity
            market_value += value
            cost_total += holding.cost * holding.quantity
            rows.append(
                {
                    "ticker": holding.ticker,
                    "quantity": holding.quantity,
                    "cost": holding.cost,
                    "price": price,
                    "market_value": round(value, 2),
                    "pnl": round(pnl, 2),
                    "source": quote.get("source"),
                    "as_of": quote.get("as_of"),
                    "quality": quote.get("quality"),
                }
            )
        return {
            "id": portfolio.id,
            "name": portfolio.name,
            "cash": portfolio.cash,
            "market_value": round(market_value, 2),
            "total_asset": round(portfolio.cash + market_value, 2),
            "cost_total": round(cost_total, 2),
            "unrealized_pnl": round(market_value - cost_total, 2),
            "holdings": rows,
            "gaps": gaps,
        }


__all__ = ["Holding", "Portfolio", "PortfolioStore"]
