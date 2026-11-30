'use strict';

var METRICS = [
  'cumulative_return', 'annualized_return', 'volatility', 'max_drawdown',
  'var', 'cvar', 'sharpe', 'sortino', 'calmar',
  'sma', 'ema', 'rsi', 'macd', 'bollinger'
];
var LABELS = {
  cumulative_return: '累计收益率', annualized_return: '年化收益率',
  volatility: '年化波动率', max_drawdown: '最大回撤',
  var: '历史模拟 VaR', cvar: '历史模拟 CVaR',
  sharpe: '夏普比率', sortino: '索提诺比率', calmar: '卡玛比率',
  sma: 'SMA', ema: 'EMA', rsi: 'RSI', macd: 'MACD', bollinger: '布林带'
};

var TRADING_EXAMPLES = {
  trade_plan: {
    symbol: '示例标的', position: '趋势中继', catalyst: true, trend: true, volume: true,
    market_support: '支持', sector_support: '主线', entry: 10, stop: 9.2, target: 12,
    stop_confirm: '收盘破位', on_invalidation: '减半观察', horizon_days: 10
  },
  position_size: {
    account_equity: 100000, entry: 10, stop: 9.2, risk_pct: 1,
    existing_exposure_pct: 30, max_exposure_pct: 60,
    sector_exposure_pct: 10, max_sector_pct: 30
  },
  stop_plan: {
    symbol: '示例标的', entry: 10, stop_price: 9.2, stop_confirm: '收盘破位',
    logic_breaks: ['核心催化落空', '板块转弱'], time_stop_days: 10,
    action_on_trigger: '减半观察', atr: 0.8, cost_basis: 10.5
  },
  portfolio_checkup: {
    positions: [
      { ticker: 'A', weight_pct: 35, sector: '科技', style: '成长', volatility_pct: 22, logic_score: 4, trend_score: 4 },
      { ticker: 'B', weight_pct: 25, sector: '科技', style: '成长', volatility_pct: 20, logic_score: 2, trend_score: 2 },
      { ticker: 'C', weight_pct: 20, sector: '消费', style: '价值', volatility_pct: 12, logic_score: 4, trend_score: 3 }
    ]
  },
  stress_test: {
    positions: [
      { ticker: 'A', weight_pct: 35, stop_pct: 8 },
      { ticker: 'B', weight_pct: 25, stop_pct: 8 }
    ],
    scenarios: [
      { name: '指数下跌 10%', shocks: { A: -12, B: -9 } },
      { name: '流动性收紧', shocks: { A: -18, B: -14 } }
    ]
  },
  monitor_rules: { symbol: '示例标的', asset_type: 'A股', cost_basis: 10, avg_volume: 50000 },
  journal_review: {
    trades: [
      { symbol: 'A', pnl: 1200, holding_days: 3, followed_plan: true },
      { symbol: 'B', pnl: -800, holding_days: 12, followed_plan: false },
      { symbol: 'C', pnl: 600, holding_days: 4, followed_plan: true }
    ]
  }
};

function $(id) { return document.getElementById(id); }

function esc(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
  });
}

function fmt(value, digits) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
  return value.toFixed(digits == null ? 2 : digits);
}

function setHTML(id, html) {
  // 统一为表格套一层可横向滚动容器，窄屏不撑破布局
  var wrapped = String(html)
    .replace(/<table(?=[\s>])/g, '<div class="table-wrap"><table')
    .replace(/<\/table>/g, '</table></div>');
  $(id).innerHTML = wrapped;
}

function showError(id, err) {
  var msg = err && err.message ? err.message : String(err);
  setHTML(id, '<div class="error">' + esc(msg) + '</div>');
}

function loadingHTML(text) {
  return '<div class="loading"><span class="spinner"></span>' + esc(text) + '</div>';
}

function toast(message, kind) {
  var host = $('toast-host');
  if (!host) return;
  var el = document.createElement('div');
  el.className = 'toast ' + (kind === 'err' ? 'err' : 'ok');
  el.textContent = message;
  host.appendChild(el);
  setTimeout(function () {
    el.style.transition = 'opacity .25s ease, transform .25s ease';
    el.style.opacity = '0';
    el.style.transform = 'translateX(16px)';
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 260);
  }, 3200);
}

function svgIcon(path) {
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
}

var ICONS = {
  skills: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  feedback: '<path d="M4 4.5h16v11H9l-5 4z"/><path d="M8 9h8M8 12.5h5"/>',
  portfolio: '<path d="M12 3v9l7.8 4.5A9 9 0 1 1 12 3z"/><path d="M15 3.5A9 9 0 0 1 21 12h-6z"/>',
  health: '<path d="M2.5 12h4l2.2-5.5 3.1 11 2.4-6.5 1.6 3.5h5.7"/>',
  research: '<path d="M6 2.5h8l4 4v15H6z"/><path d="M14 2.5v5h4"/><path d="M9 12h6M9 16h6"/>',
  quant: '<path d="M3 20h18"/><path d="M4 16l5-5 3.5 2.5L20 6"/><path d="M16 6h4v4"/>',
  trading: '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>',
  monitor: '<path d="M18 8.5a6 6 0 0 0-12 0c0 6.5-3 7.5-3 9.5h18c0-2-3-3-3-9.5"/><path d="M10 21h4"/>',
  broker: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 12h9m-3.5-3.5L16 12l-3.5 3.5"/>',
  market: '<path d="M3 17l5-5 4 3 6-8"/><path d="M3 21h18"/>',
  screener: '<path d="M3 5h18l-7 8v6l-4 2v-8z"/>',
  database: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7"/>',
  advanced: '<path d="M4 19V9m5 10V5m5 14v-7m5 7V8"/><path d="M2 21h20"/>'
};

var PAGES = {
  overview: ['工作台 / 总览', '总览', '研究、量化、交易纪律、监控、受控执行与反馈闭环，统一在一处。'],
  research: ['研究与数据 / 研究报告', '研究报告', '收集证据 → 综合 → 审计 → 输出，每条结论都带来源、时点与等级。'],
  quant: ['研究与数据 / 量化分析', '量化分析', '输入你自己的价格或收益序列，计算收益、风险与技术指标，不补造历史数据。'],
  screener: ['研究与数据 / 三周期选股', '三周期选股', '超短线 / 短线 / 中长线三套因子体系，接真实日 K 做规则化排序，每个观测值都带出处。'],
  market: ['研究与数据 / 行情与组合', '行情与组合', '第三方实时行情只用于取价；持仓与现金保存在本地，不落盘外部价格。'],
  trading: ['交易与执行 / 交易员工作台', '交易员工作台', '把显式给出的条件转成计划、仓位、止损、体检、压力测试与复盘清单。'],
  monitor: ['交易与执行 / 监控告警', '监控告警', '14 类预警规则、冷却去重与 JSONL 告警台账，可单次扫描或 CLI 常驻。'],
  broker: ['交易与执行 / 券商下单', '券商下单', '预演 → 显式确认 → 适配器三段风控；默认纸面撮合，不发送真实资金委托。'],
  journal: ['交易与执行 / 交易复盘', '交易复盘', '从本地成交台账重建持仓与已实现盈亏，统计胜率、盈亏比、期望与纪律问题。'],
  health: ['系统与协作 / 数据源健康', '数据源健康', '记录本进程最近一次真实调用的状态、耗时与失败原因，重启后重置。'],
  feedback: ['系统与协作 / 反馈闭环', '反馈闭环', '结构化反馈台账、issue 正文导出与状态标签同步，供社区共建。'],
  database: ['系统与协作 / 本地数据库', '本地数据库', '标准库 SQLite 统一归档本机数据，支持只读 SQL 查询、幂等导入与全库导出。'],
  advanced: ['交易与执行 / 进阶分析', '进阶分析', '事件驱动回测、组合风险模型与告警编排：验证规则、量化风险，但绝不把告警当成买入信号。']
};

function activateTab(name, writeHash) {
  if (!PAGES[name]) name = 'overview';
  var btn = document.querySelector('.tab[data-tab="' + name + '"]');
  var panel = $('tab-' + name);
  if (!btn || !panel) return;
  Array.prototype.forEach.call(document.querySelectorAll('.tab'), function (t) { t.classList.remove('active'); });
  Array.prototype.forEach.call(document.querySelectorAll('.panel'), function (p) { p.classList.remove('active'); });
  btn.classList.add('active');
  panel.classList.add('active');
  var meta = PAGES[name];
  $('page-eyebrow').textContent = meta[0];
  $('page-title').textContent = meta[1];
  $('page-desc').textContent = meta[2];
  document.title = meta[1] + ' · OpenAlpha 金融一体化工作台';
  if (writeHash !== false) {
    try { history.replaceState(null, '', '#' + name); } catch (e) { /* 忽略受限环境 */ }
  }
  if (window.scrollY > 0) window.scrollTo({ top: 0, behavior: 'smooth' });
}

function gotoTab(name) { activateTab(name); }

var QUICK_LINKS = [
  { tab: 'research', title: '研究报告', desc: '证据链与发布审计', icon: 'research' },
  { tab: 'quant', title: '量化分析', desc: '收益 / 风险 / 技术指标', icon: 'quant' },
  { tab: 'screener', title: '三周期选股', desc: '超短 / 短线 / 中长线', icon: 'screener' },
  { tab: 'trading', title: '交易员规则', desc: '七项纪律与检查清单', icon: 'trading' },
  { tab: 'monitor', title: '监控告警', desc: '14 类规则与告警台账', icon: 'monitor' },
  { tab: 'broker', title: '券商下单', desc: '风控预演与纸面撮合', icon: 'broker' },
  { tab: 'market', title: '行情与组合', desc: '实时取价与本地持仓', icon: 'market' },
  { tab: 'health', title: '数据源健康', desc: '调用状态与失败原因', icon: 'health' },
  { tab: 'feedback', title: '反馈闭环', desc: '台账与 issue 同步', icon: 'feedback' },
  { tab: 'database', title: '本地数据库', desc: 'SQLite 归档与只读 SQL', icon: 'database' },
  { tab: 'advanced', title: '进阶分析', desc: '回测 · 组合风险 · 编排', icon: 'advanced' }
];

async function api(path, options) {
  var opts = options || {};
  var response = await fetch(path, {
    method: opts.method || 'GET',
    headers: opts.body ? { 'Content-Type': 'application/json' } : {},
    body: opts.body
  });
  var data;
  try { data = await response.json(); } catch (e) { throw new Error('服务返回了非 JSON 内容'); }
  if (!response.ok) throw new Error(data.error || ('HTTP ' + response.status));
  return data;
}

function listBlock(title, items, tagClass) {
  if (!items || !items.length) return '';
  var body = items.map(function (item) {
    return '<li>' + esc(typeof item === 'string' ? item : (item.note || item.statement || JSON.stringify(item))) + '</li>';
  }).join('');
  return '<h3>' + esc(title) + '</h3><ul class="plain-list ' + (tagClass || '') + '">' + body + '</ul>';
}

