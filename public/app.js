const IS_LOCAL = location.hostname === 'localhost' || location.hostname === '127.0.0.1';
const DEFAULT_ESTATES = ['灝景灣', '盈翠半島'];
const MIN_AREA_SQFT = 600;

let dashboardData = null;
let cclChart = null;
let activeRange = '1y';
let hiddenSeries = new Set();

const filters = {
  source: 'all',
  auth: 'all',
  price: 'all',
  area: 'all',
  psf: 'all',
  layout: 'all',
  sort: 'newest',
  estates: new Set(DEFAULT_ESTATES),
};

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatPriceWan(hkd) {
  if (!hkd || hkd <= 0) return '價格待詢';
  const wan = hkd / 10000;
  return `$${wan.toLocaleString('en-HK', { maximumFractionDigits: wan % 1 === 0 ? 0 : 1 })}萬`;
}

function formatPsf(psf) {
  if (!psf || psf <= 0) return '--';
  return `$${Math.round(psf).toLocaleString('en-HK')}/呎`;
}

function updateCountdown() {
  const el = document.getElementById('countdownText');
  if (!el) return;
  const now = new Date();
  const hktStr = now.toLocaleString('en-US', { timeZone: 'Asia/Hong_Kong', hour12: false });
  const hktNow = new Date(hktStr);

  const candidates = [9, 18].map((hr) => {
    const d = new Date(hktNow);
    d.setHours(hr, 0, 0, 0);
    if (d <= hktNow) d.setDate(d.getDate() + 1);
    return d;
  });
  candidates.sort((a, b) => a - b);
  const diffMs = candidates[0] - hktNow;
  const mins = Math.max(1, Math.floor(diffMs / 60000));
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  const targetHr = String(candidates[0].getHours()).padStart(2, '0');
  el.textContent = `距下次 ${targetHr}:00 更新還有 ${hrs} 小時 ${remMins} 分`;
}

function renderKpis(data) {
  const cclCard = data.indices.cards.find((c) => c.key === 'ccl') || data.indices.cards[0];
  document.getElementById('lastUpdatedText').textContent = data.meta.generatedAtDisplay || '--';

  if (cclCard) {
    document.getElementById('kpiCclValue').textContent = Number(cclCard.index).toFixed(2);
    const delta = Number(cclCard.trendChangeWeek || 0);
    const deltaEl = document.getElementById('kpiCclDelta');
    deltaEl.textContent = `按週 ${delta > 0 ? '+' : ''}${delta.toFixed(2)}%`;
    deltaEl.className = `kpi-delta ${delta >= 0 ? 'up' : 'down'}`;
    document.getElementById('kpiCclDate').textContent =
      `指數週期截至 ${cclCard.voteDate}（公佈日 ${cclCard.publishDate}）`;
  }

  const stats = data.authenticityStats;
  document.getElementById('kpiTotalListings').textContent = stats.total;
  const srcParts = (data.meta.sources || []).map((s) => `${s.name} ${s.matched24h}`);
  document.getElementById('kpiSourceBreakdown').textContent = srcParts.join(' · ');

  document.getElementById('kpiGenuine').textContent = stats.genuine;
  document.getElementById('kpiCaution').textContent = stats.caution;
  document.getElementById('kpiFishing').textContent = stats.fishing;
  document.getElementById('kpiHelperCount').textContent =
    `當中 ${stats.withHelperRoom} 個明確標註連工人房`;

  const medPsf = data.meta.medianPrivatePsf;
  document.getElementById('kpiMedianPsf').textContent = medPsf
    ? `$${Number(medPsf).toLocaleString('en-HK')}`
    : '--';

  const healthParts = (data.meta.sources || []).map((s) =>
    s.ok ? `${s.name}: 掃描 ${s.rawScanned} → ${s.matched24h} 盤` : `${s.name}: 抓取失敗 (${s.error})`
  );
  document.getElementById('sourceHealthText').textContent = healthParts.join(' | ');
}

function getRangeSliceCount(dates, range) {
  const map = { '3m': 14, '6m': 27, '1y': 53, '3y': 157, '5y': 261 };
  const n = map[range] || 53;
  return Math.max(0, dates.length - n);
}

