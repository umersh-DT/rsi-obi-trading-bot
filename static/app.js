/* ==========================================================================
   Binance RSI-14 Short Automator — Frontend Controller
   ========================================================================== */

(() => {
  let latestStatus = null;
  let initialFormHydrated = false;
  let selectedQuickOpenTf = 'both';
  let scannerFilter = '';

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const wrap = $('toast-container');
    if (!wrap) return;
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 220ms ease';
      setTimeout(() => el.remove(), 240);
    }, 3600);
  }

  function fmtPrice(p) {
    if (p === null || p === undefined || Number.isNaN(Number(p))) return '—';
    const n = Number(p);
    if (n >= 1000) return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (n >= 1) return n.toFixed(4);
    if (n >= 0.01) return n.toFixed(5);
    return n.toFixed(7);
  }

  function fmtVol(v) {
    const n = Number(v || 0);
    if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
    if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(0) + 'K';
    return n.toFixed(0);
  }

  function fmtRsiBadge(rsi, threshold = 90) {
    if (rsi === null || rsi === undefined) return '<span class="rsi-badge">—</span>';
    const n = Number(rsi);
    let cls = 'rsi-badge';
    if (n > threshold) cls += ' hot';
    else if (n >= 78) cls += ' warm';
    else if (n <= 60) cls += ' cool';
    return `<span class="${cls}">${n.toFixed(2)}</span>`;
  }

  async function apiCall(path, options = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  // --------------------------------------------------------------------------
  // Eye-Care Warm Low-Blue-Light Filter
  // --------------------------------------------------------------------------
  function initEyeComfort() {
    const saved = localStorage.getItem('rsi_bot_eye_warm');
    if (saved === '1') {
      document.body.classList.add('eye-comfort-warm');
    }
    $('btn-eye-comfort').addEventListener('click', () => {
      const active = document.body.classList.toggle('eye-comfort-warm');
      localStorage.setItem('rsi_bot_eye_warm', active ? '1' : '0');
      showToast(active ? 'Eye-Care warm night filter enabled' : 'Standard low-glare dark theme restored');
    });
  }

  // --------------------------------------------------------------------------
  // Tabs Navigation
  // --------------------------------------------------------------------------
  function initTabs() {
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const target = btn.dataset.tab;
        document.querySelectorAll('.tab-btn').forEach((b) => b.classList.toggle('active', b === btn));
        document.querySelectorAll('.tab-pane').forEach((pane) => {
          pane.classList.toggle('active', pane.id === `pane-${target}`);
        });
      });
    });
  }

  // --------------------------------------------------------------------------
  // Hydrate Forms & Render Live Dashboard State
  // --------------------------------------------------------------------------
  function openTfsToCode(tfs) {
    const has4h = tfs.includes('4h');
    const has1d = tfs.includes('1d');
    if (has4h && has1d) return 'both';
    if (has1d) return '1d';
    return '4h';
  }

  function codeToOpenTfs(code) {
    if (code === '4h') return ['4h'];
    if (code === '1d') return ['1d'];
    return ['4h', '1d'];
  }

  function setQuickOpenTfUI(code) {
    selectedQuickOpenTf = code;
    document.querySelectorAll('#quick-open-tf-group button').forEach((b) => {
      b.classList.toggle('active', b.dataset.opentf === code);
    });
  }

  function updateCapitalPreview() {
    const pct = Number($('quick-capital-pct').value || 10);
    const wallet = latestStatus ? Number(latestStatus.account.wallet_balance_usdt || 0) : 500;
    const perTrade = (wallet * (pct / 100)).toFixed(2);
    $('quick-capital-usdt-preview').textContent = `= ${perTrade} USDT / trade`;
  }

  function hydrateFormsFromConfig(cfg) {
    setQuickOpenTfUI(openTfsToCode(cfg.opening_timeframes || ['4h', '1d']));
    $('quick-close-tf-select').value = cfg.closing_timeframe || '4h';
    $('quick-capital-pct').value = cfg.capital_pct_per_trade;
    if ($('quick-max-trades')) $('quick-max-trades').value = cfg.max_open_trades;

    $('cfg-tg-enabled').checked = Boolean(cfg.telegram_enabled);
    if ($('cfg-tg-hourly')) $('cfg-tg-hourly').checked = cfg.telegram_hourly_status !== false;
    if ($('cfg-tg-rsi99')) $('cfg-tg-rsi99').checked = cfg.telegram_extreme_rsi_enabled !== false;
    if ($('cfg-tg-rsi99-val')) $('cfg-tg-rsi99-val').value = cfg.telegram_extreme_rsi_threshold ?? 99;
    $('cfg-tg-token').value = cfg.telegram_bot_token || '';
    $('cfg-tg-chatid').value = cfg.telegram_chat_id || '';

    $('cfg-bn-key').value = cfg.binance_api_key || '';
    $('cfg-bn-secret').value = cfg.binance_api_secret || '';

    $('cfg-entry-rsi').value = cfg.entry_rsi_threshold;
    $('cfg-exit-rsi').value = cfg.exit_rsi_threshold;
    $('cfg-max-trades').value = cfg.max_open_trades;
    $('cfg-min-vol').value = cfg.min_quote_volume_24h;
    $('cfg-max-scan').value = cfg.max_symbols_to_scan;
    $('cfg-cooldown').value = cfg.cooldown_minutes;
    $('cfg-sl-pct').value = cfg.emergency_stop_loss_pct;
    $('cfg-daily-limit').value = cfg.daily_loss_limit_pct;
    if ($('cfg-obi-enabled')) $('cfg-obi-enabled').checked = Boolean(cfg.obi_filter_enabled);
    if ($('cfg-obi-max')) $('cfg-obi-max').value = cfg.obi_max_entry_threshold ?? -0.10;
    if ($('cfg-obi-levels')) $('cfg-obi-levels').value = cfg.obi_depth_levels ?? 20;
    $('cfg-rsi-reset').checked = Boolean(cfg.require_rsi_reset_for_reentry);
  }

  function renderStatus(data) {
    latestStatus = data;
    const { config: cfg, account, engine, stats, open_positions, closed_trades, alerts, scanner } = data;

    if (!initialFormHydrated) {
      hydrateFormsFromConfig(cfg);
      initialFormHydrated = true;
    }

    // Header Status & Mode
    const dot = $('bot-status-dot');
    const lbl = $('bot-status-label');
    const toggleBtn = $('btn-toggle-bot');
    if (engine.running) {
      dot.className = 'status-dot online';
      lbl.textContent = engine.is_scanning ? 'Engine Running (Scanning...)' : 'Engine Running (Auto-Short Active)';
      toggleBtn.textContent = 'Pause Auto-Trading';
      toggleBtn.className = 'btn btn-danger';
    } else {
      dot.className = 'status-dot paused';
      lbl.textContent = 'Engine Paused (Monitor Only)';
      toggleBtn.textContent = 'Start Auto-Trading';
      toggleBtn.className = 'btn btn-primary';
    }

    $('feed-source-label').textContent = engine.feed_label || 'Binance Feed';

    ['paper', 'testnet', 'live'].forEach((m) => {
      $(`mode-btn-${m}`).classList.toggle('active', cfg.mode === m);
    });

    $('badge-mode-pill').textContent = cfg.mode.toUpperCase();
    $('btn-quick-reset-paper').style.display = cfg.mode === 'paper' ? 'inline-flex' : 'none';
    $('btn-paper-test-signal').style.display = cfg.mode === 'paper' ? 'inline-flex' : 'none';

    // KPI Cards
    $('metric-wallet').textContent = `${Number(account.wallet_balance_usdt).toFixed(2)} USDT`;
    $('metric-per-trade').textContent = `${cfg.capital_pct_per_trade}% = ${Number(account.per_trade_capital_usdt).toFixed(2)} USDT / trade`;
    updateCapitalPreview();

    $('metric-slots').textContent = `${stats.open_slots} / ${stats.max_slots}`;
    $('metric-used-margin').textContent = `Margin in use: ${Number(account.used_margin_usdt).toFixed(2)} USDT`;
    if ($('metric-max-cap')) $('metric-max-cap').textContent = `Max ${stats.max_slots} trades`;
    $('tab-badge-open').textContent = `${stats.open_slots}/${stats.max_slots}`;
    $('tab-badge-history').textContent = `${stats.total_closed_trades}`;

    const slotWrap = $('slot-bars-wrap');
    slotWrap.innerHTML = '';
    const displayBars = Math.min(8, stats.max_slots);
    for (let i = 0; i < displayBars; i++) {
      const s = document.createElement('span');
      s.className = 'slot-bar' + (i < stats.open_slots ? ' filled' : '');
      slotWrap.appendChild(s);
    }

    const upnl = Number(account.unrealized_pnl_usdt || 0);
    const upnlEl = $('metric-upnl');
    upnlEl.textContent = `${upnl >= 0 ? '+' : ''}${upnl.toFixed(2)} USDT`;
    upnlEl.className = 'metric-value ' + (upnl > 0 ? 'text-pos' : upnl < 0 ? 'text-neg' : '');
    $('metric-equity').textContent = `Total Equity: ${Number(account.equity_usdt).toFixed(2)} USDT`;

    const rpnl = Number(stats.total_realized_pnl_usdt || 0);
    const rpnlEl = $('metric-rpnl');
    rpnlEl.textContent = `${rpnl >= 0 ? '+' : ''}${rpnl.toFixed(2)} USDT`;
    rpnlEl.className = 'metric-value ' + (rpnl > 0 ? 'text-pos' : rpnl < 0 ? 'text-neg' : '');
    $('metric-winrate').textContent = stats.total_closed_trades > 0 ? `Win Rate: ${stats.win_rate_pct}%` : 'Win Rate: —';
    $('metric-closed-count').textContent = `${stats.total_closed_trades} closed trade${stats.total_closed_trades === 1 ? '' : 's'}`;

    const tgActive = cfg.telegram_enabled && cfg.has_telegram_credentials;
    $('telegram-status-mini').textContent = tgActive ? 'Telegram: Active' : 'Telegram: Not Set';
    $('tg-configured-badge').textContent = tgActive ? 'Connected' : 'Not Configured';
    $('tg-configured-badge').className = 'tag ' + (tgActive ? 'tag-ok' : 'tag-warn');

    $('bn-configured-badge').textContent = cfg.has_binance_credentials
      ? `Keys Saved (${cfg.mode.toUpperCase()})`
      : 'Paper Mode (No Keys Set)';
    $('bn-configured-badge').className = 'tag ' + (cfg.has_binance_credentials ? 'tag-ok' : 'tag-info');

    renderOpenPositions(open_positions, cfg);
    renderScanner(scanner, engine, cfg);
    renderHistoryAndAlerts(closed_trades, alerts);
  }

  // --------------------------------------------------------------------------
  // Render Active Short Positions (With Per-Trade Closing Timeframe Dropdown!)
  // --------------------------------------------------------------------------
  function renderOpenPositions(positions, cfg) {
    // Avoid rebuilding DOM if user currently has a closing-TF dropdown open inside positions container
    const activeEl = document.activeElement;
    if (activeEl && activeEl.classList && activeEl.classList.contains('pos-close-tf-select')) {
      return;
    }

    const container = $('open-positions-container');
    const maxSlots = cfg.max_open_trades || 2;
    const htmlParts = [];

    positions.forEach((pos) => {
      const upnl = Number(pos.unrealized_pnl_usdt || 0);
      const upnlPct = Number(pos.unrealized_pnl_pct || 0);
      const pnlClass = upnl >= 0 ? 'text-pos' : 'text-neg';
      const sign = upnl >= 0 ? '+' : '';

      const closeRsi = pos.current_closing_rsi !== null && pos.current_closing_rsi !== undefined
        ? Number(pos.current_closing_rsi)
        : Number(pos.entry_rsi);
      const startRsi = Math.max(90, Number(pos.entry_rsi || 90));
      const targetRsi = Number(pos.target_exit_rsi || 60);
      // Progress 0% at RSI >= startRsi, 100% when RSI reaches targetRsi (60)
      const pctToClose = Math.max(4, Math.min(100, ((startRsi - closeRsi) / Math.max(1, startRsi - targetRsi)) * 100));

      const tfs = ['5m', '15m', '30m', '1h', '2h', '4h', '1d'];
      const optionsHtml = tfs
        .map((tf) => `<option value="${tf}" ${pos.closing_timeframe === tf ? 'selected' : ''}>Close on ${tf.toUpperCase()} RSI ≤ ${targetRsi}</option>`)
        .join('');

      const estPriceStr = pos.estimated_exit_price
        ? `Est. RSI ${targetRsi} Price: ${fmtPrice(pos.estimated_exit_price)} USDT`
        : `Target: ${pos.closing_timeframe.toUpperCase()} RSI ≤ ${targetRsi}`;

      const markP = pos.mark_price ? Number(pos.mark_price) : Number(pos.current_price);
      const lastPnl = pos.last_price_pnl_usdt !== null && pos.last_price_pnl_usdt !== undefined
        ? Number(pos.last_price_pnl_usdt)
        : upnl;
      const lastSign = lastPnl >= 0 ? '+' : '';
      const subLastPnlHtml = Math.abs(lastPnl - upnl) >= 0.01
        ? `<div class="mono" style="font-size:11px;color:var(--text-muted);text-align:right;margin-top:2px;">Last-Price PnL: ${lastSign}${lastPnl.toFixed(2)} USDT</div>`
        : '';

      htmlParts.push(`
        <div class="position-card">
          <div class="pos-top">
            <div class="pos-symbol-wrap">
              <span class="pos-symbol">${pos.symbol}</span>
              <span class="tag tag-short">SELL / SHORT 1x CROSS</span>
              ${pos.is_simulated_signal ? '<span class="tag tag-warn">TEST</span>' : ''}
            </div>
            <div>
              <div class="mono ${pnlClass}" style="font-weight:700;font-size:15px;text-align:right;">
                ${sign}${upnl.toFixed(2)} USDT (${sign}${upnlPct.toFixed(2)}%)
              </div>
              ${subLastPnlHtml}
            </div>
          </div>

          <div class="pos-metrics">
            <div>
              <div class="pos-kv-label">Entry → Mark (Last)</div>
              <div class="pos-kv-val">${fmtPrice(pos.entry_price)} → ${fmtPrice(markP)} <span style="color:var(--text-muted);font-size:11.5px;">(${fmtPrice(pos.current_price)})</span></div>
            </div>
            <div>
              <div class="pos-kv-label">Capital Allocated (1x)</div>
              <div class="pos-kv-val">${Number(pos.margin_usdt).toFixed(2)} USDT (${pos.quantity})</div>
            </div>
            <div>
              <div class="pos-kv-label">Opened On (${pos.opening_timeframe.toUpperCase()})</div>
              <div class="pos-kv-val">RSI ${Number(pos.entry_rsi).toFixed(2)}</div>
            </div>
          </div>

          <div class="rsi-progress-box">
            <div class="rsi-progress-header">
              <span>Live <strong>${pos.closing_timeframe.toUpperCase()}</strong> RSI(14): <strong class="mono">${closeRsi.toFixed(2)}</strong> → Target <strong>≤ ${targetRsi.toFixed(0)}</strong></span>
              <span class="mono" style="color:var(--text-muted);font-size:11.5px;">${estPriceStr}</span>
            </div>
            <div class="rsi-track">
              <div class="rsi-fill" style="width:${pctToClose.toFixed(1)}%;"></div>
            </div>
          </div>

          <div class="pos-footer">
            <div style="display:flex;align-items:center;gap:8px;">
              <label style="font-size:11.5px;color:var(--text-secondary);">Closing TF:</label>
              <select class="select-control mono pos-close-tf-select" data-posid="${pos.id}" style="height:30px;font-size:12px;">
                ${optionsHtml}
              </select>
            </div>
            <button type="button" class="btn btn-danger btn-sm btn-close-pos" data-posid="${pos.id}" data-sym="${pos.symbol}">
              Close Position Now
            </button>
          </div>
        </div>
      `);
    });

    const remainingSlots = Math.max(0, maxSlots - positions.length);
    if (remainingSlots > 0) {
      const boxesToShow = positions.length === 0 ? Math.min(2, remainingSlots) : 1;
      for (let b = 0; b < boxesToShow; b++) {
        const extraLabel =
          b === boxesToShow - 1 && remainingSlots > boxesToShow
            ? ` (+${remainingSlots - boxesToShow} more open slots ready · Max ${maxSlots})`
            : ` (${positions.length} / ${maxSlots} active)`;
        htmlParts.push(`
          <div class="empty-slot">
            Slot Ready${extraLabel} — Scanning Binance USDT Perps for ${cfg.opening_timeframes.map((t) => t.toUpperCase()).join(' / ')} RSI(14) &gt; ${cfg.entry_rsi_threshold}
          </div>
        `);
      }
    }

    container.innerHTML = htmlParts.join('');

    container.querySelectorAll('.pos-close-tf-select').forEach((sel) => {
      sel.addEventListener('change', async (e) => {
        const posId = e.target.dataset.posid;
        const newTf = e.target.value;
        try {
          const res = await apiCall(`/api/positions/${posId}/closing-tf`, {
            method: 'POST',
            body: JSON.stringify({ closing_timeframe: newTf }),
          });
          showToast(res.message);
          await fetchStatus();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    container.querySelectorAll('.btn-close-pos').forEach((btn) => {
      btn.addEventListener('click', async () => {
        const posId = btn.dataset.posid;
        const sym = btn.dataset.sym;
        btn.disabled = true;
        btn.textContent = 'Closing...';
        try {
          const res = await apiCall(`/api/positions/${posId}/close`, { method: 'POST' });
          showToast(res.message || `Closed ${sym}`);
          await fetchStatus();
        } catch (err) {
          showToast(err.message);
          btn.disabled = false;
          btn.textContent = 'Close Position Now';
        }
      });
    });
  }

  // --------------------------------------------------------------------------
  // Render Live Scanner Leaderboard
  // --------------------------------------------------------------------------
  function renderScanner(rows, engine, cfg) {
    const meta = $('scanner-meta-label');
    if (engine.last_scan_at) {
      meta.textContent = `Scanned ${engine.scanned_count} of ${engine.total_pairs_available} liquid USDT Perps in ${engine.last_scan_duration_s}s · Last update: ${engine.last_scan_at}`;
    } else if (engine.is_scanning) {
      meta.textContent = 'Initial full-market Binance scan in progress...';
    }

    const tbody = $('scanner-tbody');
    const filtered = scannerFilter
      ? rows.filter((r) => r.symbol.includes(scannerFilter))
      : rows;

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--text-muted);padding:24px;">${
        engine.is_scanning ? 'Scanning Binance Perpetual pairs...' : 'No matching coins found.'
      }</td></tr>`;
      return;
    }

    const thresh = cfg.entry_rsi_threshold || 90;
    tbody.innerHTML = filtered
      .slice(0, 50)
      .map((r) => {
        const chg = Number(r.change_24h_pct || 0);
        const chgCls = chg >= 0 ? 'text-pos' : 'text-neg';
        const dist = Number(r.distance_to_90);
        const statusTag = r.already_open
          ? '<span class="tag tag-info">OPEN (1-TRADE LOCK)</span>'
          : r.signal_ready
          ? '<span class="tag tag-short">RSI &gt; 90 SHORT SIGNAL</span>'
          : dist <= 10
          ? '<span class="tag tag-warn">Approaching 90</span>'
          : '<span style="color:var(--text-muted);font-size:12px;">Monitoring</span>';

        return `
          <tr>
            <td class="mono" style="font-weight:700;">${r.symbol}</td>
            <td class="mono text-right">${fmtPrice(r.price)}</td>
            <td class="mono text-right ${chgCls}">${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%</td>
            <td class="mono text-right" style="color:var(--text-secondary);">${fmtVol(r.quote_volume_24h)}</td>
            <td class="text-right">${fmtRsiBadge(r.rsi_4h, thresh)}</td>
            <td class="text-right">${fmtRsiBadge(r.rsi_1d, thresh)}</td>
            <td class="mono text-right" style="color:var(--text-secondary);">${r.already_open ? 'ACTIVE' : dist <= 0 ? 'TRIGGERED' : `-${dist.toFixed(2)} pts`}</td>
            <td class="mono text-right" style="color:var(--text-secondary);">${r.est_price_for_90 ? fmtPrice(r.est_price_for_90) : '—'}</td>
            <td class="text-right">${statusTag}</td>
          </tr>
        `;
      })
      .join('');
  }

  // --------------------------------------------------------------------------
  // Render Trade History & Telegram Alert Feed
  // --------------------------------------------------------------------------
  function renderHistoryAndAlerts(closed, alerts) {
    const hbody = $('history-tbody');
    if (!closed || !closed.length) {
      hbody.innerHTML = '<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:22px;">No closed trades yet.</td></tr>';
    } else {
      hbody.innerHTML = closed
        .map((t) => {
          const pnl = Number(t.realized_pnl_usdt || 0);
          const pct = Number(t.realized_pnl_pct || 0);
          const cls = pnl >= 0 ? 'text-pos' : 'text-neg';
          const sign = pnl >= 0 ? '+' : '';
          const exRsi = t.exit_rsi !== null && t.exit_rsi !== undefined ? Number(t.exit_rsi).toFixed(1) : '—';
          return `
            <tr>
              <td class="mono" style="font-weight:700;">${t.symbol}</td>
              <td class="mono">${t.opening_timeframe.toUpperCase()} → ${t.closing_timeframe.toUpperCase()}</td>
              <td class="mono text-right">${fmtPrice(t.entry_price)} → ${fmtPrice(t.exit_price)}</td>
              <td class="mono text-right">${Number(t.entry_rsi).toFixed(1)} → ${exRsi}</td>
              <td class="mono text-right ${cls}" style="font-weight:600;">${sign}${pnl.toFixed(2)} USDT (${sign}${pct.toFixed(2)}%)</td>
              <td class="mono" style="font-size:11.5px;color:var(--text-muted);">${t.closed_at}</td>
            </tr>
          `;
        })
        .join('');
    }

    const feed = $('alerts-feed');
    if (!alerts || !alerts.length) {
      feed.innerHTML = '<div style="color:var(--text-muted);text-align:center;padding:20px;">No notifications recorded yet.</div>';
    } else {
      feed.innerHTML = alerts
        .map((a) => {
          const badge = a.telegram_sent
            ? '<span class="tag tag-ok" style="margin-left:6px;">Telegram Sent</span>'
            : '';
          return `
            <div class="alert-item">
              <div>
                <div class="alert-title">${a.title} ${badge}</div>
                <div class="alert-msg">${a.message}</div>
              </div>
              <div class="alert-time">${a.timestamp}</div>
            </div>
          `;
        })
        .join('');
    }
  }

  // --------------------------------------------------------------------------
  // Backtest SVG Equity Chart Renderer
  // --------------------------------------------------------------------------
  function renderBacktestChart(curve) {
    const box = $('bt-chart-box');
    if (!curve || curve.length < 2) {
      box.innerHTML = '<div style="display:grid;place-items:center;height:100%;color:var(--text-muted);">No RSI &gt; 90 trades occurred in this window (flat equity). Try 4H or lower Entry RSI to inspect sample curve.</div>';
      return;
    }

    const w = 900;
    const h = 185;
    const padX = 16;
    const padY = 18;
    const vals = curve.map((p) => Number(p.equity));
    const minV = Math.min(...vals);
    const maxV = Math.max(...vals);
    const span = Math.max(1, maxV - minV);

    const pts = curve.map((p, idx) => {
      const x = padX + (idx / (curve.length - 1)) * (w - padX * 2);
      const y = h - padY - ((Number(p.equity) - minV) / span) * (h - padY * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    const isGain = vals[vals.length - 1] >= vals[0];
    const stroke = isGain ? 'hsl(162, 58%, 46%)' : 'hsl(6, 74%, 58%)';

    box.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" preserveAspectRatio="none">
        <polyline fill="none" stroke="${stroke}" stroke-width="2.4" points="${pts.join(' ')}" />
      </svg>
    `;
  }

  // --------------------------------------------------------------------------
  // Wire Event Listeners
  // --------------------------------------------------------------------------
  async function fetchStatus() {
    try {
      const data = await apiCall('/api/status');
      renderStatus(data);
    } catch (err) {
      console.error('Status poll error:', err);
    }
  }

  function wireActions() {
    // Mode switcher
    ['paper', 'testnet', 'live'].forEach((m) => {
      $(`mode-btn-${m}`).addEventListener('click', async () => {
        if (m === 'live') {
          const ok = window.confirm('Switch to BINANCE LIVE Perpetual Futures mode? Ensure your API keys are saved and verified first.');
          if (!ok) return;
        }
        try {
          const res = await apiCall('/api/config', {
            method: 'POST',
            body: JSON.stringify({ mode: m }),
          });
          hydrateFormsFromConfig(res.config);
          showToast(`Switched mode to ${m.toUpperCase()}`);
          await fetchStatus();
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    // Start / Pause Bot
    $('btn-toggle-bot').addEventListener('click', async () => {
      if (!latestStatus) return;
      const nextState = !latestStatus.engine.running;
      try {
        await apiCall('/api/bot/toggle', {
          method: 'POST',
          body: JSON.stringify({ running: nextState }),
        });
        showToast(nextState ? 'Auto-Trading STARTED' : 'Auto-Trading PAUSED');
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Quick Strategy Bar
    document.querySelectorAll('#quick-open-tf-group button').forEach((btn) => {
      btn.addEventListener('click', () => setQuickOpenTfUI(btn.dataset.opentf));
    });

    $('quick-capital-pct').addEventListener('input', updateCapitalPreview);

    $('btn-apply-quick-rules').addEventListener('click', async () => {
      const btn = $('btn-apply-quick-rules');
      btn.disabled = true;
      try {
        const payload = {
          opening_timeframes: codeToOpenTfs(selectedQuickOpenTf),
          closing_timeframe: $('quick-close-tf-select').value,
          apply_closing_tf_to_open: true,
          capital_pct_per_trade: Number($('quick-capital-pct').value || 10),
          max_open_trades: Number($('quick-max-trades') ? $('quick-max-trades').value : 2),
        };
        const res = await apiCall('/api/config', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        hydrateFormsFromConfig(res.config);
        showToast(`Rules applied (Max ${res.config.max_open_trades} open trades)`);
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    // Quick Paper Capital Reset
    $('btn-quick-reset-paper').addEventListener('click', async () => {
      const curr = latestStatus ? latestStatus.account.wallet_balance_usdt : 500;
      const input = window.prompt('Enter Paper Account Starting Capital (USDT):', String(curr));
      if (!input) return;
      const val = Number(input);
      if (Number.isNaN(val) || val <= 0) {
        showToast('Please enter a valid positive USDT amount.');
        return;
      }
      try {
        await apiCall('/api/paper/reset', {
          method: 'POST',
          body: JSON.stringify({ balance: val }),
        });
        showToast(`Paper capital set to ${val.toFixed(2)} USDT`);
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Paper Test Signal
    $('btn-paper-test-signal').addEventListener('click', async () => {
      const btn = $('btn-paper-test-signal');
      btn.disabled = true;
      try {
        const res = await apiCall('/api/paper/simulate', {
          method: 'POST',
          body: JSON.stringify({}),
        });
        showToast(res.message);
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });

    // Manual Scan & Filter
    $('scanner-search-input').addEventListener('input', (e) => {
      scannerFilter = (e.target.value || '').trim().toUpperCase();
      if (latestStatus) {
        renderScanner(latestStatus.scanner, latestStatus.engine, latestStatus.config);
      }
    });

    $('btn-scan-now').addEventListener('click', async () => {
      const btn = $('btn-scan-now');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        const res = await apiCall('/api/scan', { method: 'POST' });
        showToast(`Scanned ${res.scanned} active USDT Perpetual coins`);
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Scan Now';
      }
    });

    // Telegram Save & Test
    $('btn-save-telegram').addEventListener('click', async () => {
      try {
        const res = await apiCall('/api/config', {
          method: 'POST',
          body: JSON.stringify({
            telegram_enabled: $('cfg-tg-enabled').checked,
            telegram_hourly_status: $('cfg-tg-hourly') ? $('cfg-tg-hourly').checked : true,
            telegram_extreme_rsi_enabled: $('cfg-tg-rsi99') ? $('cfg-tg-rsi99').checked : true,
            telegram_extreme_rsi_threshold: Number($('cfg-tg-rsi99-val') ? $('cfg-tg-rsi99-val').value : 99),
            telegram_bot_token: $('cfg-tg-token').value,
            telegram_chat_id: $('cfg-tg-chatid').value,
          }),
        });
        hydrateFormsFromConfig(res.config);
        showToast('Telegram alert settings saved');
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      }
    });

    $('btn-test-telegram').addEventListener('click', async () => {
      const btn = $('btn-test-telegram');
      btn.disabled = true;
      btn.textContent = 'Sending...';
      try {
        const res = await apiCall('/api/telegram/test', {
          method: 'POST',
          body: JSON.stringify({
            bot_token: $('cfg-tg-token').value,
            chat_id: $('cfg-tg-chatid').value,
          }),
        });
        showToast(res.message || 'Test alert sent!');
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Send Test Alert';
      }
    });

    if ($('btn-send-status-now')) {
      $('btn-send-status-now').addEventListener('click', async () => {
        const btn = $('btn-send-status-now');
        btn.disabled = true;
        try {
          const res = await apiCall('/api/telegram/status-now', { method: 'POST' });
          showToast(res.message);
        } catch (err) {
          showToast(err.message);
        } finally {
          btn.disabled = false;
        }
      });
    }

    // Binance Save & Verify
    $('btn-save-binance').addEventListener('click', async () => {
      try {
        const res = await apiCall('/api/config', {
          method: 'POST',
          body: JSON.stringify({
            binance_api_key: $('cfg-bn-key').value,
            binance_api_secret: $('cfg-bn-secret').value,
          }),
        });
        hydrateFormsFromConfig(res.config);
        showToast('Binance Futures API credentials saved locally');
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      }
    });

    async function verifyBinance(targetMode) {
      const out = $('bn-verify-output');
      out.textContent = `Verifying ${targetMode.toUpperCase()} connection...`;
      try {
        const res = await apiCall('/api/binance/verify', {
          method: 'POST',
          body: JSON.stringify({
            mode: targetMode,
            api_key: $('cfg-bn-key').value,
            api_secret: $('cfg-bn-secret').value,
          }),
        });
        out.innerHTML = `<span class="text-pos">Connected (${targetMode.toUpperCase()}): Wallet ${res.wallet_balance_usdt} USDT · Available ${res.available_balance_usdt} USDT · ${res.position_mode}</span>`;
        showToast(`Binance ${targetMode.toUpperCase()} verified!`);
      } catch (err) {
        out.innerHTML = `<span class="text-neg">${err.message}</span>`;
      }
    }

    $('btn-verify-testnet').addEventListener('click', () => verifyBinance('testnet'));
    $('btn-verify-live').addEventListener('click', () => verifyBinance('live'));

    // Advanced Settings Save
    $('btn-save-advanced').addEventListener('click', async () => {
      try {
        const res = await apiCall('/api/config', {
          method: 'POST',
          body: JSON.stringify({
            entry_rsi_threshold: Number($('cfg-entry-rsi').value),
            exit_rsi_threshold: Number($('cfg-exit-rsi').value),
            max_open_trades: Number($('cfg-max-trades').value),
            min_quote_volume_24h: Number($('cfg-min-vol').value),
            max_symbols_to_scan: Number($('cfg-max-scan').value),
            cooldown_minutes: Number($('cfg-cooldown').value),
            emergency_stop_loss_pct: Number($('cfg-sl-pct').value),
            daily_loss_limit_pct: Number($('cfg-daily-limit').value),
            obi_filter_enabled: $('cfg-obi-enabled') ? $('cfg-obi-enabled').checked : false,
            obi_max_entry_threshold: Number($('cfg-obi-max') ? $('cfg-obi-max').value : -0.10),
            obi_depth_levels: Number($('cfg-obi-levels') ? $('cfg-obi-levels').value : 20),
            require_rsi_reset_for_reentry: $('cfg-rsi-reset').checked,
          }),
        });
        hydrateFormsFromConfig(res.config);
        showToast('Advanced strategy & safety rules saved');
        await fetchStatus();
      } catch (err) {
        showToast(err.message);
      }
    });

    // Multi-Timeframe Historical Backtester
    $('btn-run-backtest').addEventListener('click', async () => {
      const btn = $('btn-run-backtest');
      btn.disabled = true;
      btn.textContent = 'Running Backtest...';
      try {
        const res = await apiCall('/api/backtest', {
          method: 'POST',
          body: JSON.stringify({
            opening_timeframe: $('bt-open-tf').value,
            closing_timeframe: $('bt-close-tf').value,
            initial_capital: Number($('bt-capital').value || 500),
            capital_pct_per_trade: Number($('bt-pct').value || 10),
            entry_rsi: Number($('bt-entry-rsi').value || 90),
            exit_rsi: Number($('bt-exit-rsi').value || 60),
            max_coins: Number($('bt-max-coins').value || 25),
            lookback_bars: Number($('bt-bars') ? $('bt-bars').value : 1000),
            stop_loss_pct: Number($('bt-sl-pct') ? $('bt-sl-pct').value : 0),
            use_imbalance_filter: $('bt-use-ofi') ? $('bt-use-ofi').checked : false,
            max_entry_imbalance: Number($('bt-max-ofi') ? $('bt-max-ofi').value : 0),
            custom_symbols_csv: $('bt-custom-symbols').value || '',
          }),
        });

        $('bt-results-area').style.display = 'block';
        const ofiNote = res.use_imbalance_filter ? ` · ${res.filtered_by_imbalance || 0} skipped by OFI` : '';
        $('bt-res-window').textContent = `${res.symbols_scanned} coins${ofiNote}`;
        $('bt-res-equity').textContent = `${res.final_equity_usdt.toFixed(2)} USDT`;
        const sign = res.net_pnl_usdt >= 0 ? '+' : '';
        $('bt-res-return').textContent = `${sign}${res.net_pnl_usdt.toFixed(2)} USDT (${sign}${res.net_return_pct.toFixed(2)}%)`;
        $('bt-res-return').className = 'metric-sub mono ' + (res.net_pnl_usdt >= 0 ? 'text-pos' : 'text-neg');

        $('bt-res-winrate').textContent = res.total_closed_trades > 0 ? `${res.win_rate_pct}%` : '0 Trades';
        $('bt-res-counts').textContent = `${res.wins}W / ${res.losses}L (${res.total_closed_trades} closed, ${res.open_at_end_count} open at end)`;
        $('bt-res-pf').textContent = String(res.profit_factor);
        $('bt-res-dd').textContent = `-${res.max_drawdown_pct.toFixed(2)}%`;

        renderBacktestChart(res.equity_curve);

        const tbody = $('bt-trades-tbody');
        if (!res.trades.length) {
          tbody.innerHTML = '<tr><td colspan="10" style="text-align:center;color:var(--text-muted);padding:20px;">No coins crossed RSI &gt; ' + $('bt-entry-rsi').value + ' in this historical window.</td></tr>';
        } else {
          tbody.innerHTML = res.trades
            .map((t) => {
              const cls = t.pnl_usdt >= 0 ? 'text-pos' : 'text-neg';
              const s = t.pnl_usdt >= 0 ? '+' : '';
              const ofiVal = Number(t.entry_imbalance || 0);
              const ofiStr = `${ofiVal >= 0 ? '+' : ''}${ofiVal.toFixed(2)}`;
              return `
                <tr>
                  <td class="mono" style="font-weight:700;">${t.symbol}</td>
                  <td class="mono">${t.opened_at}</td>
                  <td class="mono">${t.closed_at}</td>
                  <td class="mono">${t.opening_tf.toUpperCase()} → ${t.closing_tf.toUpperCase()}</td>
                  <td class="mono text-right">${fmtPrice(t.entry_price)}</td>
                  <td class="mono text-right">${fmtPrice(t.exit_price)}</td>
                  <td class="mono text-right">${t.entry_rsi}</td>
                  <td class="mono text-right">${ofiStr}</td>
                  <td class="mono text-right">${t.exit_rsi}</td>
                  <td class="mono text-right ${cls}" style="font-weight:600;">${s}${t.pnl_usdt.toFixed(2)} USDT (${s}${t.pnl_pct.toFixed(2)}%)</td>
                </tr>
              `;
            })
            .join('');
        }
        showToast(`Backtest completed: ${res.total_closed_trades} closed trades`);
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Run Historical Backtest';
      }
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    initEyeComfort();
    initTabs();
    wireActions();
    fetchStatus();
    setInterval(fetchStatus, 1000);
  });
})();
