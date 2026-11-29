"""资深交易员能力引擎：把交易纪律变成可复核的规则，而不是行情预言。

设计约束（与项目金融红线一致）：
- 不内置任何行情、行业或事件数据；所有标的、价位、权重、阈值均由调用方显式提供；
- 不替使用者做方向判断，只做「条件 -> 动作 -> 风险」的结构化检查；
- 输入缺失或非法时写入 gaps，绝不回退成默认值冒充真实数据；
- 交易计划类结果固定附加交易场景专属风险提示，项目报告仍保留通用免责声明。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

TRADER_DISCLAIMER = (
    "⚠️ **风险提示与免责声明**：本文/本对话内容仅为基于公开信息的分析讨论，"
    "不构成任何投资建议、理财建议或交易邀约。市场有风险，投资需谨慎。"
    "文中所涉标的、价位、策略均仅供研究参考，不保证分析准确性或完整性，"
    "不代表对任何投资结果的承诺。投资者应根据自身风险承受能力、投资目标和财务状况"
    "独立做出决策并承担相应风险。过往业绩不预示未来表现。"
)

# 方法论默认值：来自交易纪律规则，不是任何市场的真实观测值
TRIAL_BAND = (10.0, 20.0)
CONFIRM_BAND = (20.0, 30.0)
ADD_BAND = (20.0, 30.0)
HEAVY_THRESHOLD = 70.0
MAX_TRACKED_POSITIONS = 15
DEFAULT_RISK_PCT = 1.0
MONITOR_DEFAULTS = (
    ("日内涨跌幅异动", "A股 ±4% / ETF ±2% / 港股 ±3%", "盘中", "默认开启；其余规则按需开启"),
    ("成本止盈", "相对成本价 +15%", "盘中", "需调用方提供成本价"),
    ("成本止损", "相对成本价 -8%", "盘中", "需调用方提供成本价"),
    ("动态止盈", "盈利达 +5% 启动追踪，回撤 10% 触发", "盘中", "需调用方提供成本价"),
    ("成交量异动", "成交量 ≥ 均量 × 2.0 倍", "盘中", "需调用方提供均量"),
    ("主力资金流", "净流入/流出 ≥ 5000 万 / 1 亿", "盘中", "需外部数据源；无数据则仅保留规则"),
    ("均线金叉/死叉", "MA5 上穿/下穿 MA10", "日级", "需 K 线序列"),
    ("RSI 超买/超卖", "RSI > 70 / < 30（可调 75/25）", "日级", "需 K 线序列"),
    ("MACD 金叉/死叉", "DIF 上穿/下穿 DEA", "日级", "需 K 线序列"),
    ("KDJ 超买/超卖", "阈值由调用方设定", "日级", "需 K 线序列"),
    ("布林带突破", "价格突破通道上/下轨", "日级", "需 K 线序列"),
    ("跳空缺口", "开盘价相对昨收跳空超阈值", "盘中", "需 K 线序列"),
    ("公告监控", "有新交易所公告独立推送", "事件级", "可复用 cninfo provider"),
    ("每日复盘", "收盘后汇总涨跌与当日触发预警", "日级", "需行情与规则命中记录"),
)


@dataclass(frozen=True)
class TradingItem:
    key: str
    label: str
    value: str | float | int | None
    detail: str = ""
    level: str = "info"  # info / warn / block

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "value": self.value,
            "detail": self.detail,
            "level": self.level,
        }


@dataclass
class TradingOutcome:
    capability: str
    items: list[TradingItem] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    disclaimer: str = TRADER_DISCLAIMER

    def add(
        self,
        key: str,
        label: str,
        value: str | float | int | None,
        detail: str = "",
        level: str = "info",
    ) -> None:
        self.items.append(TradingItem(key, label, value, detail, level))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "openalpha.trading/v1",
            "capability": self.capability,
            "items": [item.to_dict() for item in self.items],
            "gaps": list(self.gaps),
            "disclaimer": self.disclaimer,
        }


# ---------- 严格输入工具 ----------
def _number(
    value: Any,
    name: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
    required: bool = True,
) -> float | None:
    if value is None:
        if required:
            raise ValueError(f"{name} 不能为空")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数字")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} 必须是有限数")
    if minimum is not None and number < minimum:
        raise ValueError(f"{name} 不能小于 {minimum}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name} 不能大于 {maximum}")
    return number


def _text(value: Any, name: str, *, required: bool = True) -> str:
    if value is None:
        if required:
            raise ValueError(f"{name} 不能为空")
        return ""
    text = str(value).strip()
    if required and not text:
        raise ValueError(f"{name} 不能为空")
    return text


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} 必须是 true/false")
    return value


def _mapping(value: Any, name: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} 必须是数组")
    result: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"{name}[{index}] 必须是对象")
        result.append(item)
    return result


def _pct_text(number: float) -> str:
    return f"{number:.2f}%"


# ---------- 能力一：交易计划 ----------
def trade_plan(config: dict[str, Any]) -> TradingOutcome:
    """生成条件化的交易计划；环境不支持时明确不执行，不给出模糊建议。"""
    if not isinstance(config, dict):
        raise ValueError("trade_plan 配置必须是对象")
    outcome = TradingOutcome("trade_plan")
    symbol = _text(config.get("symbol"), "symbol")
    entry = _number(config.get("entry"), "entry", minimum=0.01)
    stop = _number(config.get("stop"), "stop", minimum=0.01)
    target = _number(config.get("target"), "target", minimum=0.01)
    assert entry is not None and stop is not None and target is not None
    if stop >= entry:
        raise ValueError("多头计划的 stop 必须低于 entry；本引擎不推断做空方向")
    if target <= entry:
        raise ValueError("target 必须高于 entry")

    outcome.add("symbol", "标的", symbol, "仅按调用方提供的标识展示")
    position = _text(config.get("position"), "position", required=False)
    outcome.add(
        "position",
        "交易位置",
        position or "未提供",
        "位置由调用方判定；本引擎不根据行情推断",
        "info" if position else "warn",
    )

    for key, label in (
        ("catalyst", "逻辑催化"),
        ("trend", "趋势结构"),
        ("volume", "量价配合"),
    ):
        raw = config.get(key)
        if raw is None:
            outcome.gaps.append(f"{label}未提供：宁可等确认，不生成入场依据")
            continue
        passed = _boolean(raw, key)
        outcome.add(
            key,
            label,
            "满足" if passed else "不满足",
            "入场依据四要素之一",
            "info" if passed else "warn",
        )
    market = _text(config.get("market_support"), "market_support", required=False)
    sector = _text(config.get("sector_support"), "sector_support", required=False)
    if market:
        outcome.add("market_support", "市场环境", market, "支持/中性/不支持由调用方判定")
    else:
        outcome.gaps.append("市场环境未提供")
    if sector:
        outcome.add("sector_support", "板块状态", sector, "主线/跟风/退潮由调用方判定")
    else:
        outcome.gaps.append("板块状态未提供")

    reward = target - entry
    risk = entry - stop
    rr = reward / risk
    outcome.add(
        "risk_reward",
        "风险回报比（R:R）",
        round(rr, 3),
        f"潜在收益 {reward:.3f} / 潜在亏损 {risk:.3f}；目标价与止损价均由调用方提供",
        "warn" if rr < 2 else "info",
    )
    stop_pct = risk / entry * 100
    outcome.add(
        "stop_distance",
        "止损距离",
        _pct_text(stop_pct),
        "止损距离过远应缩小仓位，而不是放宽纪律",
        "warn" if stop_pct > 8 else "info",
    )

    outcome.add(
        "ladder",
        "分仓路径",
        f"试错 {TRIAL_BAND[0]:g}–{TRIAL_BAND[1]:g}% → 确认 +{CONFIRM_BAND[0]:g}–{CONFIRM_BAND[1]:g}% → "
        f"加仓 +{ADD_BAND[0]:g}–{ADD_BAND[1]:g}% → 重仓 >{HEAVY_THRESHOLD:g}%",
        "重仓仅在极强势且环境支持时考虑；分仓比例是方法论默认值，不是收益承诺",
    )
    outcome.add(
        "stop_rules",
        "止损与止盈规则",
        f"价格止损 {stop:.3f}；目标止盈 {target:.3f}",
        "确认方式需由调用方补充（收盘破位/盘中破位/连续破位）；时间止盈按计划周期",
    )
    confirm = _text(config.get("stop_confirm"), "stop_confirm", required=False)
    if confirm:
        outcome.add("stop_confirm", "止损确认方式", confirm, "用于区分噪音插针与真实破位")
    else:
        outcome.gaps.append("止损确认方式未提供：无法区分噪音与真实失效")

    outcome.add(
        "invalidation",
        "失效条件清单",
        "催化证伪 / 板块转弱 / 龙头负反馈 / 放量破位 / 次日反馈差",
        "任一触发须先执行预设动作，禁止事后重新评估持有理由",
    )
    action = _text(config.get("on_invalidation"), "on_invalidation", required=False)
    if action:
        outcome.add("on_invalidation", "失效触发动作", action, "计划执行前写死，触发后不得放宽")
    else:
        outcome.gaps.append("失效触发动作未提供：计划不可执行")

    blocking: list[str] = []
    if market == "不支持":
        blocking.append("市场环境不支持")
    if sector == "退潮":
        blocking.append("板块处于退潮")
    if blocking:
        outcome.add(
            "decision",
            "执行结论",
            "不执行或降仓",
            "；".join(blocking) + "，环境不支持时敢直说不执行",
            "block",
        )
    elif all(config.get(key) is True for key in ("catalyst", "trend", "volume")) and market == "支持" and sector == "主线":
        outcome.add(
            "decision",
            "执行结论",
            "按分仓路径执行",
            "四项确认齐备；仍需先完成仓位与止损校验",
            "info",
        )
    else:
        outcome.add(
            "decision",
            "执行结论",
            "等待确认",
            "入场依据或环境信息不完整，宁可等确认",
            "warn",
        )
    return outcome


# ---------- 能力二：仓位决策 ----------
def position_size(config: dict[str, Any]) -> TradingOutcome:
    """由可承受风险反推仓位，止损距离是分母；信心高不等于该重仓。"""
    if not isinstance(config, dict):
        raise ValueError("position_size 配置必须是对象")
    outcome = TradingOutcome("position_size")
    equity = _number(config.get("account_equity"), "account_equity", minimum=0.01)
    entry = _number(config.get("entry"), "entry", minimum=0.01)
    stop = _number(config.get("stop"), "stop", minimum=0.01)
    risk_pct = _number(
        config.get("risk_pct", DEFAULT_RISK_PCT), "risk_pct", minimum=0.01, maximum=100
    )
    assert equity is not None and entry is not None and stop is not None and risk_pct is not None
    if stop >= entry:
        raise ValueError("stop 必须低于 entry；没有止损位就没有仓位计算")

    risk_budget = equity * risk_pct / 100
    per_share_risk = entry - stop
    shares = math.floor(risk_budget / per_share_risk)
    position_value = shares * entry
    position_pct = position_value / equity * 100
    stop_pct = per_share_risk / entry * 100

    outcome.add("risk_budget", "单笔风险预算", round(risk_budget, 2), f"账户 {equity:.2f} × {risk_pct:g}%")
    outcome.add("stop_distance", "止损距离", _pct_text(stop_pct), "仓位分母；距离越远仓位越小")
    outcome.add(
        "max_shares",
        "最大可承受股数",
        shares,
        "A 股按 100 股整数手时请向下取整到整手；本引擎只给风险上限",
    )
    outcome.add(
        "position_pct",
        "对应账户仓位",
        _pct_text(position_pct),
        "由风险预算反推，与主观信心无关",
        "warn" if position_pct > 20 else "info",
    )
    trial_pct = position_pct * TRIAL_BAND[1] / 100
    outcome.add(
        "trial",
        "首笔试错仓",
        _pct_text(trial_pct),
        f"按计划仓位上限的 {TRIAL_BAND[1]:g}% 计；不确定性越高越克制",
    )

    existing = _number(config.get("existing_exposure_pct"), "existing_exposure_pct", minimum=0, required=False)
    cap = _number(config.get("max_exposure_pct"), "max_exposure_pct", minimum=0, maximum=100, required=False)
    if existing is not None:
        total = existing + position_pct
        outcome.add("total_exposure", "交易后总暴露", _pct_text(total), "现有暴露 + 新仓上限")
        if cap is not None and total > cap:
            outcome.add(
                "exposure_breach",
                "总仓位越界",
                _pct_text(total - cap),
                "超过账户仓位天花板，须缩小仓位",
                "block",
            )
        elif cap is None:
            outcome.gaps.append("未提供 max_exposure_pct：无法核对总仓位天花板")
    else:
        outcome.gaps.append("未提供现有仓位 existing_exposure_pct：无法检查组合暴露")

    sector_exposure = _number(config.get("sector_exposure_pct"), "sector_exposure_pct", minimum=0, required=False)
    sector_cap = _number(config.get("max_sector_pct"), "max_sector_pct", minimum=0, maximum=100, required=False)
    if sector_exposure is not None and sector_cap is not None:
        after = sector_exposure + position_pct
        outcome.add("sector_after", "交易后行业暴露", _pct_text(after), "3 只同行业股票 = 1 笔行业仓位")
        if after > sector_cap:
            outcome.add(
                "sector_breach",
                "行业集中度越界",
                _pct_text(after - sector_cap),
                "按补充暴露处理，不作为独立头寸",
                "block",
            )
    else:
        outcome.gaps.append("未提供行业暴露与上限：无法检查相关性集中风险")

    win_rate = _number(config.get("win_rate"), "win_rate", minimum=0, maximum=100, required=False)
    odds = _number(config.get("odds"), "odds", minimum=0.01, required=False)
    if win_rate is not None and odds is not None:
        p = win_rate / 100
        edge = p - (1 - p) / odds
        if edge <= 0:
            outcome.add("kelly", "凯利参考", 0.0, "期望为负，不参与；半凯利亦不适用", "block")
        else:
            outcome.add(
                "kelly",
                "凯利参考（半凯利）",
                round(edge / 2 * 100, 2),
                "百分数口径；仅为上限参考，实际仓位仍取风险预算法结果",
                "warn",
            )
    outcome.add(
        "add_rules",
        "加仓条件",
        "逻辑强化 / 走势符合预期 / 量价配合 / 环境升级；不在浮盈基础上盲目加码",
        "减仓条件：逻辑削弱 / 走势偏离 / 环境恶化 / 达到目标",
    )
    outcome.add(
        "stress_prompt",
        "压力测试提示",
        "开盘跳空、连续不利波动、环境突变是否仍可接受",
        "不能接受即当前仓位偏大",
    )
    return outcome


# ---------- 能力三：三维止损纪律 ----------
def stop_plan(config: dict[str, Any]) -> TradingOutcome:
    """价格 + 逻辑 + 时间三维止损，并给出触发后的动作顺序。"""
    if not isinstance(config, dict):
        raise ValueError("stop_plan 配置必须是对象")
    outcome = TradingOutcome("stop_plan")
    symbol = _text(config.get("symbol"), "symbol")
    outcome.add("symbol", "标的", symbol)

    stop_price = _number(config.get("stop_price"), "stop_price", minimum=0.01)
    entry = _number(config.get("entry"), "entry", minimum=0.01, required=False)
    assert stop_price is not None
    confirm = _text(config.get("stop_confirm"), "stop_confirm", required=False)
    outcome.add(
        "price_stop",
        "价格止损",
        stop_price,
        f"确认方式：{confirm}" if confirm else "确认方式未提供（收盘/盘中/连续）",
        "info" if confirm else "warn",
    )
    if not confirm:
        outcome.gaps.append("未提供止损确认方式：无法区分瞬时插针与真实破位")

    logic_breaks = config.get("logic_breaks") or []
    if not isinstance(logic_breaks, list):
        raise ValueError("logic_breaks 必须是数组")
    if logic_breaks:
        outcome.add(
            "logic_stop",
            "逻辑止损",
            "；".join(str(item) for item in logic_breaks),
            "核心催化失效 / 板块转弱 / 龙头负反馈 / 放量破位由调用方判定",
        )
    else:
        outcome.gaps.append("未提供逻辑止损条件")

    days = _number(config.get("time_stop_days"), "time_stop_days", minimum=1, required=False)
    if days is not None:
        outcome.add("time_stop", "时间止损", f"{days:g} 个交易日", "横盘或弱势震荡占用资金达到阈值后降仓或退出")
    else:
        outcome.gaps.append("未提供时间止损天数")

    action = _text(config.get("action_on_trigger"), "action_on_trigger", required=False)
    if action:
        outcome.add("trigger_action", "触发后动作", action, "触发后禁止重新评估持有理由")
    else:
        outcome.gaps.append("未提供触发后动作：纪律不可执行")
        outcome.add(
            "trigger_sequence",
            "动作顺序（待确认）",
            "先减半观察 / 一次性退出 / 盘中打折等待确认",
            "三选一，须在触发前写死",
            "warn",
        )

    atr = _number(config.get("atr"), "atr", minimum=0, required=False)
    if atr is not None and entry is not None:
        distance = (entry - stop_price) / atr
        outcome.add(
            "atr_multiple",
            "止损距离 / ATR",
            round(distance, 2),
            "距离过小易被噪音触发；过大应缩仓而非放宽止损",
            "warn" if distance < 1 else "info",
        )

    cost = _number(config.get("cost_basis"), "cost_basis", minimum=0.01, required=False)
    if cost is not None:
        outcome.add(
            "anchoring",
            "脱锚提示",
            f"成本价 {cost:.3f}",
            "成本价不是市场变量；先判断当前是否值得持有，再进入止损框架",
            "warn",
        )
    outcome.add(
        "noise_rule",
        "噪音与真失效区分",
        "快速插针通常诱空；连续多日趋势性破位才是真失效",
        "关键位触碰 ≠ 突破，需收盘确认或次日延续",
    )
    return outcome


# ---------- 能力四：持仓体检 ----------
def portfolio_checkup(config: dict[str, Any]) -> TradingOutcome:
    """从组合视角体检：先画像，再点结构性问题，最后给调整优先级。"""
    if not isinstance(config, dict):
        raise ValueError("portfolio_checkup 配置必须是对象")
    outcome = TradingOutcome("portfolio_checkup")
    positions = _mapping(config.get("positions"), "positions")
    if not positions:
        outcome.gaps.append("未提供持仓：无法体检")
        return outcome

    sectors: dict[str, float] = {}
    styles: dict[str, float] = {}
    total_weight = 0.0
    weighted_vol = 0.0
    for index, item in enumerate(positions):
        weight = _number(item.get("weight_pct"), f"positions[{index}].weight_pct", minimum=0, maximum=100)
        assert weight is not None
        total_weight += weight
        sector = _text(item.get("sector"), f"positions[{index}].sector", required=False) or "未分类"
        style = _text(item.get("style"), f"positions[{index}].style", required=False) or "未分类"
        sectors[sector] = sectors.get(sector, 0.0) + weight
        styles[style] = styles.get(style, 0.0) + weight
        vol = _number(item.get("volatility_pct"), f"positions[{index}].volatility_pct", minimum=0, required=False)
        if vol is not None:
            weighted_vol += vol * weight / 100

    outcome.add("count", "持仓数量", len(positions), f"总权重 {_pct_text(total_weight)}")
    top_sector = max(sectors.items(), key=lambda pair: pair[1]) if sectors else ("—", 0.0)
    outcome.add(
        "sector_concentration",
        "最大行业暴露",
        f"{top_sector[0]} {_pct_text(top_sector[1])}",
        "按调用方给出的行业标签聚合",
        "warn" if top_sector[1] > 30 else "info",
    )
    outcome.add(
        "style_profile",
        "风格分布",
        "；".join(f"{key} {_pct_text(value)}" for key, value in sorted(styles.items())),
        "成长/价值/周期/防守由调用方标注",
    )
    if weighted_vol:
        outcome.add("weighted_vol", "加权波动率", _pct_text(weighted_vol), "仅使用调用方提供的波动率")

    if len(positions) > MAX_TRACKED_POSITIONS:
        outcome.add(
            "tracking_risk",
            "跟踪失效风险",
            len(positions),
            f"超过 {MAX_TRACKED_POSITIONS} 只，个人投资者基本失控",
            "warn",
        )
    if top_sector[1] > 30:
        outcome.add("sector_risk", "行业集中风险", _pct_text(top_sector[1]), "高相关标的应视为同一笔仓位", "warn")

    layers: dict[str, list[str]] = {"进攻核心仓": [], "稳定器仓": [], "观察仓": [], "问题仓": []}
    problems: list[str] = []
    for index, item in enumerate(positions):
        ticker = _text(item.get("ticker"), f"positions[{index}].ticker")
        weight = _number(item.get("weight_pct"), f"positions[{index}].weight_pct", minimum=0, maximum=100) or 0
        logic = _number(item.get("logic_score"), f"positions[{index}].logic_score", minimum=0, maximum=5, required=False)
        trend = _number(item.get("trend_score"), f"positions[{index}].trend_score", minimum=0, maximum=5, required=False)
        vol = _number(item.get("volatility_pct"), f"positions[{index}].volatility_pct", minimum=0, required=False)
        if logic is None or trend is None:
            problems.append(f"{ticker}：逻辑/趋势评分缺失，无法分层")
            layers["观察仓"].append(ticker)
            continue
        if logic <= 2 or trend <= 2:
            layers["问题仓"].append(ticker)
        elif logic >= 4 and trend >= 4:
            layers["进攻核心仓"].append(ticker)
        elif vol is not None and vol <= 15 and logic >= 3:
            layers["稳定器仓"].append(ticker)
        else:
            layers["观察仓"].append(ticker)
        if logic <= 2 and weight > 5:
            problems.append(f"{ticker}：逻辑弱但权重 {_pct_text(weight)}，优先处理")

    for layer, tickers in layers.items():
        outcome.add(
            f"layer_{layer}",
            layer,
            "、".join(tickers) if tickers else "无",
            "分层依据调用方给出的逻辑与趋势评分",
        )
    outcome.gaps.extend(problems)
    outcome.add(
        "priority",
        "调整优先级",
        "先砍逻辑最弱的跟风仓 → 优化重复暴露 → 提高核心仓 → 最后考虑加新标的",
        "解套不是机械补仓：逻辑还在且被错杀才补，逻辑破坏就换",
    )
    outcome.add(
        "total_position",
        "总仓位判断",
        _pct_text(total_weight),
        "偏高/合理/偏低需结合调用方提供的市场状态判断",
        "info",
    )
    return outcome


# ---------- 能力五：压力测试 ----------
def stress_test(config: dict[str, Any]) -> TradingOutcome:
    """按调用方提供的冲击情景计算组合损失与止损触发，不内置历史行情。"""
    if not isinstance(config, dict):
        raise ValueError("stress_test 配置必须是对象")
    outcome = TradingOutcome("stress_test")
    positions = _mapping(config.get("positions"), "positions")
    scenarios = _mapping(config.get("scenarios"), "scenarios")
    if not positions or not scenarios:
        outcome.gaps.append("未提供持仓或情景：无法压力测试")
        return outcome

    base: list[tuple[str, float, float | None]] = []
    for index, item in enumerate(positions):
        ticker = _text(item.get("ticker"), f"positions[{index}].ticker")
        weight = _number(item.get("weight_pct"), f"positions[{index}].weight_pct", minimum=0, maximum=100)
        assert weight is not None
        stop_pct = _number(item.get("stop_pct"), f"positions[{index}].stop_pct", minimum=0.01, required=False)
        base.append((ticker, weight, stop_pct))

    total_weight = sum(weight for _, weight, _ in base)
    outcome.add("total_weight", "持仓总权重", _pct_text(total_weight), "未配置现金部分不参与冲击计算")

    for index, scenario in enumerate(scenarios):
        name = _text(scenario.get("name"), f"scenarios[{index}].name")
        shocks = scenario.get("shocks") or {}
        if not isinstance(shocks, dict):
            raise ValueError(f"scenarios[{index}].shocks 必须是对象")
        loss = 0.0
        hits: list[str] = []
        missing: list[str] = []
        for ticker, weight, stop_pct in base:
            raw = shocks.get(ticker)
            shock = _number(raw, f"scenarios[{index}].shocks.{ticker}", required=False)
            if shock is None:
                missing.append(ticker)
                continue
            contribution = weight / 100 * shock
            loss += contribution
            if stop_pct is not None and shock <= -stop_pct:
                hits.append(f"{ticker} 触发止损（{_pct_text(shock)} ≤ -{stop_pct:g}%）")
        outcome.add(
            f"scenario_{index}",
            f"情景：{name}",
            _pct_text(loss),
            f"按权重加权的组合冲击；止损触发：{'；'.join(hits) if hits else '无'}",
            "warn" if loss < -10 or hits else "info",
        )
        if missing:
            outcome.gaps.append(f"情景「{name}」缺少冲击值：{'、'.join(missing)}")

    outcome.add(
        "tail_warning",
        "尾部风险提示",
        "VaR 不是最大损失；极端行情下相关性会上升，分散收益需打折",
        "压力情景由调用方定义；本引擎不内置历史危机数据",
        "warn",
    )
    outcome.add(
        "var_note",
        "VaR/CVaR 口径",
        "可复用 quant 模块的历史模拟 VaR/CVaR（95% / 99%）",
        "需要调用方提供收益序列；无序列时输出缺口而非估算值",
    )
    return outcome


# ---------- 能力六：监控告警规则 ----------
def monitor_rules(config: dict[str, Any]) -> TradingOutcome:
    """输出 14 类可直接配置的预警规则与默认阈值，缺输入的条件显式标注。"""
    if not isinstance(config, dict):
        raise ValueError("monitor_rules 配置必须是对象")
    outcome = TradingOutcome("monitor_rules")
    symbol = _text(config.get("symbol"), "symbol")
    asset_type = _text(config.get("asset_type"), "asset_type", required=False) or "A股"
    outcome.add("symbol", "标的", symbol, f"资产类型：{asset_type}")
    outcome.add(
        "cadence",
        "扫描节奏",
        "盘中高频（如 5 分钟）/ 午休降频 / 收盘后低频",
        "指标类规则逐只串行拉 K 线，建议同时开启 ≤ 20 只",
    )
    enabled = config.get("enabled") or []
    if not isinstance(enabled, list):
        raise ValueError("enabled 必须是规则名称数组")
    enabled_set = {str(item) for item in enabled}
    for name, threshold, level, note in MONITOR_DEFAULTS:
        active = not enabled_set or name in enabled_set
        outcome.add(
            f"rule_{name}",
            name,
            threshold,
            f"级别：{level}；{note}" + ("" if active else "（未启用）"),
            "info" if active else "warn",
        )
    cost = _number(config.get("cost_basis"), "cost_basis", minimum=0.01, required=False)
    if cost is None:
        outcome.gaps.append("未提供成本价：成本止盈/止损/动态止盈规则无法实盘计算")
    avg_volume = _number(config.get("avg_volume"), "avg_volume", minimum=0, required=False)
    if avg_volume is None:
        outcome.gaps.append("未提供均量：成交量异动规则无法实盘计算")
    outcome.add(
        "confirmation",
        "触发确认标准",
        "关键位触碰 ≠ 突破；向上需放量+收盘确认，向下需放量+跌幅且不能快速收回",
        "避免盘中插针与消息冲击造成误报",
    )
    outcome.add(
        "target_hit",
        "目标价触发处理",
        "到价不必然卖出：看兑现度与新催化；强势穿越重新评估，触价回落警惕兑现",
        "可采用先卖 1/3 锁利、剩余跟趋势",
    )
    return outcome


# ---------- 能力七：交易复盘 ----------
def journal_review(config: dict[str, Any]) -> TradingOutcome:
    """用已有成交记录复盘纪律，不评价未提供的交易。"""
    if not isinstance(config, dict):
        raise ValueError("journal_review 配置必须是对象")
    outcome = TradingOutcome("journal_review")
    trades = _mapping(config.get("trades"), "trades")
    if not trades:
        outcome.gaps.append("未提供交易记录：无法复盘")
        return outcome
    pnls: list[float] = []
    # 按交易配对保存，避免部分交易缺 holding_days 时与 pnls 错位
    holding_days: list[tuple[float, float]] = []
    followed = 0
    for index, trade in enumerate(trades):
        pnl = _number(trade.get("pnl"), f"trades[{index}].pnl")
        assert pnl is not None
        pnls.append(pnl)
        days = _number(trade.get("holding_days"), f"trades[{index}].holding_days", minimum=0, required=False)
        if days is not None:
            holding_days.append((pnl, days))
        flag = trade.get("followed_plan")
        if flag is not None:
            followed += 1 if _boolean(flag, f"trades[{index}].followed_plan") else 0

    wins = [value for value in pnls if value > 0]
    losses = [value for value in pnls if value < 0]
    win_rate = len(wins) / len(pnls) * 100
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    outcome.add("count", "复盘笔数", len(pnls))
    outcome.add("win_rate", "胜率", _pct_text(win_rate))
    outcome.add("avg_win", "平均盈利", round(avg_win, 2))
    outcome.add("avg_loss", "平均亏损", round(avg_loss, 2))
    if avg_loss > 0:
        outcome.add(
            "payoff",
            "盈亏比",
            round(avg_win / avg_loss, 3),
            "平均盈利 / 平均亏损",
            "warn" if avg_win / avg_loss < 1 else "info",
        )
    else:
        outcome.gaps.append("无亏损样本：无法计算盈亏比")
    expectation = sum(pnls) / len(pnls)
    outcome.add(
        "expectation",
        "单笔期望",
        round(expectation, 2),
        "为负说明系统不可持续，与胜率高低无关",
        "warn" if expectation < 0 else "info",
    )
    streak = 0
    worst_streak = 0
    for value in pnls:
        streak = streak + 1 if value < 0 else 0
        worst_streak = max(worst_streak, streak)
    outcome.add("worst_streak", "最大连续亏损笔数", worst_streak)

    if followed:
        rate = followed / len(pnls) * 100
        outcome.add(
            "discipline",
            "计划执行率",
            _pct_text(rate),
            "只统计调用方明确标注是否按计划执行的交易",
            "warn" if rate < 80 else "info",
        )
    else:
        outcome.gaps.append("未标注是否按计划执行：无法统计纪律执行率")
    if holding_days and losses and wins:
        win_days = [days for pnl, days in holding_days if pnl > 0]
        loss_days = [days for pnl, days in holding_days if pnl < 0]
        if win_days and loss_days:
            avg_win_days = sum(win_days) / len(win_days)
            avg_loss_days = sum(loss_days) / len(loss_days)
            if avg_loss_days > avg_win_days * 1.5:
                outcome.add(
                    "disposal_effect",
                    "处置效应提示",
                    f"亏损单平均持有 {avg_loss_days:.1f} 天，盈利单 {avg_win_days:.1f} 天",
                    "亏损单持有更久是典型纪律问题",
                    "warn",
                )
        else:
            outcome.gaps.append("盈利单或亏损单缺少持有天数：无法核对处置效应")
    return outcome


CAPABILITIES = {
    "trade_plan": trade_plan,
    "position_size": position_size,
    "stop_plan": stop_plan,
    "portfolio_checkup": portfolio_checkup,
    "stress_test": stress_test,
    "monitor_rules": monitor_rules,
    "journal_review": journal_review,
}


def run(capability: str, config: dict[str, Any]) -> TradingOutcome:
    """按能力名分发；未知能力直接拒绝，不静默返回空结果。"""
    if capability not in CAPABILITIES:
        raise ValueError(
            f"未知交易员能力 {capability!r}；可选：{', '.join(sorted(CAPABILITIES))}"
        )
    return CAPABILITIES[capability](config)


__all__ = [
    "CAPABILITIES",
    "TRADER_DISCLAIMER",
    "TradingItem",
    "TradingOutcome",
    "journal_review",
    "monitor_rules",
    "portfolio_checkup",
    "position_size",
    "run",
    "stop_plan",
    "stress_test",
    "trade_plan",
]