function renderReport(report) {
  var html = '<div class="card"><h2>' + esc(report.question) + '</h2>';
  html += '<p class="hint">' + esc(report.schema_version) + ' · 生成于 ' + esc(report.generated_at) + '</p>';
  var findings = report.findings || [];
  if (findings.length) {
    html += '<h3>结论与证据</h3>';
    findings.forEach(function (finding) {
      html += '<div class="finding"><div class="statement">' + esc(finding.statement) + '</div>';
      if (finding.caveat) html += '<p class="hint">注意：' + esc(finding.caveat) + '</p>';
      html += '<ul class="evidence-list">';
      (finding.evidence || []).forEach(function (ev) {
        var value = ev.value == null ? '' : ' · 数值 ' + esc(ev.value) + (ev.unit ? esc(ev.unit) : '');
        html += '<li>' + esc(ev.statement) + value + '<br><span class="tag">' + esc(ev.citation) + '</span>' +
          '<span class="tag">' + esc(ev.quality) + '</span></li>';
      });
      html += '</ul></div>';
    });
  } else {
    html += '<div class="notice">没有可输出的结论。请查看下方数据缺口，不要自行补数。</div>';
  }
  html += listBlock('数据缺口', report.gaps);
  html += listBlock('审计标记', report.flags);
  html += listBlock('证据分歧', report.conflicts);
  html += '<p class="disclaimer-text">' + esc(report.disclaimer) + '</p></div>';
  setHTML('research-result', html);
}

function drawLine(values) {
  if (!Array.isArray(values) || values.length < 2) return '';
  var nums = values.map(Number).filter(function (n) { return Number.isFinite(n); });
  if (nums.length < 2) return '';

  var width = 680, height = 248;
  var padL = 52, padR = 22, padT = 34, padB = 32;
  var min = Math.min.apply(null, nums), max = Math.max.apply(null, nums);
  var raw = max - min || Math.max(Math.abs(max) * 0.1, 1);
  var lo = min - raw * 0.14, hi = max + raw * 0.14, span = hi - lo;
  var rising = nums[nums.length - 1] >= nums[0];
  var color = rising ? '#d62b2b' : '#0c9a60'; // 红涨绿跌
  var xAt = function (i) { return padL + i * (width - padL - padR) / (nums.length - 1); };
  var yAt = function (v) { return height - padB - (v - lo) / span * (height - padT - padB); };

  var path = nums.map(function (v, i) {
    return (i ? 'L' : 'M') + xAt(i).toFixed(1) + ' ' + yAt(v).toFixed(1);
  }).join(' ');
  var base = height - padB;
  var area = path + ' L' + xAt(nums.length - 1).toFixed(1) + ' ' + base +
    ' L' + xAt(0).toFixed(1) + ' ' + base + ' Z';

  var grid = '';
  for (var g = 0; g <= 4; g++) {
    var gv = lo + span * g / 4;
    var gy = yAt(gv).toFixed(1);
    grid += '<line x1="' + padL + '" y1="' + gy + '" x2="' + (width - padR) + '" y2="' + gy +
      '" stroke="#eef2f7" stroke-width="1" stroke-dasharray="3 4"/>' +
      '<text x="' + (padL - 8) + '" y="' + (Number(gy) + 3.5).toFixed(1) +
      '" text-anchor="end" fill="#9aa7b8" font-size="10">' + fmt(gv, 2) + '</text>';
  }

  var lastX = xAt(nums.length - 1).toFixed(1), lastY = yAt(nums[nums.length - 1]).toFixed(1);
  var firstX = xAt(0).toFixed(1), firstY = yAt(nums[0]).toFixed(1);
  return '<div class="chart-box"><svg viewBox="0 0 ' + width + ' ' + height + '" role="img" aria-label="输入价格序列走势图">' +
    '<defs><linearGradient id="oaChartGrad" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0%" stop-color="' + color + '" stop-opacity="0.26"/>' +
    '<stop offset="100%" stop-color="' + color + '" stop-opacity="0.01"/>' +
    '</linearGradient></defs>' +
    '<text x="' + padL + '" y="18" fill="#718096" font-size="11">输入序列走势 · ' + nums.length +
    ' 个点 · 首 ' + fmt(nums[0]) + ' → 末 ' + fmt(nums[nums.length - 1]) + '</text>' +
    grid +
    '<line x1="' + padL + '" y1="' + base + '" x2="' + (width - padR) + '" y2="' + base + '" stroke="#dfe6ef"/>' +
    '<path d="' + area + '" fill="url(#oaChartGrad)"/>' +
    '<path d="' + path + '" fill="none" stroke="' + color + '" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>' +
    '<circle cx="' + firstX + '" cy="' + firstY + '" r="3.2" fill="#fff" stroke="' + color + '" stroke-width="2"/>' +
    '<circle cx="' + lastX + '" cy="' + lastY + '" r="4.2" fill="' + color + '" stroke="#fff" stroke-width="2"/>' +
    '<text x="' + (width - padR) + '" y="' + (base + 20) + '" text-anchor="end" fill="#9aa7b8" font-size="10">序列序号 →</text>' +
    '</svg></div>';
}

function renderQuant(data) {
  var results = data.results || [];
  var html = '<div class="card"><h2>量化结果</h2>';
  html += '<p class="hint">来源：' + esc(data.source) + ' · 时点：' + esc(data.as_of || '未标注') +
    ' · 等级：' + esc(data.quality) + '</p>';
  if (results.length) {
    html += '<div class="grid cards">';
    results.forEach(function (item) {
      var cls = item.value > 0 ? 'up' : (item.value < 0 ? 'down' : '');
      html += '<div class="metric-card"><div class="metric-label">' + esc(item.label) + '</div>' +
        '<div class="metric-value ' + cls + '">' + fmt(item.value) + (item.unit ? ' ' + esc(item.unit) : '') + '</div>' +
        '<div class="metric-detail">' + esc(item.detail || item.metric) + '</div></div>';
    });
    html += '</div>';
  } else {
    html += '<div class="notice">没有可计算指标，请检查输入与数据缺口。</div>';
  }
  html += listBlock('数据缺口', data.gaps);
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('quant-result', html);

  var chart = '';
  if ($('quant-input-type').value === 'prices') {
    try { chart = drawLine(JSON.parse($('quant-prices').value)); } catch (e) { chart = ''; }
  }
  if (chart) $('quant-result').insertAdjacentHTML('beforeend', chart);
}

var SCREENER_HORIZONS = [];
var SCREENER_META = {};

function renderScreenerHorizonInfo() {
  var key = $('screener-horizon').value;
  var horizon = null;
  for (var i = 0; i < SCREENER_HORIZONS.length; i++) {
    if (SCREENER_HORIZONS[i].key === key) horizon = SCREENER_HORIZONS[i];
  }
  if (!horizon) return;
  var factorRows = (horizon.factors || []).map(function (factor) {
    return '<tr><td>' + esc(factor.label) + '</td><td>' + fmt(factor.weight * 100, 0) + '%</td>' +
      '<td>' + esc(factor.rule) + '</td></tr>';
  }).join('');
  setHTML('screener-horizons',
    '<div class="grid two">' +
      '<div><h3>周期口径</h3><table><tbody>' +
      '<tr><td>持仓周期</td><td>' + esc(horizon.holding_period) + '</td></tr>' +
      '<tr><td>最少日 K</td><td>' + esc(horizon.min_bars) + ' 条</td></tr>' +
      '<tr><td>因子侧重</td><td>' + esc(horizon.focus) + '</td></tr>' +
      '<tr><td>风险提示</td><td>' + esc(horizon.risk_note) + '</td></tr>' +
      '</tbody></table></div>' +
      '<div><h3>因子与权重（方法论默认值）</h3><table><thead><tr><th>因子</th><th>权重</th><th>评分口径</th></tr></thead><tbody>' +
      factorRows + '</tbody></table></div>' +
    '</div>' +
    '<p class="hint">' + esc(SCREENER_META.methodology || '') + '</p>' +
    '<p class="disclaimer-text">' + esc(SCREENER_META.disclaimer || '') + '</p>');
  $('screener-hint').textContent = horizon.focus;
}

async function loadScreenerHorizons() {
  try {
    var data = await api('/api/screener/horizons');
    SCREENER_HORIZONS = data.horizons || [];
    SCREENER_META = data;
    $('screener-horizon').innerHTML = SCREENER_HORIZONS.map(function (h) {
      return '<option value="' + esc(h.key) + '">' + esc(h.label) + ' · ' + esc(h.holding_period) + '</option>';
    }).join('');
    renderScreenerHorizonInfo();
  } catch (err) { showError('screener-horizons', err); }
}