function renderIndexCards(data) {
  const grid = document.getElementById('indexCardsGrid');
  grid.innerHTML = data.indices.cards
    .map((c) => {
      const wk = Number(c.trendChangeWeek || 0);
      const mo = Number(c.trendChangeMonth || 0);
      const wkCls = wk > 0 ? 'up' : wk < 0 ? 'down' : 'flat';
      const mutedCls = hiddenSeries.has(c.key) ? 'muted' : '';
      const hlCls = c.isLocalHighlight ? 'highlight' : '';
      return `
        <div class="idx-card ${mutedCls} ${hlCls}" data-key="${escapeHtml(c.key)}" style="--idx-color:${escapeHtml(c.color)}">
          <div class="idx-top">
            <span class="idx-name">${escapeHtml(c.name)}</span>
            ${c.isLocalHighlight ? '<span class="idx-tag">青衣所在區</span>' : ''}
          </div>
          <div class="idx-mid">
            <span class="idx-num mono">${Number(c.index).toFixed(2)}</span>
            <span class="idx-chg ${wkCls} mono">週 ${wk > 0 ? '+' : ''}${wk.toFixed(2)}%</span>
          </div>
          <div class="idx-meta">按月 ${mo > 0 ? '+' : ''}${mo.toFixed(2)}% · ${escapeHtml(c.voteDate)}</div>
        </div>
      `;
    })
    .join('');

  grid.querySelectorAll('.idx-card').forEach((card) => {
    card.addEventListener('click', () => {
      const k = card.dataset.key;
      if (hiddenSeries.has(k)) hiddenSeries.delete(k);
      else hiddenSeries.add(k);
      renderIndexCards(dashboardData);
      renderChart(dashboardData);
    });
  });
}

