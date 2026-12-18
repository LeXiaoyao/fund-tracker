(() => {
  const PAGE_SIZE = 30;
  const DRAFT_KEY = "fund_tracker_config_draft_v1";
  const GH_CREDS_KEY = "fund_tracker_gh_creds_v1";

  const state = {
    meta: {},
    allRecords: [],
    filteredRecords: [],
    page: 1,
    repoConfig: null,
    configDraft: null,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function badgeClass(change) {
    if (change === "新进") return "badge-new";
    if (change === "增持") return "badge-add";
    if (change === "减持" || change === "清仓/退出") return "badge-cut";
    return "badge-hold";
  }

  function formatShares(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "-";
    return Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  }

  async function loadData() {
    let holdingsData = null;
    let configData = null;

    if (window.location.protocol !== "file:") {
      try {
        const ts = Date.now();
        const [hResp, cResp] = await Promise.all([
          fetch(`./data/holdings.json?t=${ts}`),
          fetch(`./data/managers.json?t=${ts}`),
        ]);
        if (hResp.ok) holdingsData = await hResp.json();
        if (cResp.ok) configData = await cResp.json();
      } catch (err) {
        console.warn("Fetch data failed, falling back to bootstrap.js:", err);
      }
    }

    if (!holdingsData && window.__FUND_TRACKER_DATA__) {
      holdingsData = window.__FUND_TRACKER_DATA__;
    }
    if (!configData && window.__FUND_TRACKER_CONFIG__) {
      configData = window.__FUND_TRACKER_CONFIG__;
    }

    if (!holdingsData) {
      $("metaUpdated").textContent = "未能加载数据，请确认 docs/data/holdings.json 存在";
      return;
    }

    state.meta = holdingsData.meta || {};
    const priv = holdingsData.private_holdings || [];
    const pubChanges = holdingsData.public_changes || [];
    const pubHoldings = holdingsData.public_holdings || [];
    // 公募优先展示变动记录；若尚未生成变动则展示公募重仓
    const seen = new Set(pubChanges.map(r => [r.manager,r.fund_code,r.report_date,r.stock_code].join("|")));
    const pubDisplay = [...pubChanges,...pubHoldings.filter(r=>!seen.has([r.manager,r.fund_code,r.report_date,r.stock_code].join("|")))];
    state.allRecords = [...priv, ...pubDisplay];

    state.repoConfig = configData || { settings: {}, public_funds: [], private_funds: [] };
    const savedDraft = localStorage.getItem(DRAFT_KEY);
    if (savedDraft) {
      try {
        state.configDraft = JSON.parse(savedDraft);
      } catch {
        state.configDraft = structuredClone(state.repoConfig);
      }
    } else {
      state.configDraft = structuredClone(state.repoConfig);
    }

    initUI();
    if (location.hostname === "lexiaoyao.github.io") {
      try {
        const resp = await fetch("https://raw.githubusercontent.com/LeXiaoyao/fund-tracker/main/config/managers.json?t="+Date.now());
        if (resp.ok) {
          state.repoConfig = await resp.json();
          if (!localStorage.getItem(DRAFT_KEY)) {
            state.configDraft = structuredClone(state.repoConfig);
            renderConfigEditor();
          }
        }
      } catch { /* use packaged config */ }
    }
  }

  function initUI() {
    $("metaUpdated").textContent = `最近更新：${state.meta.updated_at || "未知"}`;
    populateFilterOptions();
    renderKpis();
    applyOverviewFilters();
    renderConsensus();
    initSingleManagerView();
    initStockXray();
    renderConfigEditor();
  }

  function populateFilterOptions() {
    const managers = [...new Set(state.allRecords.map((r) => r.manager).filter(Boolean))].sort((a, b) =>
      a.localeCompare(b, "zh-CN")
    );
    const years = [...new Set(state.allRecords.map((r) => (r.report_date || "").slice(0, 4)).filter(Boolean))].sort(
      (a, b) => b.localeCompare(a)
    );

    $("filterManager").innerHTML =
      '<option value="">全部基金经理 / 机构</option>' +
      managers.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");

    $("filterYear").innerHTML =
      '<option value="">全部年份</option>' +
      years.map((y) => `<option value="${escapeHtml(y)}">${escapeHtml(y)} 年</option>`).join("");

    $("singleManagerSelect").innerHTML = managers
      .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
      .join("");
  }

  function renderKpis() {
    const recs = state.allRecords;
    const uniqueMgrs = new Set(recs.map((r) => r.manager)).size;
    const uniqueStocks = new Set(recs.map((r) => r.stock_code)).size;
    const latestYear = (state.meta.latest_report_date || "2026").slice(0, 4);
    const latestYearRecs = recs.filter((r) => (r.report_date || "").startsWith(latestYear));
    const newCount = latestYearRecs.filter((r) => r.change === "新进").length;
    const addCount = latestYearRecs.filter((r) => r.change === "增持").length;
    const cutCount = latestYearRecs.filter((r) => r.change === "减持").length;

    const kpis = [
      { label: "有效持仓记录", value: recs.length.toLocaleString(), sub: `私募 ${state.meta.private_count || 0} / 公募 ${state.meta.public_count || 0}` },
      { label: "追踪经理 / 机构", value: uniqueMgrs, sub: `配置启用：公募 ${(state.configDraft?.public_funds || []).filter((x) => x.enabled !== false).length} · 私募 ${(state.configDraft?.private_funds || []).filter((x) => x.enabled !== false).length}` },
      { label: "覆盖股票", value: uniqueStocks, sub: `最新报告期：${state.meta.latest_report_date || "-"}` },
      { label: `${latestYear} 年新进 / 增持`, value: `${newCount} / ${addCount}`, sub: `同期减持 ${cutCount} 条` },
    ];

    $("kpiGrid").innerHTML = kpis
      .map(
        (k) => `
      <div class="kpi-card">
        <div class="kpi-label">${escapeHtml(k.label)}</div>
        <div class="kpi-value">${escapeHtml(k.value)}</div>
        <div class="kpi-sub">${escapeHtml(k.sub)}</div>
      </div>`
      )
      .join("");
  }

  function applyOverviewFilters() {
    const kw = $("filterSearch").value.trim().toLowerCase();
    const cat = $("filterCategory").value;
    const mgr = $("filterManager").value;
    const chg = $("filterChange").value;
    const yr = $("filterYear").value;
    const sortBy = $("filterSort").value;

    let rows = state.allRecords.filter((r) => {
      if (cat && r.fund_category !== cat) return false;
      if (mgr && r.manager !== mgr) return false;
      if (chg && r.change !== chg) return false;
      if (yr && !(r.report_date || "").startsWith(yr)) return false;
      if (kw) {
        const hay = `${r.stock_name} ${r.stock_code} ${r.manager} ${r.fund_name}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    if (sortBy === "date_desc") {
      rows.sort((a, b) => (b.report_date || "").localeCompare(a.report_date || "") || (b.shares || 0) - (a.shares || 0));
    } else if (sortBy === "shares_desc") {
      rows.sort((a, b) => (b.shares || 0) - (a.shares || 0));
    } else if (sortBy === "manager_asc") {
      rows.sort((a, b) => (a.manager || "").localeCompare(b.manager || "", "zh-CN") || (b.report_date || "").localeCompare(a.report_date || ""));
    }

    state.filteredRecords = rows;
    state.page = 1;
    renderOverviewTable();
  }

  function renderOverviewTable() {
    const total = state.filteredRecords.length;
    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    state.page = Math.min(Math.max(1, state.page), totalPages);

    const start = (state.page - 1) * PAGE_SIZE;
    const slice = state.filteredRecords.slice(start, start + PAGE_SIZE);

    $("pageInfo").textContent = `共 ${total.toLocaleString()} 条匹配记录`;
    $("pageNum").textContent = `${state.page} / ${totalPages}`;
    $("btnPrevPage").disabled = state.page <= 1;
    $("btnNextPage").disabled = state.page >= totalPages;

    if (slice.length === 0) {
      $("overviewTbody").innerHTML = '<tr><td colspan="9" style="text-align:center;color:var(--muted);padding:24px;">无匹配记录</td></tr>';
      return;
    }

    $("overviewTbody").innerHTML = slice
      .map(
        (r) => `
      <tr>
        <td>${escapeHtml(r.report_date || "-")}</td>
        <td><span class="badge ${r.fund_category === "公募基金" ? "badge-pub" : "badge-priv"}">${escapeHtml(r.fund_category)}</span></td>
        <td><strong>${escapeHtml(r.manager)}</strong></td>
        <td><a class="code-link" data-jump-stock="${escapeHtml(r.stock_code)}">${escapeHtml(r.stock_code)}</a></td>
        <td>${escapeHtml(r.stock_name)}</td>
        <td class="num">${formatShares(r.shares)}</td>
        <td class="num">${escapeHtml(r.ratio || "-")}</td>
        <td><span class="badge ${badgeClass(r.change)}">${escapeHtml(r.change || "-")}</span></td>
        <td class="truncate" title="${escapeHtml(r.fund_name)}">${escapeHtml(r.fund_name)}</td>
      </tr>`
      )
      .join("");
  }

  function exportFilteredCsv() {
    if (!state.filteredRecords.length) {
      showToast("当前没有可导出的记录");
      return;
    }
    const headers = ["报告期", "资金类型", "基金经理", "股票代码", "股票名称", "持股数(万股)", "占比", "变动", "产品名称"];
    const lines = [headers.join(",")];
    for (const r of state.filteredRecords) {
      const vals = [
        r.report_date || "",
        r.fund_category || "",
        r.manager || "",
        `\t${r.stock_code || ""}`,
        r.stock_name || "",
        r.shares ?? "",
        r.ratio || "",
        r.change || "",
        r.fund_name || "",
      ].map((v) => `"${String(v).replace(/"/g, '""')}"`);
      lines.push(vals.join(","));
    }
    const blob = new Blob(["\ufeff" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `fund_holdings_export_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    showToast(`已导出 ${state.filteredRecords.length} 条记录`);
  }

  // Tab 2: 大佬共识与分歧
  function renderConsensus() {
    const range = $("consensusRange").value;
    const rows = state.allRecords.filter((r) => {
      if (range === "2026") return (r.report_date || "") >= "2026-01-01";
      if (range === "2025") return (r.report_date || "") >= "2025-01-01";
      return true;
    });

    const grouped = new Map();
    for (const r of rows) {
      if (!r.stock_code) continue;
      if (!grouped.has(r.stock_code)) {
        grouped.set(r.stock_code, {
          code: r.stock_code,
          name: r.stock_name,
          managers: new Set(),
          changes: new Set(),
          latestDate: r.report_date || "",
          count: 0,
        });
      }
      const g = grouped.get(r.stock_code);
      if (g.name === g.code && r.stock_name && r.stock_name !== r.stock_code) g.name = r.stock_name;
      g.managers.add(r.manager);
      if (r.change) g.changes.add(r.change);
      if ((r.report_date || "") > g.latestDate) g.latestDate = r.report_date;
      g.count += 1;
    }

    const list = [...grouped.values()]
      .filter((g) => g.managers.size >= 2)
      .sort((a, b) => b.managers.size - a.managers.size || b.latestDate.localeCompare(a.latestDate) || b.count - a.count);

    if (!list.length) {
      $("consensusTbody").innerHTML = '<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:24px;">该时间窗口内暂无多位经理重叠持仓</td></tr>';
      return;
    }

    $("consensusTbody").innerHTML = list
      .map((g) => {
        const hasBuy = g.changes.has("新进") || g.changes.has("增持");
        const hasSell = g.changes.has("减持") || g.changes.has("清仓/退出");
        let signal = '<span class="badge badge-hold">共同守仓</span>';
        if (hasBuy && hasSell) signal = '<span class="badge badge-diverge">买卖分歧</span>';
        else if (hasBuy) signal = '<span class="badge badge-add">共振看多</span>';
        else if (hasSell) signal = '<span class="badge badge-cut">共振减仓</span>';

        return `
        <tr>
          <td><a class="code-link" data-jump-stock="${escapeHtml(g.code)}">${escapeHtml(g.code)}</a></td>
          <td><strong>${escapeHtml(g.name)}</strong></td>
          <td class="num"><strong>${g.managers.size}</strong></td>
          <td>${signal}</td>
          <td>${escapeHtml([...g.managers].join("、"))}</td>
          <td>${escapeHtml([...g.changes].join(" / "))}</td>
          <td>${escapeHtml(g.latestDate)}</td>
        </tr>`;
      })
      .join("");
  }

  // Tab 3: 单经理深度视图
  function initSingleManagerView() {
    const sel = $("singleManagerSelect");
    if (sel.options.length > 0) {
      // 默认优先展示冯柳或第一项
      const preferred = [...sel.options].find((o) => o.value === "冯柳");
      if (preferred) sel.value = "冯柳";
      renderSingleManager();
    }
  }

  function renderSingleManager() {
    const mgr = $("singleManagerSelect").value;
    const rows = state.allRecords
      .filter((r) => r.manager === mgr)
      .sort((a, b) => (b.report_date || "").localeCompare(a.report_date || "") || (b.shares || 0) - (a.shares || 0));

    const uniqueStocks = new Set(rows.map((r) => r.stock_code)).size;
    const uniqueFunds = new Set(rows.map((r) => r.fund_name)).size;
    const latestDate = rows[0]?.report_date || "-";

    $("managerSummary").innerHTML = `
      <div class="kpi-card"><div class="kpi-label">有效披露记录</div><div class="kpi-value">${rows.length}</div></div>
      <div class="kpi-card"><div class="kpi-label">涉及股票数</div><div class="kpi-value">${uniqueStocks}</div></div>
      <div class="kpi-card"><div class="kpi-label">涉及产品数</div><div class="kpi-value">${uniqueFunds}</div></div>
      <div class="kpi-card"><div class="kpi-label">最新披露日</div><div class="kpi-value" style="font-size:20px;">${escapeHtml(latestDate)}</div></div>
    `;

    const actions = [
      { key: "新进", color: "#2563eb" },
      { key: "增持", color: "#dc2626" },
      { key: "未变", color: "#64748b" },
      { key: "减持", color: "#059669" },
    ];
    const total = Math.max(1, rows.length);
    $("managerActionBars").innerHTML = actions
      .map((a) => {
        const cnt = rows.filter((r) => r.change === a.key).length;
        const pct = Math.round((cnt / total) * 100);
        return `
        <div class="bar-row">
          <div class="bar-label">${a.key}</div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%;background:${a.color};"></div></div>
          <div class="bar-val">${cnt} (${pct}%)</div>
        </div>`;
      })
      .join("");

    $("managerTbody").innerHTML = rows
      .slice(0, 150)
      .map(
        (r) => `
      <tr>
        <td>${escapeHtml(r.report_date)}</td>
        <td><a class="code-link" data-jump-stock="${escapeHtml(r.stock_code)}">${escapeHtml(r.stock_code)}</a></td>
        <td>${escapeHtml(r.stock_name)}</td>
        <td class="num">${formatShares(r.shares)}</td>
        <td class="num">${escapeHtml(r.ratio || "-")}</td>
        <td><span class="badge ${badgeClass(r.change)}">${escapeHtml(r.change)}</span></td>
        <td class="truncate" title="${escapeHtml(r.fund_name)}">${escapeHtml(r.fund_name)}</td>
      </tr>`
      )
      .join("");
  }

  // Tab 4: 单股票穿透反查
  function initStockXray() {
    const counts = new Map();
    for (const r of state.allRecords) {
      if (!r.stock_code) continue;
      if (!counts.has(r.stock_code)) {
        counts.set(r.stock_code, { code: r.stock_code, name: r.stock_name, mgrs: new Set(), n: 0 });
      }
      const item = counts.get(r.stock_code);
      if (item.name === item.code && r.stock_name !== r.stock_code) item.name = r.stock_name;
      item.mgrs.add(r.manager);
      item.n += 1;
    }
    const hot = [...counts.values()]
      .sort((a, b) => b.mgrs.size - a.mgrs.size || b.n - a.n)
      .slice(0, 8);

    $("hotStockChips").innerHTML =
      '<span style="font-size:12px;color:var(--muted);align-self:center;">热门标的速查：</span>' +
      hot
        .map(
          (h) =>
            `<button class="chip" data-hot-code="${escapeHtml(h.code)}">${escapeHtml(h.code)} ${escapeHtml(
              h.name !== h.code ? h.name : ""
            )} (${h.mgrs.size}位)</button>`
        )
        .join("");

    if (hot.length > 0) {
      $("stockSearchInput").value = hot[0].code;
      runStockXray();
    }
  }

  function runStockXray() {
    const q = $("stockSearchInput").value.trim().toLowerCase();
    if (!q) return;
    const rows = state.allRecords
      .filter((r) => (r.stock_code || "").toLowerCase().includes(q) || (r.stock_name || "").toLowerCase().includes(q))
      .sort((a, b) => (b.report_date || "").localeCompare(a.report_date || ""));

    const mgrs = [...new Set(rows.map((r) => r.manager))];
    $("stockResultSummary").textContent = rows.length
      ? `找到 ${rows.length} 条记录，涉及 ${mgrs.length} 位经理/机构：${mgrs.join("、")}`
      : `未找到匹配 “${q}” 的持仓记录`;

    $("stockTbody").innerHTML = rows.length
      ? rows
          .map(
            (r) => `
          <tr>
            <td>${escapeHtml(r.report_date)}</td>
            <td><span class="badge ${r.fund_category === "公募基金" ? "badge-pub" : "badge-priv"}">${escapeHtml(r.fund_category)}</span></td>
            <td><strong>${escapeHtml(r.manager)}</strong></td>
            <td class="num">${formatShares(r.shares)}</td>
            <td class="num">${escapeHtml(r.ratio || "-")}</td>
            <td><span class="badge ${badgeClass(r.change)}">${escapeHtml(r.change)}</span></td>
            <td class="truncate" title="${escapeHtml(r.fund_name)}">${escapeHtml(r.fund_name)}</td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:24px;">无匹配数据</td></tr>';
  }

  // Tab 5: 基金经理配置中心
  function saveDraftLocal() {
    if (!localStorage.getItem(DRAFT_KEY)) localStorage.setItem(DRAFT_KEY + "_base",JSON.stringify(state.repoConfig));
    localStorage.setItem(DRAFT_KEY, JSON.stringify(state.configDraft));
    renderKpis();
  }

  function syncSettingsFromInputs() {
    const s = state.configDraft.settings || (state.configDraft.settings = {});
    s.hold_years = $("cfgHoldYears")
      .value.split(/[,，\s]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    s.compare_s1 = $("cfgS1").value.trim() || "2026Q1";
    s.compare_s2 = $("cfgS2").value.trim() || "2026Q2";
    s.top_n = Math.max(1, parseInt($("cfgTopN").value, 10) || 10);
    s.max_pages = Math.max(1, parseInt($("cfgMaxPages").value, 10) || 1);
    saveDraftLocal();
  }

  function renderConfigEditor() {
    const cfg = state.configDraft || { settings: {}, public_funds: [], private_funds: [] };
    const s = cfg.settings || {};

    $("cfgHoldYears").value = (s.hold_years || ["2026", "2025"]).join(", ");
    $("cfgS1").value = s.compare_s1 || "2026Q1";
    $("cfgS2").value = s.compare_s2 || "2026Q2";
    $("cfgTopN").value = s.top_n ?? 10;
    $("cfgMaxPages").value = s.max_pages ?? 1;

    // 读取本地保存的 GitHub 凭据
    const creds = JSON.parse(localStorage.getItem(GH_CREDS_KEY) || "{}");
    const owner = creds.owner || s.github_owner || "LeXiaoyao";
    const repo = creds.repo || s.github_repo || "fund-tracker";
    const branch = creds.branch || s.github_branch || "main";
    $("ghOwner").value = owner;
    $("ghRepo").value = repo;
    $("ghBranch").value = branch;
    if (creds.token) localStorage.removeItem(GH_CREDS_KEY);
    $("btnOpenGhEdit").href = `https://github.com/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/edit/${encodeURIComponent(branch)}/config/managers.json`;

    const pubList = cfg.public_funds || [];
    $("pubCfgCount").textContent = pubList.length;
    $("pubConfigTbody").innerHTML = pubList
      .map(
        (item, idx) => `
      <tr>
        <td><input type="checkbox" data-toggle-pub="${idx}" ${item.enabled !== false ? "checked" : ""} /></td>
        <td><strong>${escapeHtml(item.manager)}</strong></td>
        <td style="font-family:monospace;">${escapeHtml((item.codes || []).join(", "))}</td>
        <td><button class="btn btn-danger btn-sm" data-del-pub="${idx}">删除</button></td>
      </tr>`
      )
      .join("");

    const privList = cfg.private_funds || [];
    $("privCfgCount").textContent = privList.length;
    $("privConfigTbody").innerHTML = privList
      .map(
        (item, idx) => `
      <tr>
        <td><input type="checkbox" data-toggle-priv="${idx}" ${item.enabled !== false ? "checked" : ""} /></td>
        <td><strong>${escapeHtml(item.manager)}</strong></td>
        <td><span class="badge badge-hold">${escapeHtml(item.type)}</span></td>
        <td class="truncate" title="${escapeHtml((item.codes || []).join(", "))}">${escapeHtml((item.codes || []).join(", "))}</td>
        <td><button class="btn btn-danger btn-sm" data-del-priv="${idx}">删除</button></td>
      </tr>`
      )
      .join("");
  }

  async function pushConfigToGitHub() {
    syncSettingsFromInputs();
    const owner = $("ghOwner").value.trim();
    const repo = $("ghRepo").value.trim();
    const branch = $("ghBranch").value.trim() || "main";
    const token = $("ghToken").value.trim();
    if (!owner || !repo || !token) {
      showToast("请先填写 GitHub 用户名、仓库名和 Personal Access Token");
      return;
    }

    localStorage.setItem(GH_CREDS_KEY, JSON.stringify({ owner, repo, branch }));
    const headers = {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
    };

    try {
      showToast("正在提交 config/managers.json 到 GitHub...");
      const fileUrl = `https://api.github.com/repos/${owner}/${repo}/contents/config/managers.json?ref=${branch}`;
      const getResp = await fetch(fileUrl, { headers });
      if (!getResp.ok) throw new Error("读取仓库失败，请检查 Token 和仓库权限");
      const {sha,content} = await getResp.json();
      const remote = JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(content), c=>c.charCodeAt(0))));
      const base = JSON.parse(localStorage.getItem(DRAFT_KEY + "_base") || "null") || state.repoConfig;
      if (JSON.stringify(remote) !== JSON.stringify(base)) {
        state.repoConfig = remote;
        showToast("远端已有新配置，请先复制草稿，再还原为仓库配置后重新修改");
        return;
      }
      const jsonStr = JSON.stringify(state.configDraft, null, 2);
      const b64 = btoa(unescape(encodeURIComponent(jsonStr)));
      const putResp = await fetch(`https://api.github.com/repos/${owner}/${repo}/contents/config/managers.json`, {
        method: "PUT",
        headers,
        body: JSON.stringify({
          message: "chore(config): update managers.json via web UI",
          content: b64,
          branch,
          ...(sha ? { sha } : {}),
        }),
      });
      if (!putResp.ok) {
        const err = await putResp.text();
        throw new Error(`更新配置失败 (${putResp.status}): ${err}`);
      }

      state.repoConfig = JSON.parse(jsonStr);
      if (JSON.stringify(state.configDraft) === JSON.stringify(state.repoConfig)) localStorage.removeItem(DRAFT_KEY);
      localStorage.removeItem(DRAFT_KEY + "_base");
      $("ghToken").value = "";
      showToast("配置已提交，下次定时同步后更新持仓");
    } catch (e) {
      console.error(e);
      showToast(e.message || "提交 GitHub 失败，请检查 Token 权限");
    }
  }

  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  }

  // Event bindings
  document.addEventListener("click", (e) => {
    const tabBtn = e.target.closest(".tab-btn");
    if (tabBtn) {
      switchTab(tabBtn.dataset.tab);
      return;
    }

    const jumpStock = e.target.closest("[data-jump-stock]");
    if (jumpStock) {
      $("stockSearchInput").value = jumpStock.dataset.jumpStock;
      switchTab("stock");
      runStockXray();
      return;
    }

    const hotChip = e.target.closest("[data-hot-code]");
    if (hotChip) {
      $("stockSearchInput").value = hotChip.dataset.hotCode;
      runStockXray();
      return;
    }

    const delPub = e.target.closest("[data-del-pub]");
    if (delPub) {
      state.configDraft.public_funds.splice(Number(delPub.dataset.delPub), 1);
      saveDraftLocal();
      renderConfigEditor();
      showToast("已删除公募经理（保存在本地草稿）");
      return;
    }

    const delPriv = e.target.closest("[data-del-priv]");
    if (delPriv) {
      state.configDraft.private_funds.splice(Number(delPriv.dataset.delPriv), 1);
      saveDraftLocal();
      renderConfigEditor();
      showToast("已删除私募/牛散（保存在本地草稿）");
      return;
    }
  });

  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-toggle-pub]")) {
      state.configDraft.public_funds[Number(e.target.dataset.togglePub)].enabled = e.target.checked;
      saveDraftLocal();
    } else if (e.target.matches("[data-toggle-priv]")) {
      state.configDraft.private_funds[Number(e.target.dataset.togglePriv)].enabled = e.target.checked;
      saveDraftLocal();
    } else if (["cfgHoldYears", "cfgS1", "cfgS2", "cfgTopN", "cfgMaxPages"].includes(e.target.id)) {
      syncSettingsFromInputs();
    }
  });

  ["filterSearch", "filterCategory", "filterManager", "filterChange", "filterYear", "filterSort"].forEach((id) => {
    $(id).addEventListener(id === "filterSearch" ? "input" : "change", applyOverviewFilters);
  });

  $("btnResetFilters").addEventListener("click", () => {
    $("filterSearch").value = "";
    $("filterCategory").value = "";
    $("filterManager").value = "";
    $("filterChange").value = "";
    $("filterYear").value = "";
    $("filterSort").value = "date_desc";
    applyOverviewFilters();
  });

  $("btnPrevPage").addEventListener("click", () => {
    state.page -= 1;
    renderOverviewTable();
  });
  $("btnNextPage").addEventListener("click", () => {
    state.page += 1;
    renderOverviewTable();
  });
  $("btnExportCsv").addEventListener("click", exportFilteredCsv);
  $("consensusRange").addEventListener("change", renderConsensus);
  $("singleManagerSelect").addEventListener("change", renderSingleManager);
  $("btnStockSearch").addEventListener("click", runStockXray);
  $("stockSearchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") runStockXray();
  });

  $("btnAddPub").addEventListener("click", () => {
    const manager = $("newPubManager").value.trim();
    const codes = $("newPubCodes")
      .value.split(/[,，\s]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    if (!manager || !codes.length) {
      showToast("请填写公募经理姓名和至少一个基金代码");
      return;
    }
    state.configDraft.public_funds.unshift({ manager, codes, enabled: true, note: "" });
    $("newPubManager").value = "";
    $("newPubCodes").value = "";
    saveDraftLocal();
    renderConfigEditor();
    showToast(`已添加公募经理：${manager}`);
  });

  $("btnAddPriv").addEventListener("click", () => {
    const manager = $("newPrivManager").value.trim();
    const type = $("newPrivType").value;
    const codes = $("newPrivCodes")
      .value.split(/[,，\s]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    const fundsInput = $("newPrivFunds")
      .value.split(/[,，]+/)
      .map((x) => x.trim())
      .filter(Boolean);
    if (!manager || !codes.length) {
      showToast("请填写私募/牛散名称和代码/关键词");
      return;
    }
    const funds = fundsInput.length ? fundsInput : [manager];
    state.configDraft.private_funds.unshift({ manager, type, codes, funds, enabled: true });
    $("newPrivManager").value = "";
    $("newPrivCodes").value = "";
    $("newPrivFunds").value = "";
    saveDraftLocal();
    renderConfigEditor();
    showToast(`已添加私募/牛散：${manager}`);
  });

  $("btnResetConfig").addEventListener("click", () => {
    localStorage.removeItem(DRAFT_KEY);
    state.configDraft = structuredClone(state.repoConfig);
    renderConfigEditor();
    showToast("已还原为仓库默认配置");
  });

  $("btnCopyConfig").addEventListener("click", async () => {
    syncSettingsFromInputs();
    const jsonStr = JSON.stringify(state.configDraft, null, 2);
    await navigator.clipboard.writeText(jsonStr);
    showToast("已复制 managers.json 到剪贴板");
  });

  $("btnDownloadConfig").addEventListener("click", () => {
    syncSettingsFromInputs();
    const blob = new Blob([JSON.stringify(state.configDraft, null, 2)], { type: "application/json;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "managers.json";
    a.click();
    URL.revokeObjectURL(url);
    showToast("已下载 managers.json");
  });

  $("btnSaveGhCreds").addEventListener("click", () => {
    const owner = $("ghOwner").value.trim();
    const repo = $("ghRepo").value.trim();
    const branch = $("ghBranch").value.trim() || "main";
    const token = $("ghToken").value.trim();
    localStorage.setItem(GH_CREDS_KEY, JSON.stringify({ owner, repo, branch }));
    $("btnOpenGhEdit").href = `https://github.com/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/edit/${encodeURIComponent(branch)}/config/managers.json`;
    showToast("仓库地址 已保存到当前浏览器本地");
  });

  $("btnPushConfigToGh").addEventListener("click", pushConfigToGitHub);

  loadData();
})();