function renderScreener(data) {
  var candidates = data.candidates || [];
  var gaps = data.gaps || [];
  var html = '<div class="card"><h2>' + esc(data.label) + ' · 规则化选股结果</h2>';
  html += '<p class="hint">' + esc(data.schema_version) + ' · 数据时点 ' + esc(data.as_of || '缺失') +
    ' · 候选 ' + data.universe_size + ' 只 · 有效评分 ' + data.scored_count + ' 只 · 入选观察 ' + data.selected_count + ' 只</p>';
  html += '<div class="grid cards">' +
    '<div class="metric-card"><div class="metric-label">候选池</div><div class="metric-value">' + data.universe_size + '</div><div class="metric-detail">' +
    (data.pool ? esc(data.pool.horizon) + ' · ' + esc(data.pool.as_of || '时点缺失') : '由调用方显式提供') + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">有效评分</div><div class="metric-value">' + data.scored_count + '</div><div class="metric-detail">日 K 满足周期门槛</div></div>' +
    '<div class="metric-card"><div class="metric-label">入选观察</div><div class="metric-value up">' + data.selected_count + '</div><div class="metric-detail">得分 ≥ ' + fmt(SCREENER_META.pass_score || 60, 0) + ' 且在前 ' + (data.top_n || 5) + ' 名</div></div>' +
    '<div class="metric-card"><div class="metric-label">数据缺口</div><div class="metric-value">' + gaps.length + '</div><div class="metric-detail">缺失项不补造</div></div>' +
    '</div>';
  var sources = data.data_sources || [];
  if (sources.length) {
    html += '<p class="hint">数据源：' + sources.map(function (s) {
      return esc(s.name) + '（' + esc(s.quality) + ' · ' + esc(s.used_for) + '）';
    }).join('；') + '</p>';
  }
  html += '<p class="hint">下表展示全部有效评分标的，★ 为入选观察（达标且进入前 ' + (data.top_n || 5) + ' 名）；未标星者仅为规则排序参考。</p>';
  html += '<table><thead><tr><th>排名</th><th>代码</th><th>总分</th><th>状态</th><th>置信度</th><th>主要命中理由</th></tr></thead><tbody>';
  if (!candidates.length) html += '<tr><td colspan="6">没有可用候选，请查看数据缺口。</td></tr>';
  candidates.forEach(function (c) {
    var status = c.status === 'pass' ? '入选观察' : (c.status === 'watch' ? '观察' : '数据不足');
    var cls = c.status === 'pass' ? 'up' : (c.status === 'insufficient_data' ? 'down' : '');
    html += '<tr><td>' + (c.rank == null ? '—' : c.rank) + '</td><td>' + esc(c.symbol) + (c.selected ? ' ★' : '') + '</td>' +
      '<td class="' + cls + '">' + (c.score == null ? '—' : fmt(c.score)) + '</td>' +
      '<td><span class="tag ' + (c.status === 'pass' ? 'ok' : (c.status === 'insufficient_data' ? 'error' : 'warn')) + '">' + status + '</span></td>' +
      '<td>' + esc(c.confidence) + '</td><td>' + esc((c.reasons || []).slice(0, 2).join('；')) + '</td></tr>';
  });
  html += '</tbody></table>';
  html += '<h3>因子明细与证据链</h3>';
  candidates.forEach(function (c) {
    var factors = c.factors || [];
    html += '<details class="screen-detail"><summary>' + esc(c.symbol) + ' · ' +
      (c.score == null ? '数据不足' : fmt(c.score) + ' 分') + ' · ' + factors.length + ' 个因子（点开查看口径与出处）</summary>';
    html += '<table><thead><tr><th>因子</th><th>观测值</th><th>得分</th><th>归一化权重</th><th>命中</th><th>评分口径</th><th>证据（来源 / 时点 / 等级）</th></tr></thead><tbody>';
    if (!factors.length) html += '<tr><td colspan="7">无因子输出</td></tr>';
    factors.forEach(function (f) {
      var obs = (f.observations || []).map(function (o) {
        return esc(o.label) + ' ' + fmt(o.value) + esc(o.unit || '') + '<br><span class="hint">' +
          esc(o.source) + ' · ' + esc(o.as_of) + ' · ' + esc(o.quality) + '</span>';
      }).join('<br>');
      html += '<tr><td>' + esc(f.label) + '</td><td>' + esc(f.display) + '</td>' +
        '<td class="' + (f.score != null && f.score >= 60 ? 'up' : '') + '">' + (f.score == null ? '—' : fmt(f.score)) + '</td>' +
        '<td>' + fmt(f.weight * 100, 1) + '%</td>' +
        '<td>' + (f.passed == null ? '<span class="tag warn">缺数据</span>' : (f.passed ? '<span class="tag ok">命中</span>' : '<span class="tag">未命中</span>')) + '</td>' +
        '<td>' + esc(f.rule) + '</td><td>' + obs + '</td></tr>';
    });
    html += '</tbody></table>';
    html += listBlock('该标的数据缺口', c.gaps);
    html += '</details>';
  });
  html += listBlock('本轮数据缺口', gaps);
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('screener-result', html);
}

function renderTrading(data) {
  var items = data.items || [];
  var html = '<div class="card"><h2>' + esc(data.capability) + ' · 规则检查结果</h2>';
  if (items.length) {
    html += '<table><thead><tr><th>检查项</th><th>结果</th><th>级别</th><th>说明</th></tr></thead><tbody>';
    items.forEach(function (item) {
      var tagClass = item.level === 'block' ? 'error' : (item.level === 'warn' ? 'warn' : '');
      html += '<tr><td>' + esc(item.label) + '</td><td>' + esc(item.value) + '</td>' +
        '<td><span class="tag ' + tagClass + '">' + esc(item.level) + '</span></td>' +
        '<td>' + esc(item.detail || '') + '</td></tr>';
    });
    html += '</tbody></table>';
  } else {
    html += '<div class="notice">没有规则输出，请查看数据缺口。</div>';
  }
  html += listBlock('数据缺口', data.gaps);
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('trading-result', html);
}

function renderMonitorRules(data) {
  var rows = (data.defaults || []).map(function (item) {
    return '<tr><td>' + esc(item.name) + '</td><td>' + esc(item.threshold || '调用方设定') + '</td>' +
      '<td>' + esc(item.level) + '</td><td>' + esc(item.note || '') + '</td></tr>';
  }).join('');
  setHTML('monitor-rule-list', '<table><thead><tr><th>规则</th><th>默认阈值</th><th>级别</th><th>说明</th></tr></thead><tbody>' +
    rows + '</tbody></table><p class="hint">支持类型：' + esc((data.kinds || []).join(' / ')) + '</p>' +
    '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p>');
}

function renderScan(data) {
  var html = '<div class="card"><h2>扫描结果</h2><p class="hint">' + esc(data.scanned_at) +
    ' · 检查 ' + data.rules_checked + ' 条规则</p>';
  var ds = data.data_sources || {};
  if (ds.quote || ds.kline) {
    html += '<p class="hint">数据源：行情 ' + esc((ds.quote || {}).name || '—') +
      '（' + esc((ds.quote || {}).quality || '—') + '） · 日 K ' +
      esc((ds.kline || {}).name || '—') + '（' + esc((ds.kline || {}).quality || '—') + '）</p>';
  }
  var alerts = data.alerts || [];
  if (alerts.length) {
    html += '<table><thead><tr><th>级别</th><th>标的</th><th>规则</th><th>触发内容</th><th>来源 / 时点</th></tr></thead><tbody>';
    alerts.forEach(function (item) {
      html += '<tr><td><span class="tag ' + (item.level === 'event' ? 'warn' : '') + '">' + esc(item.level) + '</span></td>' +
        '<td>' + esc(item.symbol) + '</td><td>' + esc(item.kind) + '</td><td>' + esc(item.message) + '</td>' +
        '<td>' + esc(item.source) + '<br><span class="hint">' + esc(item.as_of || '') + ' · ' + esc(item.quality) + '</span></td></tr>';
    });
    html += '</tbody></table>';
  } else {
    html += '<div class="notice">本轮没有告警。</div>';
  }
  html += listBlock('数据缺口', data.gaps);
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('monitor-scan-result', html);
}

function renderAlerts(data) {
  var items = data.items || [];
  var html = '<table><thead><tr><th>时间</th><th>级别</th><th>标的</th><th>规则</th><th>触发内容</th><th>来源等级</th></tr></thead><tbody>';
  if (!items.length) html += '<tr><td colspan="6">暂无告警</td></tr>';
  items.forEach(function (item) {
    html += '<tr><td>' + esc(item.triggered_at) + '</td><td>' + esc(item.level) + '</td>' +
      '<td>' + esc(item.symbol) + '</td><td>' + esc(item.kind) + '</td><td>' + esc(item.message) + '</td>' +
      '<td>' + esc(item.quality || '—') + '</td></tr>';
  });
  html += '</tbody></table><p class="disclaimer-text">' + esc(data.disclaimer) + '</p>';
  setHTML('monitor-alerts', html);
}

function renderBrokerConfig(data) {
  var cfg = data.config || {};
  var summary = Object.keys(cfg).length
    ? esc(JSON.stringify(cfg))
    : '未注入账户风控参数；缺失项会在预演中写入数据缺口，不会用占位值代替。';
  var provider = data.price_provider || {};
  setHTML('broker-config-info', '<div class="notice">默认模式：' + (data.dry_run ? '预演（dry_run）' : '提交') +
    ' · 网页端纸面提交：' + (data.allow_paper_submit ? '已开启' : '未开启') +
    ' · 真实行情价：' + (data.use_live_price ? '默认启用' : '按需勾选') +
    ' · 已登记计划：' + esc((data.plans || []).join('、') || '无') + '</div>' +
    '<p class="hint">行情源：' + esc(provider.name || '—') + ' · ' + esc(provider.source || '—') +
    ' · 等级 ' + esc(provider.quality || '—') + '</p>' +
    '<p class="hint">风控配置（由启动方注入）：' + summary + '</p>' +
    '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p>');
}

function renderBrokerOrder(data) {
  var decision = data.decision || {};
  var result = data.result || null;
  var html = '<div class="card"><h2>风控' + (result ? '与提交' : '预演') + '结果</h2>';
  html += '<p><span class="tag ' + (decision.approved ? 'ok' : 'error') + '">' +
    (decision.approved ? '通过' : '拒绝') + '</span> · ' +
    esc(decision.order ? decision.order.symbol + ' ' + decision.order.side + ' ' + decision.order.quantity : '') + '</p>';
  var live = data.live_price || (decision.computed || {}).live_price;
  if (live) {
    html += '<div class="notice">真实行情价：<strong>' + esc(live.price) + '</strong> CNY · ' +
      esc(live.provider) + ' · ' + esc(live.symbol) + '</div>' +
      '<p class="hint">' + esc(live.statement) + '</p>' +
      '<p class="hint">来源：' + esc(live.source) + ' · 时点 ' + esc(live.as_of || '—') +
      ' · 等级 ' + esc(live.quality) + '</p>';
  }
  var checks = decision.checks || [];
  if (checks.length) {
    html += '<table><thead><tr><th>检查项</th><th>结果</th><th>值</th><th>说明</th></tr></thead><tbody>';
    checks.forEach(function (item) {
      html += '<tr><td>' + esc(item.label) + '</td><td><span class="tag ' + (item.passed ? 'ok' : 'error') + '">' +
        (item.passed ? '通过' : '拒绝') + '</span></td><td>' + esc(item.value) + '</td><td>' + esc(item.detail || '') + '</td></tr>';
    });
    html += '</tbody></table>';
  }
  html += listBlock('拒绝原因', decision.blocks, 'error');
  html += listBlock('数据缺口', decision.gaps);
  if (result) {
    html += '<p class="hint">提交状态：<strong>' + esc(result.status) + '</strong> · ' + esc(result.message) +
      ' · ' + esc(result.submitted_at) + '</p>';
  }
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('broker-order-result', html);
}

function renderAudit(data) {
  var items = data.items || [];
  var html = '<table><thead><tr><th>事件</th><th>批准</th><th>标的 / 方向</th><th>结果</th><th>拒绝原因</th></tr></thead><tbody>';
  if (!items.length) html += '<tr><td colspan="5">暂无审计记录</td></tr>';
  items.forEach(function (item) {
    var order = item.order || {};
    html += '<tr><td>' + esc(item.event) + '</td><td>' + esc(item.approved) + '</td>' +
      '<td>' + esc(order.symbol || '') + ' ' + esc(order.side || '') + '</td>' +
      '<td>' + esc((item.result || {}).status || '—') + '</td>' +
      '<td>' + esc((item.blocks || []).join('；')) + '</td></tr>';
  });
  html += '</tbody></table><p class="disclaimer-text">' + esc(data.disclaimer) + '</p>';
  setHTML('broker-audit', html);
}

