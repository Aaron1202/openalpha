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

function setHTML(id, html) { $(id).innerHTML = html; }

function showError(id, err) {
  var msg = err && err.message ? err.message : String(err);
  setHTML(id, '<div class="error">' + esc(msg) + '</div>');
}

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
  var width = 680, height = 220, pad = 28;
  var min = Math.min.apply(null, nums), max = Math.max.apply(null, nums);
  var span = max - min || 1;
  var points = nums.map(function (value, index) {
    var x = pad + index * (width - 2 * pad) / (nums.length - 1);
    var y = height - pad - (value - min) / span * (height - 2 * pad);
    return x.toFixed(1) + ',' + y.toFixed(1);
  }).join(' ');
  var base = height - pad;
  return '<div class="chart-box"><svg viewBox="0 0 ' + width + ' ' + height + '" role="img" aria-label="价格序列折线图">' +
    '<line x1="' + pad + '" y1="' + base + '" x2="' + (width - pad) + '" y2="' + base + '" stroke="#e3e6ec"/>' +
    '<polyline fill="none" stroke="#1f4e79" stroke-width="2" points="' + points + '"/>' +
    '<text x="' + pad + '" y="18" fill="#6b7280" font-size="11">输入序列走势（' + nums.length + ' 个点）</text>' +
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
    setHTML('quote-result', '<div class="notice">未取得行情：' +
      esc((data.gaps || []).join('；')) + '</div>');
    return;
  }
  var quote = data.quote;
  var change = quote.change_percent;
  var cls = change == null ? '' : (change > 0 ? 'up' : (change < 0 ? 'down' : ''));
  var changeText = change == null ? '' : '<div class="' + cls + '">' + fmt(change * 100) + '%</div>';
  setHTML('quote-result', '<div class="card"><div class="price-big ' + cls + '">¥ ' + fmt(quote.price) + '</div>' +
    changeText + '<p class="hint">' + esc(quote.citation) + '</p>' +
    '<p class="hint">' + esc(quote.source) + ' · ' + esc(quote.observed_at || quote.as_of) + '</p>' +
    '<p class="disclaimer-text">' + esc(data.disclaimer) + '</p></div>');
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

async function loadOverview() {
  try {
    var data = await api('/api/overview');
    $('version-badge').textContent = 'v' + data.version;
    $('global-disclaimer').textContent = data.disclaimer;
    var cards = [
      ['内置技能', data.counts.skills], ['反馈条目', data.counts.feedback],
      ['本地组合', data.counts.portfolios], ['健康调用', data.health_summary.ok + data.health_summary.error]
    ];
    setHTML('overview-cards', cards.map(function (card) {
      return '<div class="metric-card"><div class="metric-label">' + esc(card[0]) +
        '</div><div class="metric-value">' + esc(card[1]) + '</div></div>';
    }).join(''));
    setHTML('overview-capabilities', data.capabilities.map(function (cap) {
      return '<li>' + esc(cap) + '</li>';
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
    setHTML('broker-live-price', '<div class="notice">正在从真实行情源取价…</div>');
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
    if (scanAfter) {
      setHTML('monitor-scan-result', '<div class="notice">正在扫描…</div>');
      var result = await api('/api/monitor/scan', { method: 'POST', body: JSON.stringify({ config: config }) });
      renderScan(result);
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
    setHTML('valuation-result', '<div class="notice">正在取价估值…</div>');
    renderValuation(await api('/api/portfolios/' + encodeURIComponent(id) + '/valuation'));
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
    btn.addEventListener('click', function () {
      Array.prototype.forEach.call(document.querySelectorAll('.tab'), function (tab) {
        tab.classList.remove('active');
      });
      Array.prototype.forEach.call(document.querySelectorAll('.panel'), function (panel) {
        panel.classList.remove('active');
      });
      btn.classList.add('active');
      $('tab-' + btn.getAttribute('data-tab')).classList.add('active');
    });
  });

  setHTML('quant-indicators', METRICS.map(function (name) {
    return '<label><input type="checkbox" class="qmetric" value="' + name + '"> ' + esc(LABELS[name]) + '</label>';
  }).join(''));

  $('research-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('research-result', '<div class="notice">正在生成报告…</div>');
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
      setHTML('quant-result', '<div class="notice">正在计算…</div>');
      renderQuant(await api('/api/quant', { method: 'POST', body: JSON.stringify(payload) }));
    } catch (err) { showError('quant-result', err); }
  });

  $('quote-form').addEventListener('submit', async function (event) {
    event.preventDefault();
    try {
      setHTML('quote-result', '<div class="notice">正在查询行情…</div>');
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
      setHTML('trading-result', '<div class="notice">正在运行规则检查…</div>');
      var data = await api('/api/trading/run', {
        method: 'POST',
        body: JSON.stringify({ capability: capability, config: config })
      });
      renderTrading(data);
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
      await loadFeedback();
    } catch (err) { showError('sync-result', err); }
  });
}

document.addEventListener('DOMContentLoaded', function () {
  bindEvents();
  loadOverview();
  loadTradingCapabilities();
  loadMonitorRules();
  loadAlerts();
  loadBrokerConfig();
  loadBrokerAudit();
  loadHealth();
  loadPortfolios();
  loadFeedback();
});