function renderChart(data) {
  const container = document.getElementById('cclChart');
  if (!cclChart) {
    cclChart = echarts.init(container);
    window.addEventListener('resize', () => cclChart && cclChart.resize());
  }

  const allDates = data.indices.history.dates;
  const startIdx = getRangeSliceCount(allDates, activeRange);
  const dates = allDates.slice(startIdx);

  const selected = {};
  data.indices.cards.forEach((c) => {
    selected[c.short] = !hiddenSeries.has(c.key);
  });

  const series = data.indices.cards.map((c) => ({
    name: c.short,
    type: 'line',
    smooth: 0.18,
    showSymbol: false,
    lineStyle: { width: c.key === 'ccl' || c.key === 'ntw' ? 3 : 2 },
    itemStyle: { color: c.color },
    data: (data.indices.history.series[c.key] || []).slice(startIdx),
  }));

  cclChart.setOption(
    {
      tooltip: {
        trigger: 'axis',
        backgroundColor: 'rgba(24, 24, 27, 0.94)',
        borderColor: '#3F3F46',
        textStyle: { color: '#FAFAFA', fontSize: 12 },
      },
      legend: {
        type: 'scroll',
        top: 0,
        selected,
        textStyle: { fontSize: 12, color: '#3F3F46' },
      },
      grid: { left: 46, right: 20, top: 44, bottom: 32 },
      xAxis: {
        type: 'category',
        data: dates,
        axisLine: { lineStyle: { color: '#D4CEC2' } },
        axisLabel: { color: '#71717A', fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        scale: true,
        splitLine: { lineStyle: { color: '#EFECE6' } },
        axisLabel: { color: '#71717A', fontSize: 11 },
      },
      series,
    },
    true
  );
}

function getFilteredListings() {
  if (!dashboardData) return [];
  let list = dashboardData.listings.filter((x) => (x.areaSqft || 0) >= MIN_AREA_SQFT);

  if (filters.estates) {
    list = list.filter((x) => filters.estates.has(x.estate));
  }
  if (filters.source !== 'all') {
    list = list.filter((x) => x.source === filters.source);
  }
  if (filters.auth !== 'all') {
    list = list.filter((x) => x.authenticity.verdict === filters.auth);
  }
  if (filters.price !== 'all') {
    list = list.filter((x) => x.priceZone.tier === filters.price);
  }
  if (filters.area !== 'all') {
    list = list.filter((x) => x.areaZone.tier === filters.area);
  }
  if (filters.psf !== 'all') {
    list = list.filter((x) => x.psfZone.tier === filters.psf);
  }
  if (filters.layout === 'helper') {
    list = list.filter((x) => x.layoutZone.hasHelperRoom);
  } else if (filters.layout === 'storeroom') {
    list = list.filter((x) => x.layoutZone.hasStoreRoom);
  } else if (filters.layout === 'ensuite') {
    list = list.filter((x) => x.layoutZone.hasEnsuite);
  } else if (filters.layout === '4plus') {
    list = list.filter((x) => (x.bedrooms || 0) >= 4);
  }

  if (filters.sort === 'score_desc') {
    list.sort((a, b) => b.authenticity.score - a.authenticity.score);
  } else if (filters.sort === 'price_asc') {
    list.sort((a, b) => (a.priceHkd || 1e12) - (b.priceHkd || 1e12));
  } else if (filters.sort === 'psf_asc') {
    list.sort((a, b) => (a.psf || 1e12) - (b.psf || 1e12));
  } else if (filters.sort === 'area_desc') {
    list.sort((a, b) => (b.areaSqft || 0) - (a.areaSqft || 0));
  } else {
    list.sort((a, b) => String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')));
  }

  return list;
}

function renderListings() {
  const track = document.getElementById('listingsTrack');
  const items = getFilteredListings();
  const totalQualified = dashboardData.listings.filter((x) => (x.areaSqft || 0) >= MIN_AREA_SQFT).length;
  const selectedText = filters.estates.size > 0 ? Array.from(filters.estates).join('、') : '未選任何屋苑';
  document.getElementById('filteredCountText').textContent =
    `已選屋苑（${selectedText}）：顯示 ${items.length} 個 600 呎+ 樓盤（全青衣 600 呎+ 共 ${totalQualified} 盤）`;

  if (!items.length) {
    track.innerHTML = filters.estates.size === 0
      ? `<div class="empty-state">尚未剔選任何屋苑，請在上方「屋苑剔選」勾選屋苑或點擊「預設：灝景灣 + 盈翠半島」。</div>`
      : `<div class="empty-state">目前篩選條件下沒有符合的 24 小時 600 呎+ 樓盤，請嘗試切換屋苑或放寬條件。</div>`;
    return;
  }

  track.innerHTML = items
    .map((item) => {
      const imgSrc = item.localPhoto
        ? `./${item.localPhoto}`
        : (IS_LOCAL && item.photoUrl ? `/api/img?url=${encodeURIComponent(item.photoUrl)}` : (item.photoUrl || ''));
      const fallbackSrc = item.fallbackPhotoUrl
        ? (IS_LOCAL ? `/api/img?url=${encodeURIComponent(item.fallbackPhotoUrl)}` : item.fallbackPhotoUrl)
        : '';
      const diffTxt =
        item.psfDiffPct != null
          ? `較基準 ${item.psfDiffPct > 0 ? '+' : ''}${item.psfDiffPct}%`
          : item.benchmarkSource;
      const fishingCls = item.authenticity.verdict === 'fishing' ? 'is-fishing' : '';

      const reasonsHtml = (item.authenticity.reasons || [])
        .map((r) => `<li class="${escapeHtml(r.type)}">${escapeHtml(r.text)}</li>`)
        .join('');

      return `
      <article class="listing-col ${fishingCls}">
        <div class="photo-wrap">
          ${
            imgSrc
              ? `<img src="${escapeHtml(imgSrc)}" data-fallback="${escapeHtml(fallbackSrc)}" referrerpolicy="no-referrer" loading="lazy" alt="${escapeHtml(item.title)}" onerror="if(this.dataset.fallback && !this.dataset.triedFallback){this.dataset.triedFallback='1';this.src=this.dataset.fallback;}else{this.parentElement.innerHTML='<div class=photo-placeholder>暫無實景相片</div>';}" />`
              : `<div class="photo-placeholder">暫無實景相片</div>`
          }
          <div class="badge-tl">
            <span class="src-badge s-${escapeHtml(item.source)}">${escapeHtml(item.sourceName)}</span>
            ${item.grade ? `<span class="time-badge">${escapeHtml(item.grade)}</span>` : ''}
          </div>
          <div class="badge-tr">
            <span class="verdict-badge ${escapeHtml(item.authenticity.verdict)}">
              ${escapeHtml(item.authenticity.label)} · ${item.authenticity.score}分
            </span>
          </div>
          <div class="badge-bl">
            <span class="time-badge">${escapeHtml(item.relTimeText || '24小時內')}更新</span>
            ${item.photoCount ? `<span class="time-badge">${item.photoCount} 張相</span>` : ''}
          </div>
        </div>

        <div class="col-body">
          <div class="estate-row">
            <span class="estate-name">${escapeHtml(item.estateRaw || item.estate)}</span>
            <span class="ref-code mono">${escapeHtml(item.refNo || item.propId)}</span>
          </div>
          <div class="unit-sub">${escapeHtml(item.unitDesc || '青衣區')}</div>
          <h3 class="listing-title" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</h3>

          <div class="zones-grid">
            <div class="zone-box" style="--z-color:${item.priceZone.color};--z-bg:${item.priceZone.bg};--z-border:${item.priceZone.border}">
              <div class="zone-kicker">
                <span>總價區間</span>
                ${item.isUnpaidHos ? '<span class="hos-tag">未補地價</span>' : ''}
              </div>
              <div class="zone-val mono">${escapeHtml(formatPriceWan(item.priceHkd))}</div>
              <div class="zone-sub">${escapeHtml(item.priceZone.label)}</div>
            </div>

            <div class="zone-box" style="--z-color:${item.areaZone.color};--z-bg:${item.areaZone.bg};--z-border:${item.areaZone.border}">
              <div class="zone-kicker"><span>實用呎數</span></div>
              <div class="zone-val mono">${item.areaSqft ? `${Math.round(item.areaSqft)} 呎` : '--'}</div>
              <div class="zone-sub">${escapeHtml(item.areaZone.label)}</div>
            </div>

            <div class="zone-box full-span" style="--z-color:${item.psfZone.color};--z-bg:${item.psfZone.bg};--z-border:${item.psfZone.border}">
              <div class="zone-kicker">
                <span>實用面積每呎價</span>
                <span>${escapeHtml(diffTxt)}</span>
              </div>
              <div class="zone-val mono">${escapeHtml(formatPsf(item.psf))}</div>
              <div class="zone-sub">${escapeHtml(item.psfZone.label)} · 基準 $${Number(item.benchmarkPsf || 0).toLocaleString('en-HK')}/呎</div>
            </div>

            <div class="zone-box full-span" style="--z-color:${item.layoutZone.color};--z-bg:${item.layoutZone.bg};--z-border:${item.layoutZone.border}">
              <div class="zone-kicker">
                <span>戶型與工人房配置</span>
                <span>${item.bedrooms}房${item.bathrooms ? ` · ${item.bathrooms}浴` : ''}</span>
              </div>
              <div class="zone-val">${escapeHtml(item.layoutZone.label)}</div>
              <div class="zone-sub">${escapeHtml(item.layoutZone.helperNote)}</div>
            </div>
          </div>

          <div class="auth-box">
            <div class="auth-box-head">
              <span>釣魚盤 / 真盤診斷</span>
              <span class="mono">${item.authenticity.score} / 100</span>
            </div>
            <ul class="auth-reasons">${reasonsHtml}</ul>
          </div>
        </div>

        <div class="col-footer">
          <span class="agency-text" title="${escapeHtml(item.agency)}">
            ${escapeHtml(item.agency || item.sourceName)}${item.licenseNo ? ` (${escapeHtml(item.licenseNo)})` : ''}
          </span>
          <a class="detail-link" href="${escapeHtml(item.detailUrl)}" target="_blank" rel="noopener noreferrer">
            查看原盤詳情 ↗
          </a>
        </div>
      </article>
      `;
    })
    .join('');
}

function renderBenchmarks(data) {
  const tbody = document.getElementById('benchmarksBody');
  tbody.innerHTML = (data.estateBenchmarks || [])
    .map(
      (b) => `
      <tr>
        <td><strong>${escapeHtml(b.estate)}</strong></td>
        <td>${b.isUnpaidHos ? '未補地價(公/居屋)' : '私樓 / 已補價'}</td>
        <td class="mono">$${Number(b.medianPsf).toLocaleString('en-HK')}/呎</td>
        <td>${b.sampleCount > 0 ? `${b.sampleCount} 盤 (${escapeHtml(b.source)})` : escapeHtml(b.source)}</td>
      </tr>
    `
    )
    .join('');
}

function syncPresetButtons(allEstates) {
  const defBtn = document.getElementById('presetDefaultEstates');
  const allBtn = document.getElementById('presetAllEstates');
  const isDefault =
    filters.estates.size === DEFAULT_ESTATES.length &&
    DEFAULT_ESTATES.every((e) => filters.estates.has(e));
  const isAll = allEstates.length > 0 && allEstates.every((e) => filters.estates.has(e));
  defBtn.classList.toggle('active', isDefault);
  allBtn.classList.toggle('active', isAll);
}

function renderEstateCheckboxes(data) {
  const box = document.getElementById('estateCheckboxes');
  const counts = {};
  data.listings
    .filter((x) => (x.areaSqft || 0) >= MIN_AREA_SQFT)
    .forEach((x) => {
      counts[x.estate] = (counts[x.estate] || 0) + 1;
    });

  const others = Object.keys(counts)
    .filter((e) => !DEFAULT_ESTATES.includes(e))
    .sort((a, b) => counts[b] - counts[a]);
  const ordered = [...DEFAULT_ESTATES, ...others];

  box.innerHTML = ordered
    .map((est) => {
      const checked = filters.estates.has(est);
      const cnt = counts[est] || 0;
      return `
        <label class="estate-check ${checked ? 'checked' : ''}">
          <input type="checkbox" value="${escapeHtml(est)}" ${checked ? 'checked' : ''} />
          <span>${escapeHtml(est)} (${cnt})</span>
        </label>
      `;
    })
    .join('');

  box.querySelectorAll('input[type="checkbox"]').forEach((cb) => {
    cb.addEventListener('change', () => {
      if (cb.checked) filters.estates.add(cb.value);
      else filters.estates.delete(cb.value);
      cb.closest('.estate-check').classList.toggle('checked', cb.checked);
      syncPresetButtons(ordered);
      renderListings();
    });
  });

  syncPresetButtons(ordered);
}

function setupInteractions() {
  document.getElementById('presetDefaultEstates').addEventListener('click', () => {
    filters.estates = new Set(DEFAULT_ESTATES);
    if (dashboardData) {
      renderEstateCheckboxes(dashboardData);
      renderListings();
    }
  });

  document.getElementById('presetAllEstates').addEventListener('click', () => {
    if (!dashboardData) return;
    const all = new Set(
      dashboardData.listings
        .filter((x) => (x.areaSqft || 0) >= MIN_AREA_SQFT)
        .map((x) => x.estate)
    );
    DEFAULT_ESTATES.forEach((e) => all.add(e));
    filters.estates = all;
    renderEstateCheckboxes(dashboardData);
    renderListings();
  });

  // Range tabs
  document.querySelectorAll('.range-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.range-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      activeRange = btn.dataset.range;
      if (dashboardData) renderChart(dashboardData);
    });
  });

  // Source pills
  document.querySelectorAll('#sourceFilters .pill-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#sourceFilters .pill-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      filters.source = btn.dataset.source;
      renderListings();
    });
  });

  // Auth pills
  document.querySelectorAll('#authFilters .pill-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#authFilters .pill-btn').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      filters.auth = btn.dataset.auth;
      renderListings();
    });
  });

  // Selects
  const bindSelect = (id, key) => {
    document.getElementById(id).addEventListener('change', (e) => {
      filters[key] = e.target.value;
      renderListings();
    });
  };
  bindSelect('priceFilter', 'price');
  bindSelect('areaFilter', 'area');
  bindSelect('psfFilter', 'psf');
  bindSelect('layoutFilter', 'layout');
  bindSelect('sortSelect', 'sort');

  // Horizontal scroll buttons & drag
  const track = document.getElementById('listingsTrack');
  document.getElementById('scrollLeftBtn').addEventListener('click', () => {
    track.scrollBy({ left: -720, behavior: 'smooth' });
  });
  document.getElementById('scrollRightBtn').addEventListener('click', () => {
    track.scrollBy({ left: 720, behavior: 'smooth' });
  });

  let isDown = false;
  let startX = 0;
  let scrollLeft = 0;
  track.addEventListener('mousedown', (e) => {
    if (e.target.closest('a, button')) return;
    isDown = true;
    startX = e.pageX - track.offsetLeft;
    scrollLeft = track.scrollLeft;
  });
  window.addEventListener('mouseup', () => {
    isDown = false;
  });
  track.addEventListener('mousemove', (e) => {
    if (!isDown) return;
    e.preventDefault();
    const x = e.pageX - track.offsetLeft;
    track.scrollLeft = scrollLeft - (x - startX) * 1.2;
  });

  // Refresh button (local POST /api/refresh vs static GitHub Pages reload + Actions trigger)
  const refreshBtn = document.getElementById('refreshBtn');
  const refreshLabel = document.getElementById('refreshBtnLabel');

  if (!IS_LOCAL) {
    refreshLabel.textContent = '重新載入數據';
    if (location.hostname.endsWith('.github.io')) {
      const owner = location.hostname.replace('.github.io', '');
      const repo = location.pathname.split('/').filter(Boolean)[0] || 'hk-property-tracker';
      const actionsLink = document.createElement('a');
      actionsLink.href = `https://github.com/${owner}/${repo}/actions/workflows/update-and-deploy.yml`;
      actionsLink.target = '_blank';
      actionsLink.rel = 'noopener noreferrer';
      actionsLink.className = 'btn-primary';
      actionsLink.style.textDecoration = 'none';
      actionsLink.style.background = '#0F766E';
      actionsLink.textContent = '手動觸發雲端更新 ↗';
      refreshBtn.parentElement.insertBefore(actionsLink, refreshBtn);
    }
  }

  refreshBtn.addEventListener('click', async () => {
    refreshBtn.disabled = true;
    refreshLabel.textContent = IS_LOCAL ? '正在更新中…' : '載入最新數據…';
    try {
      if (IS_LOCAL) {
        const resp = await fetch('/api/refresh', { method: 'POST' });
        const res = await resp.json();
        if (!res.ok) throw new Error(res.error || '更新失敗');
        dashboardData = res.data;
      } else {
        const resp = await fetch(`./data/dashboard-data.json?t=${Date.now()}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        dashboardData = await resp.json();
      }
      renderAll(dashboardData);
    } catch (err) {
      alert(`更新失敗：${err.message}`);
    } finally {
      refreshBtn.disabled = false;
      refreshLabel.textContent = IS_LOCAL ? '立即更新' : '重新載入數據';
    }
  });
}

function renderAll(data) {
  renderKpis(data);
  renderIndexCards(data);
  renderChart(data);
  renderEstateCheckboxes(data);
  renderListings();
  renderBenchmarks(data);
}

async function init() {
  setupInteractions();
  updateCountdown();
  setInterval(updateCountdown, 30_000);

  let resp = null;
  if (IS_LOCAL) {
    resp = await fetch('/api/data').catch(() => null);
  }
  if (!resp || !resp.ok) {
    resp = await fetch(`./data/dashboard-data.json?t=${Date.now()}`).catch(() => null);
  }
  if (!resp || !resp.ok) {
    document.getElementById('listingsTrack').innerHTML =
      '<div class="empty-state">尚未有緩存數據，請點擊右上角「立即更新」抓取最新資料。</div>';
    return;
  }
  dashboardData = await resp.json();
  renderAll(dashboardData);
}

init();