function renderQuote(data) {
  if (!data.quote) {
    setHTML('quote-result', '<div class="error">未取得行情：' +
      esc((data.gaps || []).join('；') || '数据源无返回，不展示缓存价或占位价') + '</div>');
    return;
  }
  var quote = data.quote;
  var change = quote.change_percent;
  var rising = change != null && change > 0;
  var falling = change != null && change < 0;
  var cls = rising ? 'up' : (falling ? 'down' : '');
  var badge = change == null ? '' :
    '<span class="quote-change ' + (rising ? 'q-up' : (falling ? 'q-down' : 'q-flat')) + '">' +
    (change > 0 ? '+' : '') + fmt(change * 100) + '%</span>';
  setHTML('quote-result',
    '<div class="quote-panel">' +
      '<div class="quote-top"><div><div class="quote-label">最新价 · CNY</div>' +
      '<div class="price-big ' + cls + '">¥ ' + fmt(quote.price) + '</div></div>' + badge + '</div>' +
      '<div class="quote-meta"><span class="tag">' + esc(quote.quality || 'secondary') + '</span>' +
      '<span class="tag warn">需核实原文</span><span class="hint">' + esc(quote.source) + '</span></div>' +
      '<p class="hint">' + esc(quote.citation || '') + '</p>' +
      '<p class="hint">时点 ' + esc(quote.as_of || '—') + ' · 抓取 ' + esc(quote.observed_at || '—') + '</p>' +
      '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p>' +
    '</div>');
}

function renderPortfolios(items) {
  var select = $('holding-portfolio');
  select.innerHTML = items.length
    ? items.map(function (item) {
        return '<option value="' + esc(item.id) + '">' + esc(item.name) + '（' + esc(item.id) + '）</option>';
      }).join('')
    : '<option value="">请先创建组合</option>';
  var html = '<table><thead><tr><th>组合</th><th>现金</th><th>持仓数</th><th>操作</th></tr></thead><tbody>';
  if (!items.length) {
    html += '<tr><td colspan="4">暂无组合</td></tr>';
  }
  items.forEach(function (item) {
    html += '<tr><td>' + esc(item.name) + '<br><span class="hint">' + esc(item.id) + '</span></td>' +
      '<td>¥ ' + fmt(item.cash) + '</td><td>' + (item.holdings || []).length + '</td>' +
      '<td><button data-val="' + esc(item.id) + '">估值</button> ' +
      '<button class="danger" data-del="' + esc(item.id) + '">删除</button></td></tr>';
  });
  html += '</tbody></table>';
  setHTML('portfolio-list', html);

  Array.prototype.forEach.call(document.querySelectorAll('[data-val]'), function (btn) {
    btn.addEventListener('click', function () { loadValuation(btn.getAttribute('data-val')); });
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-del]'), function (btn) {
    btn.addEventListener('click', async function () {
      try {
        await api('/api/portfolios/' + encodeURIComponent(btn.getAttribute('data-del')), { method: 'DELETE' });
        await loadPortfolios();
      } catch (err) { showError('holding-result', err); }
    });
  });
}

function renderValuation(data) {
  var rows = data.holdings || [];
  var html = '<div class="card"><h2>组合估值：' + esc(data.name) + '</h2>';
  html += '<div class="grid cards">' +
    '<div class="metric-card"><div class="metric-label">总资产</div><div class="metric-value">¥ ' + fmt(data.total_asset) + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">持仓市值</div><div class="metric-value">¥ ' + fmt(data.market_value) + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">浮动盈亏</div><div class="metric-value ' +
      (data.unrealized_pnl > 0 ? 'up' : (data.unrealized_pnl < 0 ? 'down' : '')) + '">¥ ' + fmt(data.unrealized_pnl) + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">现金</div><div class="metric-value">¥ ' + fmt(data.cash) + '</div></div></div>';
  html += '<table><thead><tr><th>代码</th><th>数量</th><th>成本</th><th>最新价</th><th>市值</th><th>盈亏</th><th>来源 / 时点</th></tr></thead><tbody>';
  rows.forEach(function (row) {
    html += '<tr><td>' + esc(row.ticker) + '</td><td>' + fmt(row.quantity, 4) + '</td><td>' + fmt(row.cost) + '</td>' +
      '<td>' + (row.price == null ? '—' : fmt(row.price)) + '</td><td>' + (row.market_value == null ? '—' : fmt(row.market_value)) + '</td>' +
      '<td class="' + (row.pnl > 0 ? 'up' : (row.pnl < 0 ? 'down' : '')) + '">' + (row.pnl == null ? '—' : fmt(row.pnl)) + '</td>' +
      '<td>' + esc(row.source || '数据缺口') + '<br><span class="hint">' + esc(row.as_of || '') + '</span></td></tr>';
  });
  html += '</tbody></table>';
  html += listBlock('数据缺口', data.gaps);
  html += '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>';
  setHTML('valuation-result', html);
}

function renderHealth(data) {
  var items = data.items || [];
  var html = '<table><thead><tr><th>名称</th><th>类型</th><th>状态</th><th>调用 / 失败</th><th>最近耗时</th><th>最近检查</th><th>说明</th></tr></thead><tbody>';
  items.forEach(function (item) {
    var tagClass = item.status === 'ok' ? 'ok' : (item.status === 'error' ? 'error' : '');
    html += '<tr><td>' + esc(item.name) + '</td><td>' + esc(item.kind) + '</td>' +
      '<td><span class="tag ' + tagClass + '">' + esc(item.status) + '</span></td>' +
      '<td>' + item.calls + ' / ' + item.failures + '</td><td>' +
      (item.latency_ms == null ? '—' : fmt(item.latency_ms, 1) + ' ms') + '</td>' +
      '<td>' + esc(item.last_checked || '未调用') + '</td><td>' + esc(item.detail || '—') + '</td></tr>';
  });
  html += '</tbody></table>';
  setHTML('health-table', html);
}

function renderFeedback(items) {
  var html = '<table><thead><tr><th>ID</th><th>类型</th><th>状态</th><th>内容</th><th>提交者</th><th>操作</th></tr></thead><tbody>';
  if (!items.length) html += '<tr><td colspan="6">暂无反馈</td></tr>';
  items.forEach(function (item) {
    html += '<tr><td>' + esc(item.id) + '</td><td>' + esc(item.kind) + '</td><td>' + esc(item.status) + '</td>' +
      '<td>' + esc(item.content) + '<br><span class="hint">' + esc(item.target || '') + '</span></td>' +
      '<td>' + esc(item.reporter) + '</td><td><select data-status="' + esc(item.id) + '">' +
      ['open', 'triaged', 'accepted', 'rejected', 'fixed'].map(function (status) {
        return '<option value="' + status + '"' + (status === item.status ? ' selected' : '') + '>' + status + '</option>';
      }).join('') + '</select> <button data-issue="' + esc(item.id) + '">issue 正文</button></td></tr>';
  });
  html += '</tbody></table>';
  setHTML('feedback-list', html);

  Array.prototype.forEach.call(document.querySelectorAll('[data-status]'), function (select) {
    select.addEventListener('change', async function () {
      try {
        await api('/api/feedback/' + encodeURIComponent(select.getAttribute('data-status')) + '/status', {
          method: 'POST', body: JSON.stringify({ status: select.value })
        });
      } catch (err) { showError('feedback-list', err); }
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-issue]'), function (btn) {
    btn.addEventListener('click', async function () {
      try {
        var data = await api('/api/feedback/' + encodeURIComponent(btn.getAttribute('data-issue')) + '/issue-body');
        setHTML('issue-body-result', '<div class="card"><h2>GitHub issue 正文</h2><pre class="body">' +
          esc(data.body) + '</pre></div>');
      } catch (err) { showError('issue-body-result', err); }
    });
  });
}

function renderDbStatus(data) {
  if (!data.enabled) {
    setHTML('db-status', '<div class="notice">本地数据库未启用。' + esc(data.hint || '') + '</div>');
    return;
  }
  var stats = data.tables || {};
  var labels = data.table_labels || {};
  var integrity = data.integrity || {};
  var integrityLabel = integrity.ok === true ? 'ok' : (integrity.ok === false ? '异常' : '未检查');
  var integrityClass = integrity.ok === true ? 'up' : (integrity.ok === false ? 'down' : '');
  var integrityDetail = integrity.checked_at
    ? '最近检查 ' + esc(integrity.checked_at)
    : '点击「完整性检查」全库扫描';
  var html = '<div class="grid cards">' +
    '<div class="metric-card"><div class="metric-label">数据库文件</div>' +
    '<div class="metric-value db-path">' + esc(data.path) + '</div>' +
    '<div class="metric-detail">' + fmt((data.size_bytes || 0) / 1024, 1) + ' KB · SQLite ' + esc(data.sqlite_version) + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">结构版本</div><div class="metric-value">' + esc(data.db_schema_version) +
    '</div><div class="metric-detail">' + esc(data.table_count) + ' 张表 · ' + esc(data.view_count) + ' 个视图</div></div>' +
    '<div class="metric-card"><div class="metric-label">总行数</div><div class="metric-value">' + esc(data.total_rows) +
    '</div><div class="metric-detail">本机已产生的数据</div></div>' +
    '<div class="metric-card"><div class="metric-label">完整性</div><div class="metric-value ' +
    integrityClass + '">' + integrityLabel + '</div><div class="metric-detail">' + integrityDetail +
    '</div></div></div>';
  html += '<table><thead><tr><th>表</th><th>用途</th><th>行数</th></tr></thead><tbody>';
  Object.keys(stats).forEach(function (name) {
    html += '<tr><td>' + esc(name) + '</td><td>' + esc(labels[name] || '—') + '</td><td>' + esc(stats[name]) + '</td></tr>';
  });
  html += '</tbody></table><p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p>';
  setHTML('db-status', html);
}

function renderDbTables(data) {
  if (!data.enabled) { setHTML('db-tables', '<div class="notice">数据库未启用。</div>'); return; }
  var html = '<table><thead><tr><th>名称</th><th>类型</th><th>用途</th><th>列</th></tr></thead><tbody>';
  (data.items || []).forEach(function (item) {
    var cols = (item.columns || []).map(function (col) { return col.name; }).join(', ');
    html += '<tr><td>' + esc(item.name) + '</td><td><span class="tag ' + (item.kind === 'view' ? 'warn' : '') + '">' +
      esc(item.kind) + '</span></td><td>' + esc(item.label) + '</td><td>' + esc(cols || '见视图定义') + '</td></tr>';
  });
  html += '</tbody></table>';
  setHTML('db-tables', html);
}

function renderDbEvents(data) {
  var items = data.items || [];
  var html = '<table><thead><tr><th>时间</th><th>事件</th><th>来源</th></tr></thead><tbody>';
  if (!items.length) html += '<tr><td colspan="3">暂无事件</td></tr>';
  items.forEach(function (item) {
    html += '<tr><td>' + esc(item.created_at) + '</td><td>' + esc(item.event_type) + '</td><td>' + esc(item.source) + '</td></tr>';
  });
  html += '</tbody></table><p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p>';
  setHTML('db-events', html);
}

function renderDbQuery(data) {
  var cols = data.columns || [];
  var html = '<div class="notice">返回 ' + esc(data.row_count) + ' 行' +
    (data.truncated ? '（已截断，上限 ' + esc(data.max_rows) + ' 行）' : '') + ' · 只读查询</div>';
  html += '<table><thead><tr>' + cols.map(function (col) { return '<th>' + esc(col) + '</th>'; }).join('') + '</tr></thead><tbody>';
  if (!cols.length) html += '<tr><td>无结果列</td></tr>';
  (data.rows || []).forEach(function (row) {
    html += '<tr>' + cols.map(function (col) {
      var value = row[col];
      return '<td>' + esc(value == null ? '—' : (typeof value === 'object' ? JSON.stringify(value) : value)) + '</td>';
    }).join('') + '</tr>';
  });
  html += '</tbody></table><p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p>';
  setHTML('db-query-result', html);
}

async function loadDbStatus() {
  try { renderDbStatus(await api('/api/db/status')); }
  catch (err) { showError('db-status', err); }
}

async function loadDbTables() {
  try { renderDbTables(await api('/api/db/tables')); }
  catch (err) { showError('db-tables', err); }
}

async function loadDbEvents() {
  try { renderDbEvents(await api('/api/db/events?limit=30')); }
  catch (err) { showError('db-events', err); }
}

async function runDbQuery() {
  try {
    var raw = $('db-query-params').value.trim();
    var payload = { sql: $('db-sql').value, limit: Number($('db-query-limit').value || 50) };
    if (raw) payload.params = JSON.parse(raw);
    setHTML('db-query-result', loadingHTML('正在执行只读查询…'));
    renderDbQuery(await api('/api/db/query', { method: 'POST', body: JSON.stringify(payload) }));
  } catch (err) { showError('db-query-result', err); }
}

async function dbAction(path, label) {
  try {
    setHTML('db-action-result', loadingHTML(label + '…'));
    var data = await api(path, { method: 'POST', body: JSON.stringify({}) });
    var html = '<div class="card"><h2>' + esc(label) + '结果</h2>';
    if (data.imported) {
      html += '<table><thead><tr><th>数据源</th><th>读取</th><th>新增</th></tr></thead><tbody>';
      Object.keys(data.imported).forEach(function (key) {
        html += '<tr><td>' + esc(key) + '</td><td>' + esc(data.imported[key].rows) +
          '</td><td>' + esc(data.imported[key].inserted) + '</td></tr>';
      });
      html += '</tbody></table>' + listBlock('数据缺口', data.gaps) +
        '<p class="hint">源台账未被修改；内容哈希主键保证重复导入幂等。</p>';
    } else if (data.path) {
      html += '<div class="notice">已导出 ' + esc(data.path) + '（' + esc(data.bytes) + ' 字节）</div>';
    } else if (data.ok !== undefined) {
      html += '<div class="notice">完整性：' + esc(data.detail) + '</div>';
    } else if (data.vacuumed !== undefined) {
      html += '<div class="notice">' + (data.vacuumed ? 'VACUUM 完成' : esc(data.detail)) +
        ' · ' + esc(data.size_bytes) + ' 字节</div>';
    } else if (data.recorded !== undefined) {
      html += '<div class="notice">已归档 ' + esc(data.recorded) + ' 条健康快照</div>';
    } else {
      html += '<pre class="body">' + esc(JSON.stringify(data, null, 2)) + '</pre>';
    }
    html += '<p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p></div>';
    setHTML('db-action-result', html);
    toast(label + '完成');
    await loadDbStatus();
    await loadDbEvents();
  } catch (err) { showError('db-action-result', err); }
}

function renderUpdateReport(report) {
  if (!report) { setHTML('db-update-result', '<div class="notice">任务已结束但没有返回报告</div>'); return; }
  var db = report.database || {};
  var imp = report.import || {};
  var html = '<div class="card"><h2>行情更新结果</h2>';
  html += '<div class="grid cards">' +
    '<div class="metric-card"><div class="metric-label">抓取标的</div><div class="metric-value">' +
    fmt(report.symbols_ok, 0) + '</div><div class="metric-detail">请求 ' + fmt(report.symbols_requested, 0) +
    ' · 失败/空 ' + fmt(report.symbols_failed, 0) + '</div></div>' +
    '<div class="metric-card"><div class="metric-label">文件最新交易日</div><div class="metric-value">' +
    esc(report.last_date || '—') + '</div><div class="metric-detail">' + fmt(report.rows_written, 0) + ' 行 · 用时 ' +
    fmt(report.elapsed_seconds, 1) + 's</div></div>' +
    '<div class="metric-card"><div class="metric-label">入库新增</div><div class="metric-value ' +
    ((db.new_rows || 0) > 0 ? 'up' : '') + '">' + fmt(db.new_rows, 0) +
    '</div><div class="metric-detail">写入/覆盖 ' + fmt(imp.rows_written, 0) + ' 行</div></div>' +
    '<div class="metric-card"><div class="metric-label">库内最新交易日</div><div class="metric-value">' +
    esc(db.latest_after || '—') + '</div><div class="metric-detail">更新前 ' + esc(db.latest_before || '缺失') +
    '</div></div></div>';
  html += '<table><thead><tr><th>环节</th><th>结果</th></tr></thead><tbody>' +
    '<tr><td>行情源</td><td>' + esc(report.source) + '（' + esc(report.quality) + '）</td></tr>' +
    '<tr><td>live 文件</td><td>' + esc(report.live_file) + ' · ' + fmt(report.symbols_in_file, 0) + ' 只 · ' +
    esc(report.first_date) + ' ~ ' + esc(report.last_date) + '</td></tr>' +
    (report.catalog ? '<tr><td>catalog</td><td>' + fmt(report.catalog.rows, 0) + ' 行 · ' +
      fmt(report.catalog.symbols, 0) + ' 只 · ' + esc(report.catalog.first_date) + ' ~ ' +
      esc(report.catalog.last_date) + '</td></tr>' : '') +
    '<tr><td>数据库日 K</td><td>' + fmt(db.kline_rows_before, 0) + ' → ' + fmt(db.kline_rows_after, 0) +
    ' 行（' + (db.full ? '全量' : '回退 ' + esc(db.window_days) + ' 天窗口') + '）</td></tr>' +
    '<tr><td>amount 口径</td><td>' + (report.amount === 'source' ? '源接口自带（未估算）' :
      (report.amount === 'estimated' ? '估算值（量 × 100 × 均价）' : '未写入（源接口不含成交额）')) + '</td></tr>' +
    '</tbody></table>';
  html += listBlock('取数失败（前 10 条）', (report.failed || []).slice(0, 10));
  html += listBlock('数据缺口', report.gaps);
  html += '<p class="disclaimer-text">' + esc(report.disclaimer || '') + '</p></div>';
  setHTML('db-update-result', html);
}

async function dbUpdateKline() {
  if (window.__updateBusy) { toast('行情更新正在进行'); return; }
  window.__updateBusy = true;
  setHTML('db-update-result', loadingHTML('正在更新行情：抓取日 K → 重建 catalog → 入库（可能需要几分钟）…'));
  var timer = null, polling = false;
  try {
    var start = await api('/api/db/update-kline', { method: 'POST', body: JSON.stringify({}) });
    if (!start.started) {
      window.__updateBusy = false;
      setHTML('db-update-result', '<div class="notice">' + esc(start.hint || '已有更新任务在运行') + '</div>');
      return;
    }
    timer = setInterval(async function () {
      if (polling) return;
      polling = true;
      try {
        var job = await api('/api/db/update-kline');
        if (job.status === 'running') {
          var p = job.progress || {};
          setHTML('db-update-result', '<div class="notice">更新中：' + fmt(p.done, 0) + ' / ' + fmt(p.total, 0) +
            ' 只 · 成功 ' + fmt(p.ok, 0) + ' · 失败/空 ' + fmt(p.failed, 0) + '</div>');
          return;
        }
        clearInterval(timer);
        window.__updateBusy = false;
        if (job.status === 'failed') {
          setHTML('db-update-result', '<div class="notice down">更新失败：' + esc(job.error || '未知错误') + '</div>');
          toast('行情更新失败');
          return;
        }
        renderUpdateReport(job.report);
        toast('行情更新完成');
        await loadDbStatus();
        await loadDbEvents();
      } catch (err) {
        clearInterval(timer);
        window.__updateBusy = false;
        showError('db-update-result', err);
      } finally { polling = false; }
    }, 1500);
  } catch (err) {
    window.__updateBusy = false;
    if (timer) clearInterval(timer);
    showError('db-update-result', err);
  }
}

function renderBacktest(data) {
  var html = '<div class="card"><h2>回测结果</h2>';
  if (data.pool) {
    html += '<div class="notice">默认股票池：' + esc(data.pool.path) + '（' + esc(data.pool.horizon) +
      ' · ' + fmt(data.pool.count, 0) + ' 只 · 数据时点 ' + esc(data.pool.as_of || '缺失') + '）</div>';
  }
  var m = data.metrics || null;
  if (data.in_sample && data.out_of_sample) {
    html += '<div class="grid two">';
    [['样本内', data.in_sample], ['样本外', data.out_of_sample]].forEach(function (pair) {
      var s = pair[1] || {};
      html += '<div class="metric-card"><div class="metric-label">' + esc(pair[0]) +
        '</div><div class="metric-value">' + fmt(s.total_return_pct, 2) + '%</div>' +
        '<div class="metric-detail">夏普 ' + fmt(s.sharpe, 2) + ' · 回撤 ' + fmt(s.max_drawdown_pct, 2) +
        '% · 平仓 ' + fmt(s.trade_count, 0) + ' 次</div></div>';
    });
    html += '</div><p class="hint">样本外区间未参与参数选择；测试次数 ' +
      fmt(data.trials, 0) + ' 由调用方声明，未做参数寻优。</p>';
  } else if (m) {
    html += '<div class="grid cards">' +
      '<div class="metric-card"><div class="metric-label">总收益</div><div class="metric-value">' +
      fmt(m.total_return_pct, 2) + '%</div><div class="metric-detail">年化 ' + fmt(m.annual_return_pct, 2) + '%</div></div>' +
      '<div class="metric-card"><div class="metric-label">夏普 / 回撤</div><div class="metric-value">' +
      fmt(m.sharpe, 2) + '</div><div class="metric-detail">最大回撤 ' + fmt(m.max_drawdown_pct, 2) + '%</div></div>' +
      '<div class="metric-card"><div class="metric-label">成交 / 平仓</div><div class="metric-value">' +
      fmt((data.trades || []).length, 0) + '</div><div class="metric-detail">平仓 ' + fmt(m.trade_count, 0) +
      ' 次 · 胜率 ' + (m.win_rate_pct == null ? '—' : fmt(m.win_rate_pct, 1) + '%') + '</div></div>' +
      '<div class="metric-card"><div class="metric-label">交易成本</div><div class="metric-value">' +
      fmt(m.cost_total, 2) + '</div><div class="metric-detail">含佣金 / 印花税 / 滑点</div></div></div>';
  }
  html += listBlock('数据缺口', data.gaps) +
    '<p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p></div>';
  setHTML('bt-result', html);
}

function journalCard(label, value, detail) {
  return '<div class="metric-card"><div class="metric-label">' + esc(label) +
    '</div><div class="metric-value">' + value + '</div><div class="metric-detail">' + esc(detail) + '</div></div>';
}

function renderJournal(data) {
  var s = data.stats || {};
  var positions = data.positions || [];
  var closed = data.closed || [];
  var html = '<h2>账本概览</h2>';
  html += '<p class="hint">成交 ' + fmt(data.fills_count, 0) + ' 笔 · 持仓 ' + positions.length +
    ' 只 · 已平仓 ' + fmt(s.count, 0) + ' 笔</p>';
  html += '<div class="grid cards">' +
    journalCard('胜率', s.win_rate_pct == null ? '—' : fmt(s.win_rate_pct, 1) + '%', '已平仓 ' + fmt(s.count, 0) + ' 笔') +
    journalCard('盈亏比', s.payoff == null ? '—' : fmt(s.payoff, 2), '平均盈利 / 平均亏损') +
    journalCard('单笔期望', s.expectation == null ? '—' : fmt(s.expectation, 2), '为负说明系统不可持续') +
    journalCard('已实现盈亏', s.total_pnl == null ? '—' : fmt(s.total_pnl, 2), '已实现回撤 ' + fmt(s.max_drawdown, 2)) +
    '</div>';

  if (s.worst_streak != null) {
    html += '<p class="hint">最大连续亏损 ' + fmt(s.worst_streak, 0) + ' 笔 · 平均持有 ' +
      (s.avg_holding_days == null ? '—' : fmt(s.avg_holding_days, 1) + ' 天') + ' · 计划覆盖率 ' +
      (s.plan_coverage_pct == null ? '—' : fmt(s.plan_coverage_pct, 1) + '%') + '</p>';
  }
  if (s.disposal_effect) {
    html += '<div class="notice">处置效应：' + esc(s.disposal_effect.detail) + '</div>';
  }

  if (positions.length) {
    html += '<h3>当前持仓</h3><table><thead><tr><th>代码</th><th>数量</th><th>成本</th><th>成本额</th><th>批次</th>';
    if (data.marks) html += '<th>最新价</th><th>浮动盈亏</th>';
    html += '</tr></thead><tbody>';
    positions.forEach(function (p) {
      html += '<tr><td>' + esc(p.symbol) + '</td><td>' + fmt(p.quantity, 0) + '</td><td>' + fmt(p.avg_cost, 3) +
        '</td><td>' + fmt(p.cost_value, 2) + '</td><td>' + fmt(p.lots, 0) + '</td>';
      if (data.marks) {
        var mark = (data.marks.positions || []).filter(function (m) { return m.symbol === p.symbol; })[0] || {};
        var cls = (mark.unrealized_pnl || 0) >= 0 ? 'up' : 'down';
        html += '<td>' + (mark.price == null ? '—' : fmt(mark.price, 2)) + '</td><td class="' + cls + '">' +
          (mark.unrealized_pnl == null ? '—' : fmt(mark.unrealized_pnl, 2)) + '</td>';
      }
      html += '</tr>';
    });
    html += '</tbody></table>';
  }

  if (closed.length) {
    html += '<h3>已平仓交易</h3><table><thead><tr><th>代码</th><th>数量</th><th>买入</th><th>卖出</th><th>盈亏</th>' +
      '<th>收益率</th><th>持有天数</th><th>按计划</th></tr></thead><tbody>';
    closed.slice(-20).reverse().forEach(function (t) {
      var cls = t.pnl >= 0 ? 'up' : 'down';
      html += '<tr><td>' + esc(t.symbol) + '</td><td>' + fmt(t.quantity, 0) + '</td><td>' + fmt(t.entry_price, 3) +
        '</td><td>' + fmt(t.exit_price, 3) + '</td><td class="' + cls + '">' + fmt(t.pnl, 2) + '</td><td class="' +
        cls + '">' + (t.pnl_pct == null ? '—' : fmt(t.pnl_pct, 2) + '%') + '</td><td>' +
        (t.holding_days == null ? '—' : fmt(t.holding_days, 1)) + '</td><td>' + (t.followed_plan ? '是' : '—') +
        '</td></tr>';
    });
    html += '</tbody></table>';
  }

  if ((s.by_symbol || []).length) {
    html += '<h3>按标的</h3><table><thead><tr><th>代码</th><th>笔数</th><th>盈亏</th><th>胜率</th></tr></thead><tbody>';
    s.by_symbol.forEach(function (item) {
      var cls = item.pnl >= 0 ? 'up' : 'down';
      html += '<tr><td>' + esc(item.symbol) + '</td><td>' + fmt(item.trades, 0) + '</td><td class="' + cls + '">' +
        fmt(item.pnl, 2) + '</td><td>' + fmt(item.win_rate_pct, 1) + '%</td></tr>';
    });
    html += '</tbody></table>';
  }

  html += listBlock('数据缺口', data.gaps) +
    '<p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p>';
  setHTML('jn-result', html);
}

function renderJournalRules(data) {
  var rules = data.rules || [];
  if (!rules.length) {
    setHTML('jn-rules-result', '<p class="hint">当前没有持仓，未生成规则。</p>' + listBlock('数据缺口', data.gaps));
    return;
  }
  var html = '<p class="hint">共 ' + rules.length + ' 条规则，成本价取自账本平均成本。</p>';
  html += '<table><thead><tr><th>规则</th><th>标的</th><th>类型</th><th>阈值</th><th>成本</th></tr></thead><tbody>';
  rules.forEach(function (r) {
    html += '<tr><td>' + esc(r.id) + '</td><td>' + esc(r.symbol) + '</td><td>' + esc(r.kind) + '</td><td>' +
      fmt(r.threshold, 1) + '</td><td>' + fmt((r.params || {}).cost, 3) + '</td></tr>';
  });
  html += '</tbody></table>';
  html += listBlock('数据缺口', data.gaps);
  html += '<div class="actions"><button type="button" id="jn-copy">复制规则 JSON</button></div>';
  setHTML('jn-rules-result', html);
  var copy = $('jn-copy');
  if (copy) copy.addEventListener('click', function () {
    var text = JSON.stringify({ rules: rules, scan_interval_seconds: 300 }, null, 2);
    if (navigator.clipboard) {
      navigator.clipboard.writeText(text).then(function () { toast('已复制规则 JSON'); });
    } else {
      toast('当前环境不支持剪贴板，可改用 watch --out 写文件');
    }
  });
}

async function loadJournal() {
  try {
    renderJournal(await api('/api/journal'));
  } catch (err) {
    setHTML('jn-result', '<p class="hint">账本暂不可读：' + esc(err.message) + '</p>');
  }
}

function renderJournalTrade(data, prefix) {
  var record = data.recorded || data.removed || {};
  var action = data.removed ? '已撤销' : '已记录';
  var html = '<div class="notice">' + prefix + ' · ' + action + ' ' + esc(record.symbol || '') + ' ' +
    esc(record.side === 'sell' ? '卖出' : '买入') + ' ' + fmt(record.quantity, 0) + ' 股 @ ' +
    fmt(record.price, 3) + (record.fee ? ' · 费用 ' + fmt(record.fee, 2) : '') + '</div>';
  var focus = record.symbol;
  var position = (data.positions || []).filter(function (p) { return p.symbol === focus; })[0];
  if (position) {
    html += '<p class="hint">当前持仓 ' + esc(position.symbol) + ' ' + fmt(position.quantity, 0) +
      ' 股 · 成本 ' + fmt(position.avg_cost, 4) + ' · 成本额 ' + fmt(position.cost_value, 2) + '</p>';
  } else {
    html += '<p class="hint">该标的已无持仓（已全部平仓或撤销后归零）。</p>';
  }
  html += '<p class="hint">补录台账：' + esc(data.ledger || '') + '</p>';
  setHTML('jn-trade-result', html);
}

function bindJournal() {
  var form = $('jn-form');
  if (form) form.addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('jn-result', loadingHTML('正在重建账本…'));
      var raw = ($('jn-ledger').value || '').split(',').map(function (item) { return item.trim(); }).filter(Boolean);
      var payload = { mark: $('jn-mark').checked };
      if (raw.length) payload.ledgers = raw;
      renderJournal(await api('/api/journal', { method: 'POST', body: JSON.stringify(payload) }));
      toast('账本已刷新');
    } catch (err) { showError('jn-result', err); }
  });
  var tradeForm = $('jn-trade-form');
  if (tradeForm) tradeForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    var payload = {
      symbol: ($('jn-trade-symbol').value || '').trim(),
      side: $('jn-trade-side').value,
      quantity: $('jn-trade-qty').value,
      price: $('jn-trade-price').value,
      fee: $('jn-trade-fee').value || 0,
      note: ($('jn-trade-note').value || '').trim(),
      mark: $('jn-mark').checked
    };
    var time = ($('jn-trade-time').value || '').trim();
    if (time) payload.time = time;
    try {
      setHTML('jn-trade-result', loadingHTML('正在写入补录台账并重算持仓…'));
      var data = await api('/api/journal/trades', { method: 'POST', body: JSON.stringify(payload) });
      renderJournalTrade(data, '补录结果');
      renderJournal(data);
      tradeForm.reset();
      toast('持仓已更新');
    } catch (err) { showError('jn-trade-result', err); }
  });

  var undoBtn = $('jn-trade-undo');
  if (undoBtn) undoBtn.addEventListener('click', async function () {
    try {
      setHTML('jn-trade-result', loadingHTML('正在撤销最近一笔补录…'));
      var data = await api('/api/journal/trades', {
        method: 'POST', body: JSON.stringify({ undo: true, mark: $('jn-mark').checked })
      });
      renderJournalTrade(data, '撤销结果');
      renderJournal(data);
      toast('已撤销最近一笔补录');
    } catch (err) { showError('jn-trade-result', err); }
  });

  var markBtn = $('jn-trade-mark');
  if (markBtn) markBtn.addEventListener('click', async function () {
    try {
      setHTML('jn-result', loadingHTML('正在取最新价…'));
      var data = await api('/api/journal', { method: 'POST', body: JSON.stringify({ mark: true }) });
      renderJournal(data);
      var marks = data.marks || {};
      setHTML('jn-trade-result', '<div class="notice">已按最新价重估 ' + fmt((data.positions || []).length, 0) +
        ' 只持仓 · 市值 ' + fmt(marks.total_value, 2) + ' · 浮动盈亏 ' +
        fmt(marks.unrealized_pnl, 2) + '</div>' + listBlock('取价缺口', marks.gaps));
      toast('市值已刷新');
    } catch (err) { showError('jn-trade-result', err); }
  });

  var rulesBtn = $('jn-rules');
  if (rulesBtn) rulesBtn.addEventListener('click', async function () {
    try {
      setHTML('jn-rules-result', loadingHTML('正在生成规则…'));
      var payload = {
        take_profit_pct: $('jn-take-profit').value,
        stop_loss_pct: $('jn-stop-loss').value,
        trailing_pct: $('jn-trailing').value || null
      };
      renderJournalRules(await api('/api/journal/rules', { method: 'POST', body: JSON.stringify(payload) }));
      toast('规则已生成');
    } catch (err) { showError('jn-rules-result', err); }
  });
}

function renderRisk(data) {
  var html = '<div class="card"><h2>组合风险</h2>';
  html += '<div class="grid cards">' +
    '<div class="metric-card"><div class="metric-label">年化波动</div><div class="metric-value">' +
    fmt(data.annual_volatility_pct, 2) + '%</div><div class="metric-detail">' + fmt(data.observations, 0) + ' 个观测</div></div>' +
    '<div class="metric-card"><div class="metric-label">历史 VaR / CVaR</div><div class="metric-value">' +
    fmt(data.var_historical_pct, 2) + '%</div><div class="metric-detail">' + fmt(data.confidence * 100, 0) +
    '% 置信 · CVaR ' + fmt(data.cvar_historical_pct, 2) + '%</div></div>' +
    '<div class="metric-card"><div class="metric-label">参数法 VaR</div><div class="metric-value">' +
    fmt(data.var_parametric_pct, 2) + '%</div><div class="metric-detail">正态假设，仅作对照</div></div>' +
    '<div class="metric-card"><div class="metric-label">集中度 HHI</div><div class="metric-value">' +
    fmt(data.hhi_concentration, 0) + '</div><div class="metric-detail">分散化比率 ' +
    fmt(data.diversification_ratio, 2) + ' · Beta ' + (data.beta == null ? '—' : fmt(data.beta, 2)) + '</div></div></div>';
  var matrix = data.correlation_matrix || {};
  var codes = Object.keys(matrix);
  if (codes.length) {
    html += '<h3>相关系数矩阵</h3><table><thead><tr><th>代码</th>' +
      codes.map(function (c) { return '<th>' + esc(c) + '</th>'; }).join('') + '</tr></thead><tbody>';
    codes.forEach(function (left) {
      html += '<tr><td>' + esc(left) + '</td>' + codes.map(function (right) {
        var v = matrix[left][right];
        return '<td>' + (v == null ? '—' : fmt(v, 2)) + '</td>';
      }).join('') + '</tr>';
    });
    html += '</tbody></table>';
  }
  html += listBlock('数据缺口', data.gaps) +
    '<p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p></div>';
  setHTML('rk-result', html);
}

function renderAlertPlan(data) {
  var html = '<div class="card"><h2>编排结果</h2>';
  html += '<div class="notice">共 ' + fmt((data.drafts || []).length, 0) + ' 条草案 · ' +
    '风控预演 ' + fmt((data.previews || []).length, 0) + ' 次 · 提交 ' +
    fmt((data.submissions || []).length, 0) + ' 次（工作台强制纸面）</div>';
  html += '<table><thead><tr><th>告警</th><th>代码</th><th>意图</th><th>决策</th><th>缺字段</th></tr></thead><tbody>';
  (data.drafts || []).forEach(function (d) {
    html += '<tr><td>' + esc(d.alert_id || '—') + '</td><td>' + esc(d.symbol) +
      '</td><td>' + esc(d.intent_label) + '</td><td>' + esc(d.decision) +
      '</td><td>' + fmt((d.missing_fields || []).length, 0) + '</td></tr>';
  });
  html += '</tbody></table>';
  (data.previews || []).forEach(function (p) {
    html += '<div class="notice">' + esc(p.symbol) + ' 预演：' +
      (p.approved ? '通过' : '拒绝 · ' + esc((p.blocks || []).join('；'))) + '</div>';
  });
  html += listBlock('数据缺口', data.gaps) +
    '<p class="disclaimer-text">' + esc(data.disclaimer || '') + '</p></div>';
  setHTML('ap-result', html);
}

async function loadOverview() {
  try {
    var data = await api('/api/overview');
    $('version-badge').textContent = 'v' + data.version;
    $('global-disclaimer').textContent = data.disclaimer;
    var counts = data.counts || {};
    var hs = data.health_summary || {};
    var cards = [
      { label: '内置技能', value: counts.skills, icon: 'skills', detail: '默认不启用，按需开启', trend: (counts.skills || 0) + ' 项 / ' + (counts.horizons || 0) + ' 周期' },
      { label: '反馈条目', value: counts.feedback, icon: 'feedback', detail: '结构化台账 · 状态可流转', trend: 'JSONL' },
      { label: '本地组合', value: counts.portfolios, icon: 'portfolio', detail: '持仓与现金仅存本机', trend: '本地' },
      { label: '健康调用', value: (hs.ok || 0) + (hs.error || 0), icon: 'health',
        detail: '正常 ' + (hs.ok || 0) + ' · 异常 ' + (hs.error || 0), trend: '本次运行' }
    ];
    setHTML('overview-cards', cards.map(function (card) {
      return '<div class="metric-card"><div class="metric-label"><span class="kpi-ico">' +
        svgIcon(ICONS[card.icon]) + '</span>' + esc(card.label) + '</div>' +
        '<div class="metric-value">' + esc(card.value == null ? '—' : card.value) + '</div>' +
        '<div class="metric-detail">' + esc(card.detail) + '</div>' +
        '<span class="kpi-trend">' + esc(card.trend) + '</span></div>';
    }).join(''));
    var caps = data.capabilities || [];
    $('cap-count').textContent = caps.length + ' 项已就绪';
    setHTML('overview-capabilities', caps.length
      ? caps.map(function (cap) { return '<span class="cap-chip">' + esc(cap) + '</span>'; }).join('')
      : '<div class="empty-state">暂无能力数据</div>');
    setHTML('overview-quick', QUICK_LINKS.map(function (link) {
      return '<button type="button" class="quick-card" data-goto="' + esc(link.tab) + '">' +
        '<span class="qc-ico">' + svgIcon(ICONS[link.icon]) + '</span>' +
        '<b>' + esc(link.title) + '</b><span>' + esc(link.desc) + '</span><i>进入 →</i></button>';
    }).join(''));
  } catch (err) { showError('overview-cards', err); }
}

async function loadTradingCapabilities() {
  try {
    var data = await api('/api/trading/capabilities');
    var select = $('trading-capability');
    select.innerHTML = data.items.map(function (item) {
      return '<option value="' + esc(item.name) + '">' + esc(item.name) + ' · ' + esc(item.description) + '</option>';
    }).join('');
    var first = data.items[0] ? data.items[0].name : '';
    $('trading-config').value = JSON.stringify(TRADING_EXAMPLES[first] || {}, null, 2);
    $('trading-desc').textContent = data.items[0] ? data.items[0].description : '';
  } catch (err) { showError('trading-result', err); }
}

async function loadMonitorRules() {
  try { renderMonitorRules(await api('/api/monitor/rules')); }
  catch (err) { showError('monitor-rule-list', err); }
}

async function loadAlerts() {
  try { renderAlerts(await api('/api/monitor/alerts')); }
  catch (err) { showError('monitor-alerts', err); }
}

async function loadBrokerConfig() {
  try { renderBrokerConfig(await api('/api/broker/config')); }
  catch (err) { showError('broker-config-info', err); }
}

async function loadBrokerLivePrice() {
  var symbol = '';
  try { symbol = (JSON.parse($('broker-order').value) || {}).symbol || ''; }
  catch (e) { symbol = ''; }
  try {
    setHTML('broker-live-price', loadingHTML('正在从真实行情源取价…'));
    var data = await api('/api/broker/live-price?symbol=' + encodeURIComponent(symbol || '600519'));
    var live = data.live_price || {};
    setHTML('broker-live-price', '<div class="notice">最新价 <strong>' + esc(live.price) +
      '</strong> CNY · ' + esc(live.symbol) + ' · ' + esc(live.provider) + '</div>' +
      '<p class="hint">' + esc(live.statement) + '</p>' +
      '<p class="hint">来源：' + esc(live.source) + ' · 时点 ' + esc(live.as_of || '—') +
      ' · 等级 ' + esc(live.quality) + '</p>' +
      '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p>');
  } catch (err) { showError('broker-live-price', err); }
}

async function loadBrokerAudit() {
  try { renderAudit(await api('/api/broker/audit')); }
  catch (err) { showError('broker-audit', err); }
}

async function saveMonitorConfig(scanAfter) {
  try {
    var config = JSON.parse($('monitor-rules').value);
    var saved = await api('/api/monitor/config', {
      method: 'POST', body: JSON.stringify(config)
    });
    setHTML('monitor-config-result', '<div class="notice">已保存 ' + saved.count + ' 条规则，间隔 ' + saved.interval + ' 秒。</div>');
    toast('已保存 ' + saved.count + ' 条监控规则');
    if (scanAfter) {
      setHTML('monitor-scan-result', loadingHTML('正在扫描真实行情与规则…'));
      var result = await api('/api/monitor/scan', { method: 'POST', body: JSON.stringify({ config: config }) });
      renderScan(result);
      toast((result.alerts || []).length ? '扫描完成 · ' + result.alerts.length + ' 条告警' : '扫描完成 · 本轮无告警');
      await loadAlerts();
    }
  } catch (err) { showError('monitor-config-result', err); }
}

async function loadHealth() {
  try { renderHealth(await api('/api/health')); } catch (err) { showError('health-table', err); }
}

async function loadPortfolios() {
  try {
    var data = await api('/api/portfolios');
    renderPortfolios(data.items || []);
  } catch (err) { showError('portfolio-list', err); }
}

async function loadValuation(id) {
  try {
    setHTML('valuation-result', loadingHTML('正在取价估值…'));
    renderValuation(await api('/api/portfolios/' + encodeURIComponent(id) + '/valuation'));
    toast('组合估值完成');
    await loadHealth();
  } catch (err) { showError('valuation-result', err); }
}

async function loadFeedback() {
  try {
    var data = await api('/api/feedback');
    renderFeedback(data.items || []);
  } catch (err) { showError('feedback-list', err); }
}

function bindEvents() {
  Array.prototype.forEach.call(document.querySelectorAll('.tab'), function (btn) {
    btn.addEventListener('click', function () { activateTab(btn.getAttribute('data-tab')); });
  });

  // 快速入口 / Hero 按钮：事件委托，覆盖动态生成的内容
  document.addEventListener('click', function (event) {
    var el = event.target && event.target.closest ? event.target.closest('[data-goto]') : null;
    if (el) gotoTab(el.getAttribute('data-goto'));
  });

  setHTML('quant-indicators', METRICS.map(function (name) {
    return '<label><input type="checkbox" class="qmetric" value="' + name + '"> ' + esc(LABELS[name]) + '</label>';
  }).join(''));

  $('research-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('research-result', loadingHTML('正在收集证据并生成报告…'));
      var payload = {
        question: $('research-question').value,
        as_of: $('research-as-of').value || null,
        ticker: $('research-ticker').value || null,
        provider: $('research-provider').value,
        skills: $('research-skills').value,
        report_type: $('research-report-type').value || null,
        note_keywords: $('research-keywords').value,
        strict_as_of: $('research-strict').checked,
        numbers: $('research-numbers').value.trim() || null
      };
      renderReport(await api('/api/research', { method: 'POST', body: JSON.stringify(payload) }));
      toast('研究报告已生成 · 证据链已附');
      await loadHealth();
    } catch (err) { showError('research-result', err); }
  });

  $('quant-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var selected = Array.prototype.slice.call(document.querySelectorAll('.qmetric:checked'))
        .map(function (box) { return box.value; });
      var seriesKey = $('quant-input-type').value;
      var series = JSON.parse($(seriesKey === 'prices' ? 'quant-prices' : 'quant-prices').value);
      var payload = {
        source: $('quant-source').value,
        as_of: $('quant-as-of').value || null,
        indicators: selected.length ? selected : null,
        params: JSON.parse($('quant-params').value || '{}')
      };
      payload[seriesKey] = series;
      setHTML('quant-result', loadingHTML('正在计算指标…'));
      renderQuant(await api('/api/quant', { method: 'POST', body: JSON.stringify(payload) }));
      toast('量化指标计算完成');
    } catch (err) { showError('quant-result', err); }
  });

  $('screener-horizon').addEventListener('change', renderScreenerHorizonInfo);
  $('screener-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var payload = {
        symbols: $('screener-symbols').value,
        horizon: $('screener-horizon').value,
        limit: Number($('screener-limit').value || 5),
        kline_limit: Number($('screener-kline-limit').value || 250),
        use_quote: $('screener-use-quote').checked,
        source: $('screener-source') ? $('screener-source').value : 'eastmoney',
        as_of: $('screener-as-of') && $('screener-as-of').value.trim() ? $('screener-as-of').value.trim() : null,
        fundamentals: $('screener-fundamentals').value.trim() || null
      };
      setHTML('screener-result', loadingHTML(payload.source === 'local'
        ? '正在从本机 parquet 行情库取日 K 并按周期规则评分…'
        : '正在从真实行情源取日 K 并按周期规则评分…'));
      var data = await api('/api/screener/run', { method: 'POST', body: JSON.stringify(payload) });
      renderScreener(data);
      toast('选股完成 · ' + data.scored_count + ' 只有效评分');
      await loadHealth();
    } catch (err) { showError('screener-result', err); }
  });

  $('quote-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('quote-result', loadingHTML('正在查询行情…'));
      renderQuote(await api('/api/quote?ticker=' + encodeURIComponent($('quote-ticker').value)));
      await loadHealth();
    } catch (err) { showError('quote-result', err); }
  });

  $('portfolio-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var data = await api('/api/portfolios', {
        method: 'POST',
        body: JSON.stringify({ name: $('portfolio-name').value, cash: Number($('portfolio-cash').value || 0) })
      });
      setHTML('portfolio-create-result', '<div class="notice">已创建组合 ' + esc(data.item.id) + '</div>');
      toast('组合已创建');
      await loadPortfolios();
    } catch (err) { showError('portfolio-create-result', err); }
  });

  $('holding-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var id = $('holding-portfolio').value;
      if (!id) throw new Error('请先创建组合');
      await api('/api/portfolios/' + encodeURIComponent(id) + '/holdings', {
        method: 'POST',
        body: JSON.stringify({
          ticker: $('holding-ticker').value,
          quantity: Number($('holding-quantity').value),
          cost: Number($('holding-cost').value)
        })
      });
      setHTML('holding-result', '<div class="notice">持仓已保存；估值时才会请求行情。</div>');
      toast('持仓已保存到本地');
      await loadPortfolios();
    } catch (err) { showError('holding-result', err); }
  });

  $('trading-capability').addEventListener('change', function () {
    var name = $('trading-capability').value;
    $('trading-config').value = JSON.stringify(TRADING_EXAMPLES[name] || {}, null, 2);
    var options = $('trading-capability').options;
    for (var i = 0; i < options.length; i++) {
      if (options[i].value === name) $('trading-desc').textContent = options[i].text;
    }
  });

  $('trading-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var capability = $('trading-capability').value;
      var config = JSON.parse($('trading-config').value || '{}');
      setHTML('trading-result', loadingHTML('正在运行规则检查…'));
      var data = await api('/api/trading/run', {
        method: 'POST',
        body: JSON.stringify({ capability: capability, config: config })
      });
      renderTrading(data);
      toast('交易规则检查完成');
      await loadHealth();
    } catch (err) { showError('trading-result', err); }
  });

  $('monitor-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    await saveMonitorConfig(false);
  });
  $('monitor-save-scan').addEventListener('click', async function () {
    await saveMonitorConfig(true);
  });
  $('monitor-refresh').addEventListener('click', loadAlerts);

  $('broker-plan-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var planId = $('broker-plan-id').value.trim();
      var config = JSON.parse($('broker-plan-config').value);
      var data = await api('/api/broker/plans', {
        method: 'POST', body: JSON.stringify({ plan_id: planId, config: config })
      });
      setHTML('broker-plan-result', '<div class="notice">交易计划 ' + esc(data.plan_id) + ' 已登记。</div>');
      toast('交易计划已登记');
      await loadBrokerConfig();
    } catch (err) { showError('broker-plan-result', err); }
  });

  $('broker-order-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var order = JSON.parse($('broker-order').value);
      var submit = $('broker-submit-check').checked;
      var body = {
        order: order,
        confirm: $('broker-confirm').value,
        dry_run: !submit,
        use_live_price: $('broker-live-check').checked
      };
      var data = submit
        ? await api('/api/broker/submit', { method: 'POST', body: JSON.stringify(body) })
        : await api('/api/broker/preview', { method: 'POST', body: JSON.stringify(body) });
      renderBrokerOrder(data);
      toast(submit ? '订单已提交（纸面撮合）' : '风控预演完成');
      await loadBrokerAudit();
      await loadHealth();
    } catch (err) { showError('broker-order-result', err); }
  });

  $('broker-audit-refresh').addEventListener('click', loadBrokerAudit);
  $('broker-live-refresh').addEventListener('click', loadBrokerLivePrice);

  $('health-refresh').addEventListener('click', loadHealth);
  $('feedback-refresh').addEventListener('click', loadFeedback);

  $('feedback-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var data = await api('/api/feedback', {
        method: 'POST',
        body: JSON.stringify({
          kind: $('feedback-kind').value,
          reporter: $('feedback-reporter').value,
          target: $('feedback-target').value,
          content: $('feedback-content').value
        })
      });
      setHTML('feedback-add-result', '<div class="notice">已记录 ' + esc(data.item.id) + '</div>');
      toast('反馈已入账');
      await loadFeedback();
    } catch (err) { showError('feedback-add-result', err); }
  });

  $('sync-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      var issue = JSON.parse($('sync-issue').value);
      var data = await api('/api/feedback/sync', {
        method: 'POST',
        body: JSON.stringify({ issue: issue, event: $('sync-event').value })
      });
      setHTML('sync-result', '<div class="notice">' + esc(data.action) + '：' + esc(data.detail) + '</div>');
      toast('issue 同步完成');
      await loadFeedback();
    } catch (err) { showError('sync-result', err); }
  });

  $('db-refresh').addEventListener('click', async function () {
    await loadDbStatus();
    await loadDbEvents();
  });
  $('bt-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('bt-result', loadingHTML('正在回放真实日 K（可能数十秒）…'));
      var payload = {
        symbols: $('bt-symbols').value,
        limit: Number($('bt-limit').value || 280),
        horizon: $('bt-horizon').value,
        threshold: Number($('bt-threshold').value || 60),
        initial_cash: Number($('bt-cash').value || 100000),
        train_test: $('bt-train-test').checked
      };
      renderBacktest(await api('/api/backtest', { method: 'POST', body: JSON.stringify(payload) }));
      toast('回测完成');
    } catch (err) { showError('bt-result', err); }
  });
  $('rk-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('rk-result', loadingHTML('正在计算组合风险…'));
      var payload = {
        positions: JSON.parse($('rk-positions').value),
        confidence: Number($('rk-confidence').value)
      };
      renderRisk(await api('/api/portfolio-risk', { method: 'POST', body: JSON.stringify(payload) }));
      toast('风险计算完成');
    } catch (err) { showError('rk-result', err); }
  });
  $('ap-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('ap-result', loadingHTML('正在生成复核草案…'));
      var payload = { alerts: JSON.parse($('ap-alerts').value) };
      renderAlertPlan(await api('/api/alert-plan', { method: 'POST', body: JSON.stringify(payload) }));
      toast('草案已生成');
    } catch (err) { showError('ap-result', err); }
  });
  $('db-update-kline').addEventListener('click', dbUpdateKline);
  $('db-import').addEventListener('click', function () { dbAction('/api/db/import', '导入既有本地台账'); });
  $('db-snapshot').addEventListener('click', function () { dbAction('/api/db/snapshot-health', '归档健康快照'); });
  $('db-export').addEventListener('click', function () { dbAction('/api/db/export', '导出全库 JSON'); });
  $('db-check').addEventListener('click', function () { dbAction('/api/db/check', '完整性检查'); });
  $('db-vacuum').addEventListener('click', function () { dbAction('/api/db/vacuum', '整理空间'); });
  $('db-events-refresh').addEventListener('click', loadDbEvents);
  $('db-query-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    await runDbQuery();
  });
}

document.addEventListener('DOMContentLoaded', function () {
  bindEvents();
  var initial = (location.hash || '').replace('#', '');
  activateTab(PAGES[initial] ? initial : 'overview', false);
  loadOverview();
  loadScreenerHorizons();
  loadTradingCapabilities();
  loadMonitorRules();
  loadAlerts();
  loadBrokerConfig();
  loadBrokerAudit();
  loadHealth();
  loadPortfolios();
  loadFeedback();
  loadDbStatus();
  loadDbTables();
  loadDbEvents();
  bindJournal();
  loadJournal();
});
