// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
const state = {
  seasons: [],
  currentYear: null,
  currentTab: "results",
  teams: [],
  grounds: [],
  groundsEditMode: false,
  divisionFilter: "",
  groundFilter: "",
  clubFilter: "",
  teamFilter: "",
  searchFilter: "",
  saving: false,
  isDirty: false,
  importResult: null,
  historyOpen: false,
  snapshots: [],
  compareSnap: null,   // {id, teams} of snapshot being compared
  sortCol: "division",
  sortDir: 1,          // 1 = asc, -1 = desc
  diagStatus: "idle",  // idle | running | done | interrupted
  diagMode: "incremental",    // skip | incremental
  solveLog: "",        // preserved across tab re-renders
  solveStatus: "",     // preserved across tab re-renders
  runUntilOptimal: JSON.parse(localStorage.getItem("runUntilOptimal") ?? "true"),
  timeLimit: parseInt(localStorage.getItem("timeLimit") ?? "1800"),
  consecBuffer: parseInt(localStorage.getItem("consecBuffer") ?? "4"),
  minGap: parseInt(localStorage.getItem("minGap") ?? "3"),
  weightConsecutive: parseInt(localStorage.getItem("weightConsecutive") ?? "10"),
};

// ---------------------------------------------------------------------------
// Role-based access
// ---------------------------------------------------------------------------
function getRole() {
  try { return JSON.parse(localStorage.getItem("cca_user") || "{}").role || "reader"; } catch { return "reader"; }
}

const TAB_ROLES = {
  setup:       ["admin"],
  edit:        ["admin", "constraint_editor"],
  validate:    ["admin", "constraint_editor"],
  solve:       ["admin"],
  diagnose:    ["admin"],
  results:     ["admin", "constraint_editor", "reader"],
  quality:     ["admin", "constraint_editor", "reader"],
  constraints: ["admin", "constraint_editor", "reader"],
  settings:    ["admin"],
};

function allowedTabs() {
  const role = getRole();
  return Object.entries(TAB_ROLES).filter(([, roles]) => roles.includes(role)).map(([t]) => t);
}

// ---------------------------------------------------------------------------
// API helpers
// ---------------------------------------------------------------------------
async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body && !(body instanceof FormData)) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  } else if (body instanceof FormData) {
    opts.body = body;
  }
  const res = await fetch("/api" + path, opts);
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || res.statusText);
  }
  if (res.status === 204) return null;
  return res.json();
}

// ---------------------------------------------------------------------------
// Sidebar
// ---------------------------------------------------------------------------
function openSidebar() {
  document.getElementById("app-sidebar").style.transform = "translateX(0)";
  document.getElementById("sidebar-backdrop").style.display = "block";
}
function closeSidebar() {
  document.getElementById("app-sidebar").style.transform = "translateX(-100%)";
  document.getElementById("sidebar-backdrop").style.display = "none";
}

// ---------------------------------------------------------------------------
// Seasons
// ---------------------------------------------------------------------------
async function loadSeasons() {
  state.seasons = await api("GET", "/seasons");
  renderSidebar();
}

function renderSidebar() {
  const el = document.getElementById("season-list");
  el.innerHTML = state.seasons.map(s => `
    <div class="season-item ${s.year === state.currentYear ? "active" : ""}"
         onclick="selectSeason(${s.year})">
      ${s.year}
    </div>
  `).join("");
}

async function selectSeason(year) {
  if (year !== state.currentYear && !confirmLeaveIfDirty()) return;
  closeSidebar();
  localStorage.setItem("selectedYear", year);
  state.currentYear = year;
  state.isDirty = false;
  const savedTab = localStorage.getItem("currentTab");
  const tabs = allowedTabs();
  state.currentTab = (savedTab && tabs.includes(savedTab)) ? savedTab : (tabs[0] || "results");
  state.teams = [];
  state.grounds = [];
  state.importResult = null;
  state.divisionFilter = "";
  state.groundFilter = "";
  state.clubFilter = "";
  state.teamFilter = "";
  state.searchFilter = "";
  state.solveLog = "";
  state.solveStatus = "";
  renderSidebar();
  await loadTeams();
  await loadGrounds();
  renderMain();
}

function openNewSeasonModal() {
  document.getElementById("new-season-modal").style.display = "flex";
}
function closeNewSeasonModal() {
  document.getElementById("new-season-modal").style.display = "none";
}

function dateToSlash(val) { return val.replace(/-/g, "/"); }

async function createSeason() {
  const body = {
    year: parseInt(document.getElementById("ns-year").value),
    start_date: dateToSlash(document.getElementById("ns-start").value),
    end_date: dateToSlash(document.getElementById("ns-end").value),
    first_cut: dateToSlash(document.getElementById("ns-cut1").value),
    second_cut: dateToSlash(document.getElementById("ns-cut2").value),
    play_cricket_url: document.getElementById("ns-url").value.trim(),
  };
  try {
    await api("POST", "/seasons", body);
    closeNewSeasonModal();
    await loadSeasons();
    selectSeason(body.year);
  } catch (e) {
    alert("Error: " + e.message);
  }
}

// ---------------------------------------------------------------------------
// Season data
// ---------------------------------------------------------------------------
function divisionSortKey(name) {
  const n = (name || "").toLowerCase();
  // Category: Premier/Onyx → Senior → Junior → unknown
  let cat = 9;
  if (n.includes("premier") || n.includes("onyx")) cat = 0;
  else if (n.includes("senior")) cat = 1;
  else if (n.includes("junior")) cat = 2;
  // Division number
  const numM = n.match(/\b(\d+)\b/);
  const num = numM ? parseInt(numM[1]) : 99;
  // Sub-division for Juniors: North < South < West < other
  let sub = 9;
  if (n.includes("north")) sub = 0;
  else if (n.includes("south")) sub = 1;
  else if (n.includes("west")) sub = 2;
  return [cat, num, sub, name];
}

function sortTeams(teams, col = "division", dir = 1) {
  return [...teams].sort((a, b) => {
    if (col === "division") {
      const ka = divisionSortKey(a.division);
      const kb = divisionSortKey(b.division);
      for (let i = 0; i < ka.length; i++) {
        if (ka[i] < kb[i]) return -dir;
        if (ka[i] > kb[i]) return dir;
      }
      return 0;
    }
    const va = (a[col] || "").toLowerCase();
    const vb = (b[col] || "").toLowerCase();
    if (va < vb) return -dir;
    if (va > vb) return dir;
    return 0;
  });
}

function sortGrid(col) {
  if (state.sortCol === col) {
    state.sortDir = -state.sortDir;
  } else {
    state.sortCol = col;
    state.sortDir = 1;
  }
  state.teams = sortTeams(state.teams, state.sortCol, state.sortDir);
  renderTab();
}

async function loadTeams() {
  if (!state.currentYear) return;
  try {
    const raw = await api("GET", `/seasons/${state.currentYear}/teams`);
    state.teams = sortTeams(raw, state.sortCol, state.sortDir);
  } catch (e) {
    state.teams = [];
  }
}

async function loadGrounds() {
  if (!state.currentYear) return;
  try {
    state.grounds = await api("GET", `/seasons/${state.currentYear}/grounds`);
  } catch (e) {
    state.grounds = [];
  }
}


function getDates() {
  if (!state.teams.length) return [];
  return Object.keys(state.teams[0].constraints || {});
}

function getDivisions() {
  // Preserve order from already-sorted state.teams
  return [...new Set(state.teams.map(t => t.division))].filter(Boolean);
}

// ---------------------------------------------------------------------------
// Main render
// ---------------------------------------------------------------------------
function renderMain() {
  if (!state.currentYear) {
    document.getElementById("main-content").innerHTML =
      '<div class="empty-state">Select or create a season to get started.</div>';
    return;
  }
  const season = state.seasons.find(s => s.year === state.currentYear) || {};
  const tabs = allowedTabs();
  if (!tabs.includes(state.currentTab)) state.currentTab = tabs[0] || "results";
  document.getElementById("main-content").innerHTML = `
    <div>
      <div style="display:flex;align-items:center;gap:12px;margin-bottom:16px">
        <button onclick="openSidebar()" title="Switch season" style="background:none;border:none;cursor:pointer;font-size:20px;color:#6c757d;padding:0;line-height:1" aria-label="Open sidebar">☰</button>
        <h2 style="font-size:18px;font-weight:700">${state.currentYear} Season</h2>
      </div>
      <div class="tabs">
        ${tabs.map(t => `
          <div class="tab ${state.currentTab === t ? "active" : ""}" data-tab="${t}" onclick="switchTab('${t}')">${t === "edit" ? "Edit Constraints" : t === "diagnose" ? "Diagnose" : capitalize(t)}</div>
        `).join("")}
      </div>
      <div id="tab-content"></div>
    </div>
  `;
  renderTab();
  if (state.currentTab === "solve") restoreSolveLog();
  if (state.currentTab === "diagnose") loadDiagnosticState();
}

function switchTab(tab) {
  if (tab !== state.currentTab && !confirmLeaveIfDirty()) return;
  state.currentTab = tab;
  localStorage.setItem("currentTab", tab);
  document.querySelectorAll(".tab[data-tab]").forEach(el => {
    el.classList.toggle("active", el.dataset.tab === tab);
  });
  renderTab();
  if (tab === "solve") restoreSolveLog();
  if (tab === "diagnose") loadDiagnosticState();
}

async function restoreSolveLog() {
  if (state.solveLog) return; // already have log in memory
  try {
    const st = await api("GET", `/seasons/${state.currentYear}/solve/status`);
    if (!st || st.status === "idle" || !st.logs?.length) return;

    state.solveLog = st.logs.join("\n");
    const logBox = document.getElementById("log-box");
    if (logBox) { logBox.textContent = state.solveLog; logBox.scrollTop = logBox.scrollHeight; }

    if (st.status === "running") {
      state.solving = true;
      state.solveStatus = '<span class="badge badge-yellow">Running…</span>';
      const statusEl = document.getElementById("solve-status");
      if (statusEl) statusEl.innerHTML = state.solveStatus;

      // Reattach live stream — the server replays all buffered logs then continues
      const streamUrl = `/api/seasons/${state.currentYear}/solve/stream`;
      if (solveEventSource) solveEventSource.close();
      solveEventSource = new EventSource(streamUrl);
      if (qualityPollTimer) clearInterval(qualityPollTimer);
      qualityPollTimer = setInterval(() => loadQuality(true), 10000);

      // Skip lines we already showed (server sends from index 0)
      let skipLines = st.logs.length;
      solveEventSource.onmessage = (e) => {
        if (skipLines > 0) { skipLines--; return; }
        const line = e.data;
        if (line.startsWith("__DONE__")) {
          const stopped = line.includes("exit=-");
          const success = line.includes("exit=0");
          state.solveStatus = stopped
            ? '<span class="badge badge-yellow">Stopped</span>'
            : success
              ? '<span class="badge badge-green">Done</span>'
              : '<span class="badge badge-red">Failed</span>';
          const el = document.getElementById("solve-status");
          if (el) el.innerHTML = state.solveStatus;
          state.solving = false;
          if (qualityPollTimer) { clearInterval(qualityPollTimer); qualityPollTimer = null; }
          loadQuality(true);
          solveEventSource.close();
          if (success) loadSeasons();
        } else {
          state.solveLog += line + "\n";
          const lb = document.getElementById("log-box");
          if (lb) { lb.textContent = state.solveLog; lb.scrollTop = lb.scrollHeight; }
        }
      };

      // Disable the start button while still running
      const btn = document.getElementById("btn-start-solve");
      const stopBtn = document.getElementById("btn-stop-solve");
      if (btn) btn.disabled = true;
      if (stopBtn) stopBtn.style.display = "";
    } else {
      const ok = st.exit_code === 0;
      state.solveStatus = st.status === "stopped"
        ? '<span class="badge badge-yellow">Stopped</span>'
        : ok
          ? '<span class="badge badge-green">Done</span>'
          : '<span class="badge badge-red">Failed</span>';
      const statusEl = document.getElementById("solve-status");
      if (statusEl) statusEl.innerHTML = state.solveStatus;
    }
  } catch(_) {}
}

async function loadDiagnosticState() {
  try {
    const res = await api("GET", `/seasons/${state.currentYear}/diagnose?mode=${state.diagMode}`);
    state.diagStatus = res.status || "idle";
    Object.keys(_diagData).forEach(k => delete _diagData[k]);
    (res.results || []).forEach(r => {
      if (!_diagData[r.division]) _diagData[r.division] = {};
      _diagData[r.division][r.test] = r;
    });
    const el = document.getElementById("diag-results");
    const statusEl = document.getElementById("diag-status");
    if (el && res.results.length) renderDiagTable(el);
    if (statusEl) {
      if (res.status === "done") statusEl.innerHTML = '<span class="badge badge-green">Done</span>';
      else if (res.status === "running") statusEl.innerHTML = '<span class="badge badge-yellow">Running…</span>';
      else if (res.status === "interrupted") statusEl.innerHTML = '<span class="badge badge-red">Interrupted (server restarted)</span>';
    }
    if (res.status === "running") _connectDiagStream();
  } catch (e) { /* silent — diagnose not yet run */ }
}

function renderTab() {
  const el = document.getElementById("tab-content");
  if (!el) return;
  switch (state.currentTab) {
    case "setup":    el.innerHTML = renderSetupTab(); attachGridEvents(); break;
    case "edit":     el.innerHTML = renderEditConstraintsTab(); attachGridEvents(); _populateGridFilters(); break;
    case "validate": el.innerHTML = renderValidateTab(); break;
    case "solve":    el.innerHTML = renderSolveTab(); break;
    case "diagnose": el.innerHTML = renderDiagnoseTab(); break;
    case "results":  el.innerHTML = renderResultsTab(); loadResultsSummary(); break;
    case "quality":      el.innerHTML = renderQualityTab(); loadQuality(); break;
    case "constraints":  el.innerHTML = renderConstraintsTab(); loadConstraintsAnalysis(); break;
    case "settings":     el.innerHTML = renderSettingsTab(); loadSettings(); break;
  }
}

// ---------------------------------------------------------------------------
// Setup tab
// ---------------------------------------------------------------------------
function renderEditConstraintsTab() {
  const dates = getDates();
  const divs = getDivisions();
  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-title">Edit Constraints</div>
      <p class="text-sm" style="margin-bottom:12px">Click any date cell to cycle: available → No Play → No Home → Home</p>
      ${dates.length ? renderGrid(divs, dates) : "<div class='text-sm'>No teams loaded yet.</div>"}
    </div>
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <input id="save-note" type="text" placeholder="Save note…" style="padding:5px 10px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;width:220px"
        onkeydown="if(event.key==='Enter') saveTeams()">
      <button class="btn btn-primary" onclick="saveTeams()">Save</button>
      <span id="dirty-indicator" style="color:#fd7e14;font-size:13px;font-weight:600;${state.isDirty ? '' : 'display:none'}">● Unsaved changes</span>
      <span id="save-status" class="text-sm"></span>
    </div>
  `;
}

// ---------------------------------------------------------------------------
function renderSetupTab() {
  const dates = getDates();
  const divs = getDivisions();

  return `
    <div class="card" style="margin-bottom:16px">
      <div class="card-title">Data Setup</div>

      <div class="step">
        <div class="step-num ${state.teams.length ? "done" : ""}">1</div>
        <div class="step-body">
          <div class="step-title">Fetch from Play Cricket</div>
          <div class="step-desc">Fetches teams, divisions and grounds. All Saturdays in the season are generated as date columns — all initially available.</div>
          <div class="row mt-8">
            ${state.teams.length && localStorage.getItem("showAdvancedTools") !== "true"
              ? `<button class="btn btn-secondary btn-sm" disabled title="Teams are already loaded. Enable advanced tools in Settings to re-fetch (destructive).">Fetch Teams</button>
                 <span class="badge badge-green">${state.teams.length} teams · ${getDivisions().length} divisions</span>`
              : `<button class="btn btn-primary btn-sm" onclick="${state.teams.length ? "confirm('This will overwrite ALL constraints. Are you sure?') && fetchPlayCricket()" : "fetchPlayCricket()"}" id="btn-fetch">
                   ${state.teams.length ? "⚠ Re-fetch Teams" : "Fetch Teams"}
                 </button>
                 ${state.teams.length ? `<span class="badge badge-green">${state.teams.length} teams · ${getDivisions().length} divisions</span>` : ""}`}
            <span id="fetch-status"></span>
          </div>
          <div id="fetch-progress" style="margin-top:10px">
            <div style="height:4px;background:#e9ecef;border-radius:2px;overflow:hidden;margin-bottom:8px">
              <div id="fetch-progress-bar" style="height:100%;width:0%;background:#2563eb;transition:width 0.5s;border-radius:2px"></div>
            </div>
            <div class="log-box" id="fetch-log-box" style="min-height:40px;max-height:200px"></div>
          </div>
          ${state.teams.length ? `
            <div style="margin-top:12px;border:1px solid #e9ecef;border-radius:6px;overflow:hidden">
              ${getDivisions().map(d => {
                const divTeams = state.teams.filter(t => t.division === d);
                return `
                  <details style="border-bottom:1px solid #f1f3f5">
                    <summary style="padding:7px 12px;cursor:pointer;background:#f8f9fa;font-size:13px;font-weight:600;list-style:none;display:flex;justify-content:space-between">
                      <span>${d}</span><span class="text-sm" style="color:#6c757d">${divTeams.length} teams</span>
                    </summary>
                    <table style="width:100%;font-size:12px;border-collapse:collapse">
                      <thead><tr style="background:#f8f9fa">
                        <th style="padding:5px 12px;text-align:left;font-weight:600">Club</th>
                        <th style="padding:5px 12px;text-align:left;font-weight:600">Team</th>
                        <th style="padding:5px 12px;text-align:left;font-weight:600">Ground (Play Cricket)</th>
                        <th style="padding:5px 12px;text-align:left;font-weight:600">Ground ID</th>
                      </tr></thead>
                      <tbody>${divTeams.map((t,i) => `
                        <tr style="background:${i%2?'#f8f9fa':'#fff'}">
                          <td style="padding:5px 12px">${t.club}</td>
                          <td style="padding:5px 12px">${t.team_url ? `<a href="${t.team_url}" target="_blank" style="color:#2563eb">${t.team} ↗</a>` : `<span style="color:#adb5bd">${t.team}</span>`}</td>
                          <td style="padding:5px 12px">${t.ground_url ? `<a href="${t.ground_url}" target="_blank" style="color:#2563eb">${t.pc_ground || 'View ↗'}</a>` : `<span style="color:#adb5bd">${t.pc_ground || '—'}</span>`}</td>
                          <td style="padding:5px 12px;color:#6c757d;font-family:monospace">${t.pc_ground_id || (t.ground_url && t.ground_url.match(/\/grounds\/(\d+)/)||[])[1] || '—'}</td>
                        </tr>`).join("")}
                      </tbody>
                    </table>
                  </details>`;
              }).join("")}
            </div>
          ` : ""}
        </div>
      </div>

      ${localStorage.getItem("showAdvancedTools") === "true" ? `
      <div class="step">
        <div class="step-num">2</div>
        <div class="step-body">
          <div class="step-title">Import Grounds & Free Dates</div>
          <div class="step-desc">Upload Keith's "CCA Grounds and free dates" doc. Overlays No Play / No Home constraints onto the grid, and corrects any ground names.</div>
          <div style="display:flex;flex-direction:column;gap:8px">
            <label>Grounds & Free Dates doc <input type="file" id="file-grounds" accept=".docx"></label>
            <div style="display:flex;align-items:center;gap:10px">
              <button class="btn btn-primary btn-sm" onclick="importDocs()" id="btn-import">Import</button>
              ${state.importResult ? `<span class="badge badge-green">${state.importResult.matched} matched · ${state.importResult.unmatched} unmatched</span>` : '<span id="import-status"></span>'}
            </div>
          </div>
          ${state.importResult ? `
            <div class="log-box" style="margin-top:10px;max-height:220px">${state.importResult.log.join('\n')}</div>
            <details style="margin-top:8px">
              <summary style="font-size:12px;color:#6c757d;cursor:pointer">AI prompt sent to Gemini</summary>
              <pre style="font-size:11px;background:#f8f9fa;border:1px solid #e9ecef;border-radius:4px;padding:10px;margin-top:6px;overflow:auto;max-height:300px;white-space:pre-wrap">${state.importResult.prompt.replace(/</g,'&lt;').replace(/>/g,'&gt;')}</pre>
            </details>
          ` : ''}
        </div>
      </div>` : ""}

    </div>

    ${localStorage.getItem("showAdvancedTools") === "true" ? `
    <div style="display:flex;gap:10px;align-items:center">
      <button class="btn btn-secondary" onclick="importFromXlsx()" title="Load teams and constraints from existing data.xlsx">Import xlsx</button>
      <button class="btn btn-secondary" onclick="downloadXlsx()" title="Save and download as data.xlsx">Export xlsx</button>
      <span id="save-status" class="text-sm"></span>
    </div>` : ""}
  `;
}

function renderGrid(divs, dates) {
  const filteredTeams = state.divisionFilter
    ? state.teams.filter(t => t.division === state.divisionFilter)
    : state.teams;

  const shortDate = d => d.slice(5).replace("/", "/"); // MM/DD

  const VALUE_CYCLE = ["", "No Play", "No Home", "Home"];
  const VALUE_CLASS = {
    "": "cv-",
    "No Play": "cv-no-play",
    "No Home": "cv-no-home",
    "Home": "cv-home",
  };
  const VALUE_ABBR = {
    "": "",
    "No Play": "NP",
    "No Home": "NH",
    "Home": "H",
  };

  let html = `
    <datalist id="grounds-list">
      ${state.grounds.map(g => `<option value="${g.replace(/"/g, '&quot;')}">`).join("")}
    </datalist>
    <div class="grid-toolbar">
      <select id="grid-div-sel" onchange="filterDivision(this.value)">
        <option value="">All divisions</option>
        ${divs.map(d => `<option value="${d}" ${state.divisionFilter === d ? "selected" : ""}>${d}</option>`).join("")}
      </select>
      <select id="grid-ground-sel" onchange="state.groundFilter=this.value; refreshGridFilters()">
        <option value="">All grounds</option>
      </select>
      <select id="grid-club-sel" onchange="state.clubFilter=this.value; refreshGridFilters()">
        <option value="">All clubs</option>
      </select>
      <select id="grid-team-sel" onchange="state.teamFilter=this.value; refreshGridFilters()">
        <option value="">All teams</option>
      </select>
      <button class="btn btn-secondary btn-sm" onclick="toggleGroundsEdit()">${state.groundsEditMode ? "Done Editing Grounds" : "Edit Grounds"}</button>
      <button class="btn btn-secondary btn-sm" onclick="toggleHistory()">History ${state.snapshots.length ? `(${state.snapshots.length})` : ""}</button>
      <div class="grid-legend">
        ${Object.entries(VALUE_CLASS).map(([v, cls]) => `
          <div class="legend-item">
            <div class="legend-swatch ${cls}"></div>
            <span>${v || "Available"}</span>
          </div>
        `).join("")}
      </div>
    </div>
    ${state.historyOpen ? renderHistoryPanel() : ""}
    ${state.compareSnap ? renderDiffPanel() : ""}
    <div class="grid-wrapper">
      <table class="constraint-grid">
        <thead>
          <tr>
            ${["division","club","team","ground"].map(col => {
              const labels = {division:"Division",club:"Club",team:"Team",ground:"Ground"};
              const sticky = {division:"position:sticky;left:0;z-index:3;",club:"position:sticky;left:80px;z-index:3;",team:"position:sticky;left:200px;z-index:3;",ground:""};
              const arrow = state.sortCol === col ? (state.sortDir === 1 ? " ▲" : " ▼") : "";
              return `<th style="${sticky[col]}cursor:pointer;user-select:none" onclick="sortGrid('${col}')">${labels[col]}${arrow}</th>`;
            }).join("")}
            <th>Alt Grounds</th>
            ${dates.map(d => `<th class="date-col" data-date="${d}" title="Click to bulk-set all teams on ${d}" style="cursor:pointer" onclick="showDateMenu(event,'${d}')">${shortDate(d)}</th>`).join("")}
          </tr>
        </thead>
        <tbody>
  `;

  let lastDiv = null;
  for (let i = 0; i < state.teams.length; i++) {
    const t = state.teams[i];
    if (state.divisionFilter && t.division !== state.divisionFilter) continue;
    if (state.groundFilter) {
      if (t.ground !== state.groundFilter && !altGroundNames(t.alternative_grounds).includes(state.groundFilter)) continue;
    }
    if (state.clubFilter && t.club !== state.clubFilter) continue;
    if (state.teamFilter && t.team !== state.teamFilter) continue;
    if (t.division !== lastDiv) {
      html += `<tr class="division-header"><td colspan="${5 + dates.length}">${t.division || "(no division)"}</td></tr>`;
      lastDiv = t.division;
    }
    html += `<tr>
      <td style="position:sticky;left:0;background:#fff">${t.division || ""}</td>
      <td style="position:sticky;left:80px;background:#fff;cursor:pointer" onclick="filterSearch('${t.club.replace(/'/g,"\\'")}')">
        <span style="color:#2563eb;text-decoration:none" title="Click to filter by this club">${t.club}</span>
      </td>
      <td style="position:sticky;left:200px;background:#fff">${t.team_url ? `<a href="${t.team_url}" target="_blank" style="color:#2563eb;text-decoration:none">${t.team} ↗</a>` : t.team}</td>
      <td style="display:flex;align-items:center;gap:4px">
        ${state.groundsEditMode
          ? `<input class="inline-input" list="grounds-list" data-team="${i}" data-field="ground" value="${(t.ground||"").replace(/"/g,'&quot;')}" onchange="updateTeamField(${i},'ground',this.value)" style="width:150px" placeholder="Select or type…">`
          : `<span>${t.ground || '<span style="color:#adb5bd">—</span>'}</span>`}
        ${t.ground ? `<span onclick="filterSearch('${t.ground.replace(/'/g,"\\'")}');" style="cursor:pointer;color:#adb5bd;font-size:11px" title="Filter by this ground">🔍</span>` : ""}
        ${t.ground_url ? `<a href="${t.ground_url}" target="_blank" style="color:#2563eb;font-size:11px;text-decoration:none" title="${t.ground_url}">↗</a>` : ""}
      </td>
      <td>${renderAltGroundsCell(i, t)}</td>
      ${dates.map(d => {
        const v = t.constraints[d] || "";
        const cls = VALUE_CLASS[v] || "";
        const abbr = VALUE_ABBR[v] ?? v;
        return `<td class="date-cell ${cls}" data-team="${i}" data-date="${d}" title="${v || 'Available'}">${abbr}</td>`;
      }).join("")}
    </tr>`;
  }

  html += `</tbody></table></div>`;
  return html;
}

function showDateMenu(event, date) {
  event.stopPropagation();
  closeDateMenu();
  const VALUES = [
    { label: "No Play",     value: "No Play",     color: "#dc3545" },
    { label: "No Home",     value: "No Home",     color: "#fd7e14" },
    { label: "Home",        value: "Home",        color: "#28a745" },
    { label: "Clear",       value: "",            color: "#6c757d" },
  ];
  const menu = document.createElement("div");
  menu.id = "date-menu";
  menu.style.cssText = "position:fixed;z-index:1000;background:#fff;border:1px solid #dee2e6;border-radius:6px;box-shadow:0 4px 12px rgba(0,0,0,.15);padding:6px;min-width:140px;font-size:13px";
  menu.style.left = Math.min(event.clientX, window.innerWidth - 160) + "px";
  menu.style.top  = (event.clientY + 4) + "px";

  const header = document.createElement("div");
  header.style.cssText = "font-weight:600;padding:4px 8px 6px;border-bottom:1px solid #f1f3f5;margin-bottom:4px;color:#495057";
  header.textContent = "Set all teams: " + date.slice(5).replace("/", "/");
  menu.appendChild(header);

  VALUES.forEach(({ label, value, color }) => {
    const btn = document.createElement("button");
    btn.style.cssText = `display:block;width:100%;text-align:left;padding:5px 10px;border:none;background:none;cursor:pointer;border-radius:4px;color:${color}`;
    btn.textContent = label;
    btn.onmouseenter = () => btn.style.background = "#f8f9fa";
    btn.onmouseleave = () => btn.style.background = "none";
    btn.onclick = () => { setAllForDate(date, value); closeDateMenu(); };
    menu.appendChild(btn);
  });

  document.body.appendChild(menu);
  setTimeout(() => document.addEventListener("click", closeDateMenu, { once: true }), 0);
}

function closeDateMenu() {
  document.getElementById("date-menu")?.remove();
}

function setAllForDate(date, value) {
  // Apply to all teams currently visible (respects division + search filter)
  const searchLower = state.searchFilter.toLowerCase();
  state.teams.forEach(t => {
    if (state.divisionFilter && t.division !== state.divisionFilter) return;
    if (searchLower && !t.club.toLowerCase().includes(searchLower) &&
        !t.team.toLowerCase().includes(searchLower) &&
        !(t.ground || "").toLowerCase().includes(searchLower)) return;
    if (value === "") {
      delete t.constraints[date];
    } else {
      t.constraints[date] = value;
    }
  });
  markDirty();
  renderTab();
}

function attachGridEvents() {
  document.querySelectorAll("td.date-cell").forEach(cell => {
    cell.addEventListener("mouseenter", () => {
      const date = cell.dataset.date;
      // Highlight all tds in this row
      cell.closest("tr").querySelectorAll("td").forEach(td => td.classList.add("row-hl"));
      // The hovered cell itself gets stronger highlight
      cell.classList.add("cell-hl");
      // Highlight the matching column header
      const th = document.querySelector(`.date-col[data-date="${date}"]`);
      if (th) th.classList.add("col-hl");
    });
    cell.addEventListener("mouseleave", () => {
      const date = cell.dataset.date;
      cell.closest("tr").querySelectorAll("td").forEach(td => td.classList.remove("row-hl", "cell-hl"));
      const th = document.querySelector(`.date-col[data-date="${date}"]`);
      if (th) th.classList.remove("col-hl");
    });
    cell.addEventListener("click", () => {
      const idx = parseInt(cell.dataset.team);
      const date = cell.dataset.date;
      const cycle = ["", "No Play", "No Home", "Home"];
      const cur = state.teams[idx].constraints[date] || "";
      const next = cycle[(cycle.indexOf(cur) + 1) % cycle.length];
      state.teams[idx].constraints[date] = next;

      const VALUE_CLASS = {"": "cv-", "No Play": "cv-no-play", "No Home": "cv-no-home", "Home": "cv-home"};
      const VALUE_ABBR  = {"": "", "No Play": "NP", "No Home": "NH", "Home": "H"};
      cycle.forEach(v => cell.classList.remove(VALUE_CLASS[v] || "cv-"));
      cell.classList.add(VALUE_CLASS[next] || "cv-");
      cell.textContent = VALUE_ABBR[next] ?? next;
      cell.title = next || "Available";
      markDirty();
    });
  });
}

function toggleGroundsEdit() {
  state.groundsEditMode = !state.groundsEditMode;
  renderTab();
}

function parseAltGrounds(val) {
  if (!val) return [];
  if (typeof val === "string" && val.trim().startsWith("[")) {
    try { return JSON.parse(val); } catch(e) {}
  }
  // backward compat: plain comma-separated string
  return val.split(",").map(s => s.trim()).filter(Boolean).map(g => ({ground: g}));
}
function altGroundNames(val) { return parseAltGrounds(val).map(a => a.ground); }

function renderAltGroundsCell(teamIdx, t) {
  const items = parseAltGrounds(t.alternative_grounds);
  if (!state.groundsEditMode) {
    return items.length
      ? `<span style="font-size:12px;color:#495057">${items.map(a => a.max ? `${a.ground} (max ${a.max})` : a.ground).join(", ")}</span>`
      : `<span style="color:#adb5bd">—</span>`;
  }
  const label = items.length ? items.map(a => a.max ? `${a.ground} (${a.max})` : a.ground).join(", ") : "Select…";
  const title = items.length ? items.map(a => a.max ? `${a.ground} (max ${a.max})` : a.ground).join("\n") : "No alt grounds";
  return `<button onclick="openAltGroundsMenu(event,${teamIdx})"
    style="font-size:12px;padding:2px 8px;border:1px solid #dee2e6;border-radius:4px;background:#fff;cursor:pointer;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-align:left"
    title="${title}">${label}</button>`;
}

function openAltGroundsMenu(event, teamIdx) {
  event.stopPropagation();
  document.getElementById("alt-grounds-menu")?.remove();

  const t = state.teams[teamIdx];
  const existing = parseAltGrounds(t.alternative_grounds);
  const existingMap = new Map(existing.map(a => [a.ground, a.max ?? null]));
  const grounds = state.grounds.filter(g => g !== t.ground);

  const menu = document.createElement("div");
  menu.id = "alt-grounds-menu";
  menu.style.cssText = "position:fixed;z-index:1000;background:#fff;border:1px solid #dee2e6;border-radius:6px;box-shadow:0 4px 12px rgba(0,0,0,.15);padding:6px;min-width:240px;max-height:300px;overflow-y:auto;font-size:13px";

  const saveState = () => {
    const items = [];
    menu.querySelectorAll("[data-ground-row]").forEach(row => {
      const cb = row.querySelector("input[type=checkbox]");
      if (cb && cb.checked) {
        const maxInput = row.querySelector("input[type=number]");
        const max = maxInput && maxInput.value ? parseInt(maxInput.value) : null;
        items.push(max ? {ground: cb.dataset.ground, max} : {ground: cb.dataset.ground});
      }
    });
    const val = items.length ? JSON.stringify(items) : "";
    updateTeamField(teamIdx, "alternative_grounds", val);
    const btn = document.querySelector(`button[onclick="openAltGroundsMenu(event,${teamIdx})"]`);
    if (btn) {
      const label = items.length ? items.map(a => a.max ? `${a.ground} (${a.max})` : a.ground).join(", ") : "Select…";
      btn.textContent = label; btn.title = label;
    }
  };

  grounds.forEach(g => {
    const isSelected = existingMap.has(g);
    const existingMax = existingMap.get(g) ?? null;

    const row = document.createElement("div");
    row.setAttribute("data-ground-row", "");
    row.style.cssText = "display:flex;align-items:center;gap:6px;padding:4px 8px;border-radius:4px;";
    row.onmouseenter = () => row.style.background = "#f8f9fa";
    row.onmouseleave = () => row.style.background = "";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.dataset.ground = g;
    cb.checked = isSelected;

    const nameSpan = document.createElement("span");
    nameSpan.style.cssText = "flex:1;cursor:pointer;user-select:none";
    nameSpan.textContent = g;
    nameSpan.onclick = () => { cb.checked = !cb.checked; updateVis(); saveState(); };

    const maxLabel = document.createElement("span");
    maxLabel.style.cssText = "font-size:11px;color:#6c757d;white-space:nowrap";
    maxLabel.textContent = "max:";

    const maxInput = document.createElement("input");
    maxInput.type = "number";
    maxInput.min = "1";
    maxInput.style.cssText = "width:44px;padding:1px 4px;font-size:11px;border:1px solid #dee2e6;border-radius:3px";
    maxInput.value = existingMax || "";
    maxInput.placeholder = "∞";

    const updateVis = () => {
      const show = cb.checked;
      maxLabel.style.display = show ? "" : "none";
      maxInput.style.display = show ? "" : "none";
    };
    updateVis();

    cb.onchange = () => { updateVis(); saveState(); };
    maxInput.oninput = () => saveState();

    row.appendChild(cb);
    row.appendChild(nameSpan);
    row.appendChild(maxLabel);
    row.appendChild(maxInput);
    menu.appendChild(row);
  });

  if (!grounds.length) {
    menu.innerHTML = `<div style="padding:6px 8px;color:#6c757d">No other grounds available</div>`;
  }

  const rect = event.currentTarget.getBoundingClientRect();
  menu.style.left = Math.min(rect.left, window.innerWidth - 260) + "px";
  menu.style.top = (rect.bottom + 4) + "px";
  document.body.appendChild(menu);

  const close = e => { if (!menu.contains(e.target)) { menu.remove(); document.removeEventListener("mousedown", close); } };
  setTimeout(() => document.addEventListener("mousedown", close), 0);
}

async function toggleHistory() {
  state.historyOpen = !state.historyOpen;
  if (state.historyOpen) {
    state.snapshots = await api("GET", `/seasons/${state.currentYear}/snapshots`);
  }
  renderTab();
}

function renderHistoryPanel() {
  const relTime = iso => {
    const diff = Date.now() - new Date(iso).getTime();
    const m = Math.floor(diff / 60000);
    if (m < 1) return "just now";
    if (m < 60) return `${m}m ago`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h}h ago`;
    return `${Math.floor(h / 24)}d ago`;
  };
  const labelBadge = label => {
    const colors = { "auto-save": "#6c757d", "before import": "#fd7e14", "before restore": "#6f42c1", "manual": "#2563eb" };
    const c = colors[label] || "#2563eb";
    return `<span style="font-size:11px;padding:1px 6px;border-radius:3px;background:${c}20;color:${c};border:1px solid ${c}40">${label}</span>`;
  };
  if (!state.snapshots.length) {
    return `<div style="background:#f8f9fa;border:1px solid #e9ecef;border-radius:6px;padding:12px;margin-bottom:10px;font-size:13px;color:#6c757d">No snapshots yet. Use + Checkpoint to save the current state manually.</div>`;
  }
  const rows = state.snapshots.map(s => `
    <tr style="border-top:1px solid #f1f3f5">
      <td style="padding:6px 10px;white-space:nowrap;color:#6c757d;font-size:12px" title="${s.timestamp}">${relTime(s.timestamp)}</td>
      <td style="padding:6px 10px;font-size:12px">${new Date(s.timestamp).toLocaleString()}</td>
      <td style="padding:6px 10px">${labelBadge(s.label)}</td>
      <td style="padding:6px 10px;color:#6c757d;font-size:12px">${s.team_count} teams</td>
      <td style="padding:6px 10px;white-space:nowrap">
        <button class="btn btn-secondary btn-sm" onclick="compareSnapshot('${s.id}')" style="font-size:11px;padding:2px 8px${state.compareSnap?.id === s.id ? ';background:#2563eb;color:#fff' : ''}">Compare</button>
        <button class="btn btn-secondary btn-sm" onclick="restoreSnapshot('${s.id}')" style="font-size:11px;padding:2px 8px;margin-left:4px">Restore</button>
      </td>
    </tr>`).join("");
  return `
    <div style="background:#f8f9fa;border:1px solid #e9ecef;border-radius:6px;padding:12px;margin-bottom:10px">
      <div style="font-weight:600;font-size:13px;margin-bottom:8px">Constraint History</div>
      <div style="max-height:240px;overflow-y:auto">
        <table style="width:100%;border-collapse:collapse;font-size:13px">
          <thead><tr style="background:#f1f3f5;font-size:12px">
            <th style="padding:5px 10px;text-align:left;font-weight:600">When</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Date/time</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Label</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Teams</th>
            <th style="padding:5px 10px"></th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>`;
}

async function saveCheckpoint() {
  const label = prompt("Checkpoint label (optional):", "") ?? null;
  if (label === null) return; // cancelled
  const snap = await api("POST", `/seasons/${state.currentYear}/snapshots`, { label: label || "manual" });
  state.snapshots = [snap, ...state.snapshots];
  state.historyOpen = true;
  renderTab();
}

async function restoreSnapshot(id) {
  if (!confirm("Restore this snapshot? Current state will be saved as a checkpoint first.")) return;
  const result = await api("POST", `/seasons/${state.currentYear}/snapshots/${id}/restore`, {});
  state.teams = await api("GET", `/seasons/${state.currentYear}/teams`);
  state.snapshots = await api("GET", `/seasons/${state.currentYear}/snapshots`);
  state.compareSnap = null;
  markClean();
  renderTab();
}

async function compareSnapshot(id) {
  if (state.compareSnap?.id === id) {
    state.compareSnap = null;
    renderTab();
    return;
  }
  const snap = await api("GET", `/seasons/${state.currentYear}/snapshots/${id}`);
  state.compareSnap = { id, ...snap };
  renderTab();
  // Scroll to diff panel
  setTimeout(() => document.getElementById("diff-panel")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
}

function renderDiffPanel() {
  const snap = state.compareSnap;
  if (!snap) return "";
  const snapTeams = snap.teams;
  const curTeams = state.teams;

  // Build lookup by stable key: club+team
  const key = t => `${t.club}|||${t.team}`;
  const snapMap = Object.fromEntries(snapTeams.map(t => [key(t), t]));
  const curMap  = Object.fromEntries(curTeams.map(t => [key(t), t]));
  const allKeys = [...new Set([...Object.keys(snapMap), ...Object.keys(curMap)])];

  const changes = [];
  for (const k of allKeys) {
    const a = snapMap[k]; // snapshot (old)
    const b = curMap[k];  // current (new)
    if (!a) { changes.push({ club: b.club, team: b.team, type: "added", details: "" }); continue; }
    if (!b) { changes.push({ club: a.club, team: a.team, type: "removed", details: "" }); continue; }
    // Ground
    if ((a.ground || "") !== (b.ground || "")) {
      changes.push({ club: a.club, team: a.team, type: "ground", details: `${a.ground || "—"} → ${b.ground || "—"}` });
    }
    // Constraints
    const allDates = [...new Set([...Object.keys(a.constraints || {}), ...Object.keys(b.constraints || {})])].sort();
    for (const d of allDates) {
      const av = a.constraints?.[d] || "";
      const bv = b.constraints?.[d] || "";
      if (av !== bv) {
        changes.push({ club: a.club, team: a.team, type: "constraint", details: `${d.slice(5)} : ${av || "Available"} → ${bv || "Available"}` });
      }
    }
  }

  if (!changes.length) {
    return `<div id="diff-panel" style="background:#f8f9fa;border:1px solid #e9ecef;border-radius:6px;padding:12px;margin-bottom:10px;font-size:13px;color:#6c757d">
      No differences between snapshot "${snap.label}" and current state.
      <button class="btn btn-secondary btn-sm" onclick="compareSnapshot('${snap.id}')" style="margin-left:12px">Close</button>
    </div>`;
  }

  const typeStyle = { added: "#28a745", removed: "#dc3545", ground: "#fd7e14", constraint: "#2563eb" };
  const rows = changes.map(c => `
    <tr style="border-top:1px solid #f1f3f5">
      <td style="padding:5px 10px;font-size:12px">${c.club}</td>
      <td style="padding:5px 10px;font-size:12px">${c.team}</td>
      <td style="padding:5px 10px"><span style="font-size:11px;padding:1px 6px;border-radius:3px;background:${typeStyle[c.type]}20;color:${typeStyle[c.type]};border:1px solid ${typeStyle[c.type]}40">${c.type}</span></td>
      <td style="padding:5px 10px;font-size:12px;font-family:monospace">${c.details}</td>
    </tr>`).join("");

  return `
    <div id="diff-panel" style="background:#fff;border:1px solid #dee2e6;border-radius:6px;padding:12px;margin-bottom:10px">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
        <span style="font-weight:600;font-size:13px">Comparing snapshot "${snap.label}" → current (${changes.length} change${changes.length !== 1 ? "s" : ""})</span>
        <button class="btn btn-secondary btn-sm" onclick="compareSnapshot('${snap.id}')">Close</button>
      </div>
      <div style="max-height:300px;overflow-y:auto">
        <table style="width:100%;border-collapse:collapse;font-size:13px">
          <thead><tr style="background:#f8f9fa;font-size:12px">
            <th style="padding:5px 10px;text-align:left;font-weight:600">Club</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Team</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Type</th>
            <th style="padding:5px 10px;text-align:left;font-weight:600">Change</th>
          </tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>`;
}

function filterDivision(val) {
  state.divisionFilter = val;
  state.groundFilter = "";
  state.clubFilter = "";
  state.teamFilter = "";
  renderTab();
  refreshGridFilters();
}

function _populateGridFilters() {
  const teams = state.teams;
  const _sel = (id, label, opts, cur) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.innerHTML = `<option value="">${label}</option>` +
      opts.map(o => `<option value="${o}" ${cur === o ? "selected" : ""}>${o}</option>`).join("");
  };
  const matchesGround = (t, g) => t.ground === g || altGroundNames(t.alternative_grounds).includes(g);
  const pass = (t, skipGround, skipClub, skipTeam) =>
    (!state.divisionFilter || t.division === state.divisionFilter) &&
    (skipGround || !state.groundFilter || matchesGround(t, state.groundFilter)) &&
    (skipClub   || !state.clubFilter   || t.club   === state.clubFilter) &&
    (skipTeam   || !state.teamFilter   || t.team   === state.teamFilter);
  const allGrounds = [...new Set(teams.filter(t => pass(t, true, false, false)).flatMap(t =>
    [t.ground, ...altGroundNames(t.alternative_grounds)].filter(Boolean)
  ))].sort();
  _sel("grid-ground-sel", "All grounds", allGrounds, state.groundFilter);
  _sel("grid-club-sel",   "All clubs",   [...new Set(teams.filter(t => pass(t, false, true,  false)).map(t => t.club).filter(Boolean))].sort(),   state.clubFilter);
  _sel("grid-team-sel",   "All teams",   [...new Set(teams.filter(t => pass(t, false, false, true )).map(t => t.team).filter(Boolean))].sort(),   state.teamFilter);
}

function refreshGridFilters() {
  renderTab();
}

let _searchDebounce = null;
function filterSearch(val) {
  // If already filtered by this value, clear it (toggle) — instant for click-on-club
  if (state.searchFilter === val) {
    state.searchFilter = "";
    renderTab();
    return;
  }
  state.searchFilter = val;
  clearTimeout(_searchDebounce);
  _searchDebounce = setTimeout(() => renderTab(), 300);
}

function updateTeamField(idx, field, value) {
  if (field === "ground") state.teams[idx].ground = value;
  else if (field === "alternative_grounds") state.teams[idx].alternative_grounds = value;
  else if (field === "max_consecutive") state.teams[idx].max_consecutive = value;
  markDirty();
}

function markDirty() {
  state.isDirty = true;
  const el = document.getElementById("dirty-indicator");
  if (el) el.style.display = "";
}

function markClean() {
  state.isDirty = false;
  const el = document.getElementById("dirty-indicator");
  if (el) el.style.display = "none";
}

function confirmLeaveIfDirty() {
  if (!state.isDirty) return true;
  return confirm("You have unsaved changes. Leave without saving?");
}

let fetchEventSource = null;
let fetchProgressPct = 0;

function _fetchEl(id) { return document.getElementById(id); }

function _fetchLog(line) {
  const lb = _fetchEl("fetch-log-box");
  if (lb) { lb.textContent += line + "\n"; lb.scrollTop = lb.scrollHeight; }
}

function _fetchSetProgress(pct) {
  fetchProgressPct = pct;
  const bar = _fetchEl("fetch-progress-bar");
  if (bar) bar.style.width = pct + "%";
}

function _fetchSetStatus(html) {
  const el = _fetchEl("fetch-status");
  if (el) el.innerHTML = html;
}

async function fetchPlayCricket() {
  const btn = _fetchEl("btn-fetch");
  if (!btn) return;

  btn.disabled = true;
  btn.textContent = "Fetching…";
  _fetchSetStatus('<span class="badge badge-yellow">Running…</span>');

  const lb = _fetchEl("fetch-log-box");
  if (lb) lb.textContent = "";
  _fetchSetProgress(5);

  try {
    await api("POST", `/seasons/${state.currentYear}/fetch-play-cricket`);
  } catch (e) {
    _fetchSetStatus(`<span class="badge badge-red">Error: ${e.message}</span>`);
    btn.disabled = false;
    btn.textContent = "Fetch Teams";
    return;
  }

  _fetchLog("Connecting to fetch stream…");
  _fetchSetProgress(8);

  if (fetchEventSource) fetchEventSource.close();
  fetchEventSource = new EventSource(`/api/seasons/${state.currentYear}/fetch/stream`);

  fetchEventSource.onopen = () => {
    _fetchLog("Stream connected.");
    _fetchSetProgress(10);
  };

  fetchEventSource.onmessage = async (ev) => {
    const line = ev.data;
    if (line.startsWith("__DONE__")) {
      const success = line.includes("status=done");
      _fetchSetStatus(success
        ? '<span class="badge badge-green">Done</span>'
        : '<span class="badge badge-red">Failed</span>');
      _fetchSetProgress(success ? 100 : 0);
      const btn2 = _fetchEl("btn-fetch");
      if (btn2) { btn2.disabled = false; btn2.textContent = "Re-fetch Teams"; }
      fetchEventSource.close();
      if (success) {
        await loadTeams();
        await loadSeasons();
        renderMain();
      }
    } else {
      _fetchLog(line);
      if (line.includes("Phase 1b")) _fetchSetProgress(15);
      else if (line.includes("Phase 2:")) _fetchSetProgress(40);
      else if (line.includes("Team pages:")) {
        const m = line.match(/(\d+)\/(\d+)/);
        if (m) _fetchSetProgress(40 + Math.round((parseInt(m[1]) / parseInt(m[2])) * 55));
      } else if (line.includes("Phase 2 complete")) _fetchSetProgress(95);
    }
  };

  fetchEventSource.onerror = (err) => {
    console.error("Fetch SSE error", err);
    _fetchSetStatus('<span class="badge badge-red">Stream error — check console</span>');
    const btn2 = _fetchEl("btn-fetch");
    if (btn2) { btn2.disabled = false; btn2.textContent = "Fetch Teams"; }
    fetchEventSource.close();
  };
}

async function importDocs() {
  const gf = document.getElementById("file-grounds").files[0];
  if (!gf) { alert("Please select the Grounds & Free Dates document."); return; }
  const btn = document.getElementById("btn-import");
  const statusEl = document.getElementById("import-status");
  if (btn) { btn.disabled = true; btn.textContent = "Importing…"; }
  if (statusEl) statusEl.innerHTML = "Parsing with AI…";

  const form = new FormData();
  form.append("grounds_doc", gf);
  try {
    const res = await api("POST", `/seasons/${state.currentYear}/import-docs`, form);
    state.importResult = res;
    await loadTeams();
    renderTab();
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = "Import"; }
    if (statusEl) statusEl.innerHTML = `<span class="badge badge-red">Error: ${e.message}</span>`;
  }
}

async function saveTeams() {
  const noteEl = document.getElementById("save-note");
  const note = (noteEl?.value || "").trim();
  if (!note) { noteEl?.focus(); noteEl?.setAttribute("placeholder", "Please enter a save note…"); return; }
  const status = document.getElementById("save-status");
  if (status) { status.textContent = "Saving…"; status.className = "text-sm"; }
  try {
    await api("PUT", `/seasons/${state.currentYear}/teams`, { teams: state.teams });
    const snap = await api("POST", `/seasons/${state.currentYear}/snapshots`, { label: note });
    state.snapshots = [snap, ...state.snapshots];
    if (noteEl) { noteEl.value = ""; noteEl.setAttribute("placeholder", "Save note…"); }
    markClean();
    if (status) { status.textContent = "Saved"; status.className = "text-sm text-success"; }
    setTimeout(() => { if (status) status.textContent = ""; }, 2000);
    // Refresh history panel if open
    const histEl = document.getElementById("history-panel");
    if (histEl) histEl.innerHTML = renderHistoryPanel();
  } catch (e) {
    if (status) { status.textContent = "Error: " + e.message; status.className = "text-sm text-error"; }
  }
}

async function downloadXlsx() {
  // Save first, then trigger download
  const status = document.getElementById("save-status");
  try {
    await api("PUT", `/seasons/${state.currentYear}/teams`, { teams: state.teams });
    markClean();
    window.location = `/api/seasons/${state.currentYear}/download-xlsx`;
  } catch (e) {
    if (status) { status.textContent = "Error: " + e.message; status.className = "text-sm text-error"; }
  }
}

async function importFromXlsx() {
  const status = document.getElementById("save-status");
  if (status) { status.textContent = "Loading…"; status.className = "text-sm"; }
  try {
    const res = await api("POST", `/seasons/${state.currentYear}/import-xlsx`);
    state.teams = await api("GET", `/seasons/${state.currentYear}/teams`);
    await loadSeasons();
    markClean();
    renderMain();
    if (status) { status.textContent = `Loaded ${res.imported} teams × ${res.dates} dates from data.xlsx`; status.className = "text-sm text-success"; }
  } catch (e) {
    if (status) { status.textContent = "Error: " + e.message; status.className = "text-sm text-error"; }
  }
}

// ---------------------------------------------------------------------------
// Validate tab
// ---------------------------------------------------------------------------
function renderValidateTab() {
  return `
    <div class="card">
      <div class="card-title">Validate</div>
      <p class="text-sm" style="margin-bottom:12px">Checks feasibility before running the solver — division sizes, ground availability, constraint values, cutoff dates.</p>
      <button class="btn btn-primary" onclick="runValidation()">Run Validation</button>
      <div id="validation-output"></div>
    </div>
  `;
}

async function runValidation() {
  const out = document.getElementById("validation-output");
  out.innerHTML = "<div class='text-sm' style='margin-top:10px'>Running…</div>";
  try {
    const res = await api("POST", `/seasons/${state.currentYear}/validate`);
    const feasErrors = (res.feasibility || "").includes("⛔");
    let html = "<div class='validation-result'>";
    if (res.errors.length === 0 && res.warnings.length === 0 && !feasErrors) {
      html += "<div class='text-success' style='margin-top:10px;font-weight:600'>All checks passed.</div>";
    } else if (feasErrors && res.errors.length === 0 && res.warnings.length === 0) {
      html += "<div class='text-error' style='margin-top:10px;font-weight:600'>Feasibility errors found — see below.</div>";
    }
    res.errors.forEach(e => html += `<div class="error">${e}</div>`);
    res.warnings.forEach(w => html += `<div class="warn">${w}</div>`);
    html += "</div>";
    if (res.feasibility) {
      html += `
        <details style="margin-top:14px" open>
          <summary style="cursor:pointer;font-size:13px;font-weight:600;color:#495057;padding:4px 0">Feasibility analysis</summary>
          <pre style="font-size:12px;background:#f8f9fa;border:1px solid #e9ecef;border-radius:4px;padding:10px;margin-top:6px;white-space:pre-wrap;font-family:monospace">${res.feasibility.replace(/</g,'&lt;').replace(/⛔/g,'<span style="color:#dc3545">⛔</span>').replace(/⚠/g,'<span style="color:#fd7e14">⚠</span>')}</pre>
        </details>`;
    }
    out.innerHTML = html;
  } catch (e) {
    out.innerHTML = `<div class="text-error" style="margin-top:10px">${e.message}</div>`;
  }
}

// ---------------------------------------------------------------------------
// Solve tab
// ---------------------------------------------------------------------------
// Individual constraint definitions (used for solver skip checkboxes)
const CONSTRAINT_DEFS = [
  { id: "home_opposition",   label: "Home/Away",          group: "Core",             desc: "Every pairing plays once home and once away" },
  { id: "ground",            label: "Ground",             group: "Core",             desc: "At most one match per ground per date" },
  { id: "teams_on_a_day",    label: "One Per Day",        group: "Core",             desc: "Team plays at most one match per date" },
  { id: "invalid",           label: "Availability",       group: "Availability",     desc: "Block dates marked No Play / No Home" },
  { id: "must_home",         label: "Must Home",          group: "Availability",     desc: "Force dates marked Home in the constraint grid" },
  { id: "must",              label: "Partial Result",     group: "Partial_Result",   desc: "Lock in fixtures from partial results file" },
  { id: "round_robin_split", label: "Round Robin Split",  group: "Round_Robin_Split",desc: "Each pair's two legs fall in different halves of the season" },
  { id: "min_gap",           label: "Min Gap",            group: "Min_Gap",          desc: "Minimum weeks between the two legs of every pair (set via Min gap input)" },
  { id: "consecutive",       label: "Consecutive",        group: "Consecutive",      desc: "Limit consecutive home/away runs per team (auto-derived from availability)" },
  { id: "distribution",      label: "Objective",          group: null,               desc: "Maximise gap between home-away pair legs (soft objective, real solve only)" },
];

// Groups used in diagnostic table columns (matches API CONSTRAINT_GROUPS)
const CONSTRAINT_GROUPS = [
  { key: "Core",             title: "home_opposition + ground + teams_on_a_day — basic fixture structure: everyone plays everyone, no double-booking" },
  { key: "Availability",     title: "invalid + must_home — blocks No Play / No Home dates and forces Home dates" },
  { key: "Partial_Result",   title: "must — locks in fixtures from partial results file" },
  { key: "Round_Robin_Split",title: "round_robin_split — each pair's two legs fall in different halves of the season" },
  { key: "Min_Gap",          title: "min_gap — at least 3 matchweeks between the two legs of every pair" },
  { key: "Consecutive",      title: "consecutive — sliding window limit on consecutive home/away runs per team (derive_min_consec + K)" },
];

function renderSolveTab() {
  const divs = getDivisions();
  // Render checkboxes grouped — group header shown when group changes
  let lastGroup = null;
  const checkboxes = CONSTRAINT_DEFS.map(c => {
    let header = "";
    if (c.group && c.group !== lastGroup) {
      lastGroup = c.group;
      const grpInfo = CONSTRAINT_GROUPS.find(g => g.key === c.group);
      header = `<div style="font-size:11px;font-weight:700;color:#6c757d;text-transform:uppercase;letter-spacing:.05em;padding:8px 0 2px;margin-top:4px" title="${grpInfo?.title || ''}">${c.group}</div>`;
    } else if (!c.group && lastGroup) {
      lastGroup = null;
    }
    return `${header}<label style="display:flex;align-items:flex-start;gap:8px;padding:4px 0 4px 12px;cursor:pointer;border-bottom:1px solid #f8f9fa">
      <input type="checkbox" id="skip_${c.id}" style="margin-top:2px">
      <span>
        <span style="font-weight:500;font-size:13px">${c.label}</span>
        <span style="color:#6c757d;font-size:12px;margin-left:6px">${c.desc}</span>
      </span>
    </label>`;
  }).join("");
  return `
    <div class="card">
      <div class="card-title">Run Solver</div>
      <p class="text-sm" style="margin-bottom:12px">
        Runs the OR-Tools CP-SAT solver. Locked divisions (set in Settings) are skipped. If a full partial is present it will finish in seconds.
      </p>
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:12px;flex-wrap:wrap">
        <select id="solve-division" style="padding:5px 10px;border:1px solid #dee2e6;border-radius:4px;font-size:13px">
          <option value="">All divisions</option>
          ${divs.map(d => `<option value="${d.replace(/"/g,'&quot;')}">${d}</option>`).join("")}
        </select>
        <button class="btn btn-primary" id="btn-solve" onclick="startSolve()" ${state.solving ? "disabled" : ""}>Start Solver</button>
        <button class="btn btn-secondary" id="btn-stop-solve" onclick="stopSolve()" style="${state.solving ? "" : "display:none"}">Stop</button>
        <label style="display:flex;align-items:center;gap:6px;font-size:13px;cursor:pointer">
          <input type="checkbox" id="run-until-optimal" ${state.runUntilOptimal ? "checked" : ""} onchange="state.runUntilOptimal=this.checked; localStorage.setItem('runUntilOptimal',this.checked); renderTab()">
          Run until optimal
        </label>
        ${!state.runUntilOptimal ? `<label style="display:flex;align-items:center;gap:6px;font-size:13px">Time limit: <input type="number" id="time-limit" value="${Math.round((state.timeLimit || 1800) / 60)}" min="1" step="1" style="width:55px;padding:3px 6px;border:1px solid #dee2e6;border-radius:4px;font-size:13px" onchange="state.timeLimit=parseInt(this.value)*60||1800; localStorage.setItem('timeLimit',state.timeLimit)"> min</label>` : ""}
        <span id="solve-status">${state.solveStatus || ""}</span>
      </div>
      <details style="margin-bottom:16px">
        <summary style="cursor:pointer;font-size:13px;font-weight:600;color:#495057;padding:6px 0">
          Skip constraints (for debugging infeasibility)
        </summary>
        <div style="padding:8px 0 4px">${checkboxes}</div>
      </details>
      <div class="log-box" id="log-box">${state.solveLog ? state.solveLog.replace(/&/g,"&amp;").replace(/</g,"&lt;") : ""}</div>
    </div>
  `;
}

function renderDiagnoseTab() {
  return `
    <div class="card">
      <div class="card-title">Diagnose All Divisions</div>
      <p class="text-sm" style="margin-bottom:12px">
        <b>Skip mode:</b> removes one constraint at a time — shows which constraint blocks which division.<br>
        <b>Incremental mode:</b> adds constraints one by one — shows at which point a division becomes infeasible.
      </p>
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:12px;flex-wrap:wrap">
        <div style="display:flex;border:1px solid #dee2e6;border-radius:6px;overflow:hidden">
          <button onclick="setDiagMode('skip')" id="btn-mode-skip" style="padding:5px 14px;font-size:13px;border:none;cursor:pointer;background:${state.diagMode==='skip'?'#2563eb':'#fff'};color:${state.diagMode==='skip'?'#fff':'#495057'}">Skip</button>
          <button onclick="setDiagMode('incremental')" id="btn-mode-inc" style="padding:5px 14px;font-size:13px;border:none;border-left:1px solid #dee2e6;cursor:pointer;background:${state.diagMode==='incremental'?'#2563eb':'#fff'};color:${state.diagMode==='incremental'?'#fff':'#495057'}">Incremental</button>
        </div>
        <button class="btn btn-secondary" id="btn-diagnose" onclick="startDiagnose()" ${state.diagStatus === "running" ? "disabled" : ""}>Run Diagnostic</button>
        <button class="btn btn-secondary" id="btn-diagnose-all" onclick="startDiagnose(true)" style="border-color:#6366f1;color:#6366f1" ${state.diagStatus === "running" ? "disabled" : ""}>Run All Only</button>
        <button class="btn btn-secondary" id="btn-stop-diagnose" onclick="stopDiagnose()" style="${state.diagStatus === "running" ? "" : "display:none"}">Stop</button>
        <span id="diag-status">${
          state.diagStatus === "done" ? '<span class="badge badge-green">Done</span>' :
          state.diagStatus === "running" ? '<span class="badge badge-yellow">Running…</span>' :
          state.diagStatus === "interrupted" ? '<span class="badge badge-red">Interrupted</span>' : ""
        }</span>
      </div>
      <div id="diag-results"></div>
    </div>
  `;
}

let solveEventSource = null;
let qualityPollTimer = null;
let resultsPollTimer = null;

async function startSolve() {
  const btn = document.getElementById("btn-solve");
  const statusEl = document.getElementById("solve-status");
  const division = document.getElementById("solve-division")?.value || "";
  const skip_constraints = CONSTRAINT_DEFS
    .filter(c => document.getElementById(`skip_${c.id}`)?.checked)
    .map(c => c.id);
  const run_until_optimal = state.runUntilOptimal;
  const time_limit = state.timeLimit;
  const consec_buffer = state.consecBuffer ?? 6;
  const min_gap = state.minGap ?? 3;
  const weight_consecutive = state.weightConsecutive ?? 10;
  const stopBtn = document.getElementById("btn-stop-solve");
  btn.disabled = true;
  if (stopBtn) stopBtn.style.display = "";
  statusEl.innerHTML = '<span class="badge badge-yellow">Running…</span>';

  const _solveFinished = () => {
    state.solving = false;
    btn.disabled = false;
    if (stopBtn) stopBtn.style.display = "none";
    if (qualityPollTimer) { clearInterval(qualityPollTimer); qualityPollTimer = null; }
    if (resultsPollTimer) { clearInterval(resultsPollTimer); resultsPollTimer = null; }
    loadQuality(true);
    loadResultsSummary();
  };

  try {
    await api("POST", `/seasons/${state.currentYear}/solve`, { division, skip_constraints, run_until_optimal, time_limit, consec_buffer, min_gap, weight_consecutive });
  } catch (e) {
    statusEl.innerHTML = `<span class="badge badge-red">Error: ${e.message}</span>`;
    _solveFinished();
    return;
  }

  state.solving = true;
  state.solveLog = "";
  state.solveStatus = '<span class="badge badge-yellow">Running…</span>';
  const logBox = document.getElementById("log-box");
  if (logBox) logBox.textContent = "";

  const streamUrl = division
    ? `/api/seasons/${state.currentYear}/solve/stream?division=${encodeURIComponent(division)}`
    : `/api/seasons/${state.currentYear}/solve/stream`;

  if (solveEventSource) solveEventSource.close();
  solveEventSource = new EventSource(streamUrl);
  if (qualityPollTimer) clearInterval(qualityPollTimer);
  qualityPollTimer = setInterval(() => loadQuality(true), 10000);
  if (resultsPollTimer) clearInterval(resultsPollTimer);
  resultsPollTimer = setInterval(() => loadResultsSummary(), 10000);
  solveEventSource.onmessage = (e) => {
    const line = e.data;
    if (line.startsWith("__DONE__")) {
      const stopped = line.includes("exit=-");
      const success = line.includes("exit=0");
      state.solveStatus = stopped
        ? '<span class="badge badge-yellow">Stopped</span>'
        : success
          ? '<span class="badge badge-green">Done</span>'
          : '<span class="badge badge-red">Failed</span>';
      const el = document.getElementById("solve-status");
      if (el) el.innerHTML = state.solveStatus;
      _solveFinished();
      solveEventSource.close();
      if (success) loadSeasons();
    } else {
      state.solveLog += line + "\n";
      const lb = document.getElementById("log-box");
      if (lb) { lb.textContent = state.solveLog; lb.scrollTop = lb.scrollHeight; }
    }
  };
  solveEventSource.onerror = () => {
    state.solveStatus = '<span class="badge badge-red">Connection lost</span>';
    const el = document.getElementById("solve-status");
    if (el) el.innerHTML = state.solveStatus;
    _solveFinished();
  };
}

async function stopSolve() {
  const division = document.getElementById("solve-division")?.value || "";
  const stopBtn = document.getElementById("btn-stop-solve");
  if (stopBtn) { stopBtn.disabled = true; stopBtn.textContent = "Stopping…"; }
  try {
    const qs = division ? `?division=${encodeURIComponent(division)}` : "";
    await api("POST", `/seasons/${state.currentYear}/solve/stop${qs}`);
  } catch (e) {
    alert("Could not stop solver: " + e.message);
    if (stopBtn) { stopBtn.disabled = false; stopBtn.textContent = "Stop"; }
  }
}

let diagEventSource = null;

async function stopDiagnose() {
  const stopBtn = document.getElementById("btn-stop-diagnose");
  if (stopBtn) { stopBtn.disabled = true; stopBtn.textContent = "Stopping…"; }
  try {
    await api("POST", `/seasons/${state.currentYear}/diagnose/stop?mode=${state.diagMode}`);
  } catch (e) {
    alert("Could not stop diagnostic: " + e.message);
    if (stopBtn) { stopBtn.disabled = false; stopBtn.textContent = "Stop"; }
  }
}

async function setDiagMode(mode) {
  if (state.diagMode === mode) return;
  state.diagMode = mode;
  Object.keys(_diagData).forEach(k => delete _diagData[k]);
  state.diagStatus = "idle";
  // Update button styles in-place — don't re-render the whole tab (would clear solve log)
  const skipBtn = document.getElementById("btn-mode-skip");
  const incBtn  = document.getElementById("btn-mode-inc");
  if (skipBtn) { skipBtn.style.background = mode === "skip" ? "#2563eb" : "#fff"; skipBtn.style.color = mode === "skip" ? "#fff" : "#495057"; }
  if (incBtn)  { incBtn.style.background  = mode === "incremental" ? "#2563eb" : "#fff"; incBtn.style.color = mode === "incremental" ? "#fff" : "#495057"; }
  const diagResults = document.getElementById("diag-results");
  if (diagResults) diagResults.innerHTML = "";
  const diagStatus = document.getElementById("diag-status");
  if (diagStatus) diagStatus.innerHTML = "";
  await loadDiagnosticState();
}

// { division → { test → result } }
const _diagData = {};
let _liveLog = null; // { division, test, log } — most recent live log event

function _updateLiveLogPanel() {
  const el = document.getElementById("diag-live-log");
  if (!el) return;
  if (!_liveLog) { el.style.display = "none"; return; }
  el.style.display = "block";
  const divLabel = _liveLog.division === "__all__" ? "All Divisions" : _liveLog.division;
  el.innerHTML = `
    <div style="font-size:12px;font-weight:600;margin-bottom:4px;color:#2563eb">
      ⟳ Running: ${divLabel} — ${_liveLog.test}
    </div>
    <pre style="font-size:11px;line-height:1.4;max-height:180px;overflow-y:auto;margin:0;white-space:pre-wrap;word-break:break-all">${_liveLog.log.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")}</pre>`;
}

async function startDiagnose(allOnly = false) {
  const btn = document.getElementById("btn-diagnose");
  const btnAll = document.getElementById("btn-diagnose-all");
  const statusEl = document.getElementById("diag-status");
  const resultsEl = document.getElementById("diag-results");
  if (btn) btn.disabled = true;
  if (btnAll) btnAll.disabled = true;
  const stopBtn = document.getElementById("btn-stop-diagnose");
  if (stopBtn) stopBtn.style.display = "";
  state.diagStatus = "running";
  statusEl.innerHTML = '<span class="badge badge-yellow">Running…</span>';
  Object.keys(_diagData).forEach(k => delete _diagData[k]);
  _liveLog = null;
  resultsEl.innerHTML = '<div class="text-sm" style="color:#6c757d">Starting…</div>';

  try { await api("POST", `/seasons/${state.currentYear}/diagnose`, { mode: state.diagMode, all_only: allOnly, consec_buffer: state.consecBuffer ?? 6, min_gap: state.minGap ?? 3 }); }
  catch (e) {
    statusEl.innerHTML = `<span class="badge badge-red">${e.message}</span>`;
    if (btn) btn.disabled = false;
    if (btnAll) btnAll.disabled = false;
    return;
  }

  _connectDiagStream();
}

function _connectDiagStream() {
  if (diagEventSource) diagEventSource.close();
  diagEventSource = new EventSource(`/api/seasons/${state.currentYear}/diagnose/stream?mode=${state.diagMode}`);
  diagEventSource.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    const statusEl = document.getElementById("diag-status");
    const resultsEl = document.getElementById("diag-results");
    const btn = document.getElementById("btn-diagnose");
    if (data.__done__ || data.error) {
      if (statusEl) statusEl.innerHTML = data.error
        ? `<span class="badge badge-red">${data.error}</span>`
        : data.status === "interrupted"
          ? '<span class="badge badge-red">Interrupted</span>'
          : '<span class="badge badge-green">Done</span>';
      state.diagStatus = data.error ? "interrupted" : (data.status || "done");
      if (btn) btn.disabled = false;
      const btnAllEl = document.getElementById("btn-diagnose-all");
      if (btnAllEl) btnAllEl.disabled = false;
      const stopBtnEl = document.getElementById("btn-stop-diagnose");
      if (stopBtnEl) { stopBtnEl.style.display = "none"; stopBtnEl.disabled = false; stopBtnEl.textContent = "Stop"; }
      _liveLog = null;
      _updateLiveLogPanel();
      diagEventSource.close();
      return;
    }
    if (!data.division || !data.test) return;
    if (!_diagData[data.division]) _diagData[data.division] = {};
    if (data.type === "started") {
      _diagData[data.division][data.test] = { running: true };
    } else if (data.type === "log") {
      const existing = _diagData[data.division][data.test] || {};
      _diagData[data.division][data.test] = { ...existing, running: true, log: data.log };
      _liveLog = { division: data.division, test: data.test, log: data.log };
      _updateLiveLogPanel();
    } else {
      // type === "result" or legacy (no type)
      _diagData[data.division][data.test] = data;
      if (_liveLog && _liveLog.division === data.division && _liveLog.test === data.test) {
        _liveLog = null;
        _updateLiveLogPanel();
      }
    }
    if (resultsEl) renderDiagTable(resultsEl);
  };
  diagEventSource.onerror = () => {
    const statusEl = document.getElementById("diag-status");
    const btn = document.getElementById("btn-diagnose");
    const btnAllEl = document.getElementById("btn-diagnose-all");
    if (statusEl) statusEl.innerHTML = '<span class="badge badge-red">Connection lost</span>';
    if (btn) btn.disabled = false;
    if (btnAllEl) btnAllEl.disabled = false;
    diagEventSource.close();
  };
}

function renderDiagTable(el) {
  // Both modes use CONSTRAINT_GROUPS — same labels, same grouping
  const testLabels = { "all constraints": "None" };
  const testTitles = { "all constraints": "Skip nothing — all constraints applied (baseline)" };
  CONSTRAINT_GROUPS.forEach(g => {
    testLabels[`add: ${g.key}`]  = g.key;
    testLabels[`skip: ${g.key}`] = g.key;
    testTitles[`add: ${g.key}`]  = g.title;
    testTitles[`skip: ${g.key}`] = g.title;
  });
  const tests = state.diagMode === "incremental"
    ? CONSTRAINT_GROUPS.map(g => `add: ${g.key}`)
    : ["all constraints", ...CONSTRAINT_GROUPS.map(g => `skip: ${g.key}`)];

  const allKeys = Object.keys(_diagData);
  if (!allKeys.length) return;
  // Sort individual divisions alphabetically, pin __all__ row to bottom
  const divisions = [
    ...allKeys.filter(d => d !== "__all__").sort(),
    ...allKeys.filter(d => d === "__all__"),
  ];

  const cols = tests.map(t => `<th style="padding:4px 6px;font-size:11px;font-weight:600;white-space:nowrap;text-align:center;min-width:52px;writing-mode:vertical-rl;transform:rotate(180deg);height:90px" title="${testTitles[t] || t}">${testLabels[t] || t}</th>`).join("");

  const rows = divisions.map(div => {
    const isAll = div === "__all__";
    const divLabel = isAll ? "All Divisions" : div;
    const rowStyle = isAll ? "background:#f0f4ff;font-weight:700;border-bottom:2px solid #c7d2fe" : "";
    const cells = tests.map(t => {
      const r = _diagData[div]?.[t];
      if (!r) return `<td style="padding:4px 6px;text-align:center;color:#dee2e6;font-size:11px">…</td>`;
      if (r.running && !r.feasible && r.log === undefined) {
        // Started but no result yet — show spinner
        return `<td style="padding:4px 6px;text-align:center;background:#eff6ff;color:#2563eb;font-size:13px" title="Running…">⟳</td>`;
      }
      if (r.running) {
        // Has live log — show animated spinner, clickable
        const divE = div.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
        const tE   = t.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
        return `<td style="padding:4px 6px;text-align:center;background:#eff6ff;color:#2563eb;font-size:13px;cursor:pointer" title="Running — click for live log" onclick="showDiagLog('${divE}','${tE}')">⟳</td>`;
      }
      const timedOut = r.log?.startsWith("⏱");
      const bg = r.feasible ? "#d1fae5" : timedOut ? "#fff3cd" : "#fee2e2";
      const color = r.feasible ? "#065f46" : timedOut ? "#856404" : "#991b1b";
      const text = r.feasible ? "✓" : timedOut ? "⏱" : "✗";
      const divE = div.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
      const tE   = t.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
      return `<td style="padding:4px 6px;text-align:center;background:${bg};color:${color};font-size:13px;font-weight:700;cursor:pointer" title="${r.time}s — click for log" onclick="showDiagLog('${divE}','${tE}')">${text}</td>`;
    }).join("");
    return `<tr style="${rowStyle}"><td style="padding:4px 8px;font-size:12px;white-space:nowrap;border-right:1px solid #dee2e6">${divLabel}</td>${cells}</tr>`;
  }).join("");

  el.innerHTML = `
    <div style="overflow-x:auto">
      <table style="border-collapse:collapse;font-size:12px">
        <thead><tr style="background:#f8f9fa;vertical-align:bottom">
          <th style="padding:4px 8px;text-align:left;font-weight:600;border-right:1px solid #dee2e6;vertical-align:middle">Division</th>
          ${cols}
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    <div style="margin-top:8px;font-size:11px;color:#6c757d">✓ feasible &nbsp;✗ infeasible &nbsp;⟳ running &nbsp;· Click any cell to see the solver log.</div>
    <div id="diag-live-log" style="display:none;margin-top:12px;padding:10px 12px;background:#f0f4ff;border:1px solid #c7d2fe;border-radius:6px;font-family:monospace"></div>`;
}

function colorizeLog(text) {
  return text.split("\n").map(line => {
    const escaped = line.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
    if (/No solution found/i.test(line))
      return `<span style="color:#991b1b;font-weight:700">${escaped}</span>`;
    if (/FEASIBLE\s*—|Solution found/i.test(line))
      return `<span style="color:#065f46;font-weight:700">${escaped}</span>`;
    return escaped;
  }).join("\n");
}

function showDiagLog(division, test) {
  const r = _diagData[division]?.[test];
  if (!r) return;
  document.getElementById("diag-modal")?.remove();

  const modal = document.createElement("div");
  modal.id = "diag-modal";
  modal.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:2000;display:flex;align-items:center;justify-content:center";
  modal.onclick = (e) => { if (e.target === modal) modal.remove(); };

  const isRunning = r.running && !r.feasible && r.log !== undefined;
  const feasColor = isRunning ? "#2563eb" : r.feasible ? "#065f46" : "#991b1b";
  const feasBg    = isRunning ? "#eff6ff" : r.feasible ? "#d1fae5" : "#fee2e2";
  const feasText  = isRunning ? "⟳ RUNNING" : r.feasible ? "✓ FEASIBLE" : "✗ INFEASIBLE";

  // Parse skip constraints from test name e.g. "skip: gap,distribution"
  const skipMatch = test.match(/^skip:\s*(.+)$/);
  const skipConstraints = skipMatch ? skipMatch[1].split(",").map(s => s.trim()) : [];

  modal.innerHTML = `
    <div style="background:#fff;border-radius:8px;box-shadow:0 8px 32px rgba(0,0,0,.2);width:min(720px,95vw);max-height:85vh;display:flex;flex-direction:column">
      <div style="padding:14px 16px;border-bottom:1px solid #e9ecef;display:flex;justify-content:space-between;align-items:flex-start">
        <div>
          <div style="font-weight:700;font-size:14px">${division.replace(/</g,'&lt;')}</div>
          <div style="font-size:12px;color:#6c757d;margin-top:2px">${test} &nbsp;·&nbsp; ${r.time}s</div>
        </div>
        <div style="display:flex;align-items:center;gap:10px">
          <span style="font-size:13px;font-weight:700;padding:3px 10px;border-radius:4px;background:${feasBg};color:${feasColor}">${feasText}</span>
          <button onclick="document.getElementById('diag-modal').remove()" style="background:none;border:none;font-size:18px;cursor:pointer;color:#6c757d;line-height:1">×</button>
        </div>
      </div>
      <pre id="diag-log-pre" style="padding:14px 16px;margin:0;font-size:12px;overflow:auto;flex:1;white-space:pre-wrap;font-family:monospace;background:#f8f9fa">${colorizeLog(r.log||'(no log)')}</pre>
    </div>`;
  document.body.appendChild(modal);
}


// ---------------------------------------------------------------------------
// Results tab
// ---------------------------------------------------------------------------
function renderResultsTab() {
  const sel = (id, label, placeholder) =>
    `<select id="${id}" onchange="renderFixtureTable()" style="padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;max-width:200px">
       <option value="">${placeholder}</option>
     </select>`;
  return `
    <div id="solving-banner-results" style="display:none;background:#fef9c3;border:1px solid #fde047;border-radius:6px;padding:8px 14px;margin-bottom:12px;font-size:13px;color:#854d0e">
      ⏳ Solver is still running — results shown are from the latest completed phase and will update automatically.
    </div>
    <div class="card">
      <div class="card-title">Results</div>
      <div style="display:flex;gap:8px;margin-bottom:8px;flex-wrap:wrap;align-items:center">
        ${sel("results-div-sel",    "Division",  "All divisions")}
        ${sel("results-ground-sel", "Ground",    "All grounds")}
        ${sel("results-club-sel",   "Club",      "All clubs")}
        ${sel("results-team-sel",   "Team",      "All teams")}
        ${sel("results-home-sel",   "Home team", "Any home")}
        ${sel("results-away-sel",   "Away team", "Any away")}
        <input id="results-search" type="text" placeholder="Search…" oninput="renderFixtureTable()"
          style="padding:4px 10px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;width:160px">
        <button onclick="clearResultsFilters()" class="btn" style="font-size:12px;padding:4px 10px">Clear</button>
        <span id="results-count" class="text-sm" style="color:#6c757d"></span>
        <a href="/api/seasons/${state.currentYear}/results/download" class="btn btn-primary" style="margin-left:auto">
          Download CSV
        </a>
      </div>
      <div id="results-generated" style="font-size:12px;color:#6c757d;margin-bottom:8px"></div>
      <div id="results-table">Loading…</div>
    </div>
  `;
}

let _fixtureData = [];
let _fixtureSort = { col: "Date", dir: 1 };

function _clubOf(teamName) {
  // "Burwell and Exning CC - 1st XI" → "Burwell and Exning CC"
  const idx = teamName.lastIndexOf(" - ");
  return idx > 0 ? teamName.slice(0, idx) : teamName;
}

function _populateSel(id, values) {
  const sel = document.getElementById(id);
  if (!sel) return;
  const cur = sel.value;
  while (sel.options.length > 1) sel.remove(1);
  values.forEach(v => { const o = document.createElement("option"); o.value = v; o.textContent = v; sel.appendChild(o); });
  if (values.includes(cur)) sel.value = cur;
}

function clearResultsFilters() {
  ["results-div-sel","results-ground-sel","results-club-sel","results-team-sel","results-home-sel","results-away-sel"].forEach(id => {
    const el = document.getElementById(id); if (el) el.value = "";
  });
  const s = document.getElementById("results-search"); if (s) s.value = "";
  renderFixtureTable();
}

async function loadResultsSummary() {
  const el = document.getElementById("results-table");
  if (!el) return;
  try {
    const [res, st] = await Promise.all([
      api("GET", `/seasons/${state.currentYear}/results/fixtures`),
      api("GET", `/seasons/${state.currentYear}/solve/status`).catch(() => null),
    ]);
    if (st !== null) {
      const banner = document.getElementById("solving-banner-results");
      if (banner) banner.style.display = st.status === "running" ? "" : "none";
      if (st.status === "running" && !resultsPollTimer)
        resultsPollTimer = setInterval(() => loadResultsSummary(), 10000);
      if (st.status !== "running" && resultsPollTimer)
        { clearInterval(resultsPollTimer); resultsPollTimer = null; }
    }
    if (!res.available || !res.fixtures.length) {
      el.textContent = "No results yet — run the solver first.";
      return;
    }
    _fixtureData = res.fixtures;
    _fixtureSort = { col: "Date", dir: 1 };
    const genEl = document.getElementById("results-generated");
    if (genEl) genEl.textContent = res.generated_at ? `Generated: ${new Date(res.generated_at).toLocaleString()}` : "";
    const divs    = [...new Set(res.fixtures.map(r => r.Division))].sort();
    const grounds = [...new Set(res.fixtures.map(r => r.Ground).filter(Boolean))].sort();
    const clubs   = [...new Set(res.fixtures.flatMap(r => [_clubOf(r.Home||""), _clubOf(r.Away||"")]).filter(Boolean))].sort();
    const teams   = [...new Set(res.fixtures.flatMap(r => [r.Home||"", r.Away||""]).filter(Boolean))].sort();
    _populateSel("results-div-sel",    divs);
    _populateSel("results-ground-sel", grounds);
    _populateSel("results-club-sel",   clubs);
    _populateSel("results-team-sel",   teams);
    renderFixtureTable();
  } catch (e) {
    el.textContent = "Could not load results.";
  }
}

function sortFixtures(col) {
  if (_fixtureSort.col === col) {
    _fixtureSort.dir *= -1;
  } else {
    _fixtureSort = { col, dir: 1 };
  }
  renderFixtureTable();
}

function _applyFilters(data, { div, ground, club, team, home, away, search }) {
  let rows = data;
  if (div)    rows = rows.filter(r => r.Division === div);
  if (ground) rows = rows.filter(r => r.Ground === ground);
  if (club)   rows = rows.filter(r => _clubOf(r.Home||"") === club || _clubOf(r.Away||"") === club);
  if (team)   rows = rows.filter(r => r.Home === team || r.Away === team);
  if (home)   rows = rows.filter(r => r.Home === home);
  if (away)   rows = rows.filter(r => r.Away === away);
  if (search) rows = rows.filter(r =>
    ["Home","Away","Ground","Division","Date"].some(k => (r[k]||"").toLowerCase().includes(search))
  );
  return rows;
}

function renderFixtureTable() {
  const divFilter    = document.getElementById("results-div-sel")?.value    || "";
  const groundFilter = document.getElementById("results-ground-sel")?.value || "";
  const clubFilter   = document.getElementById("results-club-sel")?.value   || "";
  const teamFilter   = document.getElementById("results-team-sel")?.value   || "";
  const homeFilter   = document.getElementById("results-home-sel")?.value   || "";
  const awayFilter   = document.getElementById("results-away-sel")?.value   || "";
  const search = (document.getElementById("results-search")?.value || "").toLowerCase();
  const el = document.getElementById("results-table");
  if (!el) return;

  const active = { div: divFilter, ground: groundFilter, club: clubFilter, team: teamFilter, home: homeFilter, away: awayFilter, search };

  // Cascade: repopulate each dropdown from data filtered by all OTHER active filters
  const withoutDiv    = _applyFilters(_fixtureData, { ...active, div: "" });
  const withoutGround = _applyFilters(_fixtureData, { ...active, ground: "" });
  const withoutClub   = _applyFilters(_fixtureData, { ...active, club: "" });
  const withoutTeam   = _applyFilters(_fixtureData, { ...active, team: "" });
  const withoutHome   = _applyFilters(_fixtureData, { ...active, home: "" });
  const withoutAway   = _applyFilters(_fixtureData, { ...active, away: "" });

  _populateSel("results-div-sel",    [...new Set(withoutDiv.map(r => r.Division))].sort());
  _populateSel("results-ground-sel", [...new Set(withoutGround.map(r => r.Ground).filter(Boolean))].sort());
  _populateSel("results-club-sel",   [...new Set(withoutClub.flatMap(r => [_clubOf(r.Home||""), _clubOf(r.Away||"")]).filter(Boolean))].sort());
  _populateSel("results-team-sel",   [...new Set(withoutTeam.flatMap(r => [r.Home||"", r.Away||""]).filter(Boolean))].sort());
  _populateSel("results-home-sel",   [...new Set(withoutHome.map(r => r.Home).filter(Boolean))].sort());
  _populateSel("results-away-sel",   [...new Set(withoutAway.map(r => r.Away).filter(Boolean))].sort());

  // Restore selections (repopulate clears them)
  if (divFilter)    document.getElementById("results-div-sel").value    = divFilter;
  if (groundFilter) document.getElementById("results-ground-sel").value = groundFilter;
  if (clubFilter)   document.getElementById("results-club-sel").value   = clubFilter;
  if (teamFilter)   document.getElementById("results-team-sel").value   = teamFilter;
  if (homeFilter)   document.getElementById("results-home-sel").value   = homeFilter;
  if (awayFilter)   document.getElementById("results-away-sel").value   = awayFilter;

  let rows = _applyFilters(_fixtureData, active);

  // Sort
  const { col, dir } = _fixtureSort;
  rows = [...rows].sort((a, b) => {
    const av = (a[col] || "").toLowerCase(), bv = (b[col] || "").toLowerCase();
    return av < bv ? -dir : av > bv ? dir : 0;
  });

  const countEl = document.getElementById("results-count");
  if (countEl) countEl.textContent = `${rows.length} fixture${rows.length !== 1 ? "s" : ""}`;

  if (!rows.length) { el.innerHTML = "<p class='text-sm' style='color:#6c757d'>No fixtures match.</p>"; return; }

  const cols = ["Date", "Division", "Home", "Away", "Ground", "Time"];
  const thStyle = "padding:7px 10px;text-align:left;white-space:nowrap;cursor:pointer;user-select:none";
  const arrow = c => _fixtureSort.col === c ? (_fixtureSort.dir === 1 ? " ▲" : " ▼") : " ⇅";

  el.innerHTML = `
    <div style="overflow-x:auto">
      <table style="width:100%;border-collapse:collapse;font-size:13px">
        <thead>
          <tr style="background:#f8f9fa;border-bottom:2px solid #dee2e6">
            ${cols.map(c => `<th style="${thStyle}" onclick="sortFixtures('${c}')">${c}<span style="color:#adb5bd;font-size:11px">${arrow(c)}</span></th>`).join("")}
          </tr>
        </thead>
        <tbody>
          ${rows.map((r, i) => `
            <tr style="border-bottom:1px solid #f0f0f0;background:${i % 2 === 0 ? "#fff" : "#fafafa"}">
              <td style="padding:6px 10px;white-space:nowrap">${r.Date || ""}</td>
              <td style="padding:6px 10px">${r.Division || ""}</td>
              <td style="padding:6px 10px;font-weight:500">${r.Home || ""}</td>
              <td style="padding:6px 10px">${r.Away || ""}</td>
              <td style="padding:6px 10px;color:#6c757d">${r.Ground || ""}</td>
              <td style="padding:6px 10px;white-space:nowrap;color:#6c757d">${r.Time || ""}</td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>`;
}

// ---------------------------------------------------------------------------
// Quality tab
// ---------------------------------------------------------------------------
function renderQualityTab() {
  return `
    <div id="solving-banner-quality" style="display:none;background:#fef9c3;border:1px solid #fde047;border-radius:6px;padding:8px 14px;margin-bottom:12px;font-size:13px;color:#854d0e">
      ⏳ Solver is still running — results shown are from the latest completed phase and will update automatically.
    </div>
    <div class="card">
      <div class="card-title">Schedule Quality</div>
      <p class="text-sm" style="margin-bottom:12px">
        Home-or-away-consecutives per team, and home-away-pair gap (weeks) between the two legs for every pair.
      </p>
      <div id="quality-content">Loading…</div>
    </div>
  `;
}

async function loadQuality(silent = false) {
  const el = document.getElementById("quality-content");
  if (!el) return;
  try {
    const [res, st] = await Promise.all([
      api("GET", `/seasons/${state.currentYear}/results/quality`),
      api("GET", `/seasons/${state.currentYear}/solve/status`).catch(() => null),
    ]);
    if (st !== null) {
      const banner = document.getElementById("solving-banner-quality");
      if (banner) banner.style.display = st.status === "running" ? "" : "none";
      if (st.status === "running" && !qualityPollTimer)
        qualityPollTimer = setInterval(() => loadQuality(true), 10000);
      if (st.status !== "running" && qualityPollTimer)
        { clearInterval(qualityPollTimer); qualityPollTimer = null; }
    }
    if (!res.available) {
      if (!silent) el.textContent = "No results yet — run the solver first.";
      return;
    }

    const divNames = Object.keys(res.divisions).sort();
    const prevSel = document.getElementById("quality-div-sel")?.value;
    const genAt = res.generated_at ? `<span style="font-size:12px;color:#6c757d">Generated: ${new Date(res.generated_at).toLocaleString()}</span>` : "";
    // --- Critical issues table ---
    const clubIdles = (res.club_idles || []);

    // Bad consecutive (H≥4 or A≥4) across all divisions (excluding Onyx and constraint-forced runs)
    const badConsec = [];
    for (const [div, divData] of Object.entries(res.divisions)) {
      if (div.includes("Onyx")) continue;
      for (const ts of divData.team_stats) {
        const badH = ts.home_cons >= 4 && ts.home_cons > (ts.min_h || 0);
        const badA = ts.away_cons >= 4 && ts.away_cons > (ts.min_a || 0);
        if (badH || badA)
          badConsec.push({div, team: ts.team, h: ts.home_cons, a: ts.away_cons});
      }
    }
    badConsec.sort((a,b) => Math.max(b.h,b.a) - Math.max(a.h,a.a));

    // 0W free gaps (adjacent free dates) across all divisions
    const zeroGaps = [];
    for (const [div, divData] of Object.entries(res.divisions)) {
      for (const ts of divData.team_stats) {
        if (ts.free_gaps && ts.free_gaps.some(g => g === 0))
          zeroGaps.push({div, team: ts.team, gaps: ts.free_gaps});
      }
    }

    const critSections = [];

    if (clubIdles.length) {
      const rows = clubIdles.map(ci => {
        const xis = ci.teams.map(t => t.replace(/^.*? - /, "")).join(" + ");
        return `<tr>
          <td style="padding:3px 8px;font-size:12px;white-space:nowrap">${ci.club}</td>
          <td style="padding:3px 8px;font-size:12px;white-space:nowrap;color:#6c757d">${ci.date}</td>
          <td style="padding:3px 8px;font-size:12px">${xis}</td>
        </tr>`;
      }).join("");
      critSections.push(`<div style="margin-bottom:14px">
        <div style="font-size:12px;font-weight:700;margin-bottom:4px;color:#991b1b">Club idle days</div>
        <table style="border-collapse:collapse;border:1px solid #fca5a5">
          <thead><tr style="background:#fee2e2"><th style="padding:3px 8px;font-size:11px;text-align:left">Club</th><th style="padding:3px 8px;font-size:11px;text-align:left">Date</th><th style="padding:3px 8px;font-size:11px;text-align:left">Teams free</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`);
    }

    if (badConsec.length) {
      const rows = badConsec.map(r => `<tr>
        <td style="padding:3px 8px;font-size:12px;white-space:nowrap">${r.team}</td>
        <td style="padding:3px 8px;font-size:11px;color:#6c757d;white-space:nowrap">${r.div}</td>
        <td style="padding:3px 8px;font-size:12px;text-align:center;background:#b91c1c;color:#fff;font-weight:700">${r.h}</td>
        <td style="padding:3px 8px;font-size:12px;text-align:center;background:#b91c1c;color:#fff;font-weight:700">${r.a}</td>
      </tr>`).join("");
      critSections.push(`<div style="margin-bottom:14px">
        <div style="font-size:12px;font-weight:700;margin-bottom:4px;color:#991b1b">Bad consecutive (≥4)</div>
        <table style="border-collapse:collapse;border:1px solid #fca5a5">
          <thead><tr style="background:#fee2e2"><th style="padding:3px 8px;font-size:11px;text-align:left">Team</th><th style="padding:3px 8px;font-size:11px;text-align:left">Division</th><th style="padding:3px 8px;font-size:11px">H cons</th><th style="padding:3px 8px;font-size:11px">A cons</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`);
    }

    if (zeroGaps.length) {
      const rows = zeroGaps.map(r => {
        const gapsHtml = r.gaps.map(g => `<span style="color:${g===0?"#991b1b":g>=6?"#065f46":"#78350f"};font-weight:${g===0?700:400}">${g}w</span>`).join(" · ");
        return `<tr>
          <td style="padding:3px 8px;font-size:12px;white-space:nowrap">${r.team}</td>
          <td style="padding:3px 8px;font-size:11px;color:#6c757d;white-space:nowrap">${r.div}</td>
          <td style="padding:3px 8px;font-size:12px">${gapsHtml}</td>
        </tr>`;
      }).join("");
      critSections.push(`<div style="margin-bottom:14px">
        <div style="font-size:12px;font-weight:700;margin-bottom:4px;color:#991b1b">Adjacent free dates (0w gap)</div>
        <table style="border-collapse:collapse;border:1px solid #fca5a5">
          <thead><tr style="background:#fee2e2"><th style="padding:3px 8px;font-size:11px;text-align:left">Team</th><th style="padding:3px 8px;font-size:11px;text-align:left">Division</th><th style="padding:3px 8px;font-size:11px;text-align:left">Free gaps</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`);
    }

    let critHtml = "";
    if (critSections.length) {
      critHtml = `<div style="margin-bottom:20px;padding:12px 16px;border:1px solid #fca5a5;border-radius:6px;background:#fff5f5">
        <div style="font-size:13px;font-weight:700;margin-bottom:12px;color:#7f1d1d">Critical issues</div>
        ${critSections.join("")}
      </div>`;
    }

    let html = `<div style="margin-bottom:8px">${genAt}</div>
    ${critHtml}
    <div style="margin-bottom:12px">
      <label style="font-size:13px;font-weight:600">Division: </label>
      <select id="quality-div-sel" onchange="showQualityDiv()" style="padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px">
        ${divNames.map(d => `<option value="${d.replace(/"/g,'&quot;')}"${d === prevSel ? " selected" : ""}>${d}</option>`).join("")}
      </select>
    </div>
    <div id="quality-div-content"></div>`;
    el.innerHTML = html;
    window._qualityData = res.divisions;
    showQualityDiv();
  } catch(e) {
    if (!silent) el.textContent = "Could not load quality data: " + e;
  }
}

function showQualityDiv() {
  const sel = document.getElementById("quality-div-sel");
  const el  = document.getElementById("quality-div-content");
  if (!sel || !el || !window._qualityData) return;
  const div = window._qualityData[sel.value];
  if (!div) return;

  const consBg  = n => n >= 4 ? "#b91c1c" : n === 3 ? "#fca5a5" : n === 2 ? "#fff3cd" : "#d1fae5";
  const consCol = n => n >= 4 ? "#fff" : "#000";

  // --- Gap table ---
  const maxGap = Math.max(...div.pairs.map(p => p.gap_weeks));
  const gapRows = div.pairs.map(p => {
    const bg = p.gap_weeks <= 3 ? "#fee2e2" : p.gap_weeks <= 6 ? "#fff3cd" : "#d1fae5";
    const a = p.team_a;
    const b = p.team_b;
    return `<tr>
      <td style="padding:4px 8px;font-size:12px;white-space:nowrap">${a}</td>
      <td style="padding:4px 8px;font-size:12px;white-space:nowrap">${b}</td>
      <td style="padding:4px 8px;font-size:11px;color:#6c757d">${p.leg_ab_date}</td>
      <td style="padding:4px 8px;font-size:11px;color:#6c757d">${p.leg_ba_date}</td>
      <td style="padding:4px 8px;text-align:center;background:${bg};font-weight:600">${p.gap_weeks}w</td>
    </tr>`;
  }).join("");

  // --- Pattern table ---
  const allDates = div.all_dates || [];
  const fmtDt = d => { const [,m,day] = d.split("/"); return ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][+m-1] + +day; };

  function _runLens(pattern) {
    // Free weeks don't break a run; only the opposite type does.
    const lens = {};
    for (const role of ["H","A"]) {
      let count = 0, spanDates = [];
      for (const d of allDates) {
        const p = pattern[d];
        if (p === role) { count++; spanDates.push(d); }
        else if (p) { spanDates.forEach(sd => { lens[sd] = count; }); count = 0; spanDates = []; }
      }
      spanDates.forEach(sd => { lens[sd] = count; });
    }
    return lens;
  }

  const patternRows = div.team_stats.map(ts => {
    const rl = _runLens(ts.pattern);
    const cells = allDates.map(d => {
      const type = ts.pattern[d];
      if (!type) return `<td style="text-align:center;padding:2px 3px;font-size:11px;color:#adb5bd;background:#f8f9fa">_</td>`;
      const n = rl[d] || 1;
      return `<td style="text-align:center;padding:2px 3px;font-size:11px;font-weight:600;background:${consBg(n)};color:${consCol(n)}">${type}</td>`;
    }).join("");
    const gapsHtml = ts.free_gaps && ts.free_gaps.length
      ? ts.free_gaps.map(g => `<span style="color:${g>=6?"#065f46":g>=3?"#78350f":"#991b1b"};font-weight:${g>=6?700:400}">${g}w</span>`).join(" · ")
      : `<span style="color:#adb5bd">—</span>`;
    return `<tr>
      <td style="padding:3px 8px;font-size:12px;white-space:nowrap;position:sticky;left:0;background:white;border-right:1px solid #dee2e6;z-index:1">${ts.team}</td>
      <td style="padding:3px 8px;text-align:center;font-size:12px;font-weight:600;border-right:1px solid #dee2e6;background:${consBg(ts.home_cons)};color:${consCol(ts.home_cons)}">${ts.home_cons}</td>
      <td style="padding:3px 8px;text-align:center;font-size:12px;font-weight:600;background:${consBg(ts.away_cons)};color:${consCol(ts.away_cons)}">${ts.away_cons}</td>
      <td style="padding:3px 8px;font-size:12px;white-space:nowrap;border-left:1px solid #dee2e6;border-right:1px solid #dee2e6">${gapsHtml}</td>
      ${cells}
    </tr>`;
  }).join("");

  const patternHdrs = allDates.map(d => `<th style="padding:2px 3px;font-size:10px;font-weight:500;min-width:30px;text-align:center;white-space:nowrap">${fmtDt(d)}</th>`).join("");

  el.innerHTML = `
    <div style="margin-bottom:20px">
      <div style="font-size:13px;font-weight:700;margin-bottom:6px">Home/Away Pattern</div>
      <div style="font-size:11px;color:#6c757d;margin-bottom:8px">
        Cell colour = effective consecutive run length &nbsp;·&nbsp;
        <span style="background:#d1fae5;padding:1px 6px;border-radius:3px">1</span>
        <span style="background:#fff3cd;padding:1px 6px;border-radius:3px;margin-left:3px">2</span>
        <span style="background:#fca5a5;padding:1px 6px;border-radius:3px;margin-left:3px">3</span>
        <span style="background:#b91c1c;color:#fff;padding:1px 6px;border-radius:3px;margin-left:3px">4+</span>
        &nbsp;·&nbsp; Free gaps: <span style="color:#065f46;font-weight:700">6w+</span> good &nbsp;<span style="color:#78350f">3–5w</span> ok &nbsp;<span style="color:#991b1b">≤2w</span> close
      </div>
      <div style="overflow-x:auto;border:1px solid #dee2e6;border-radius:4px">
        <table style="border-collapse:collapse;font-size:12px">
          <thead><tr style="background:#f8f9fa">
            <th style="padding:3px 8px;text-align:left;position:sticky;left:0;background:#f8f9fa;border-right:1px solid #dee2e6;white-space:nowrap;z-index:1">Team</th>
            <th style="padding:3px 8px;text-align:center;white-space:nowrap;border-right:1px solid #dee2e6">H cons</th>
            <th style="padding:3px 8px;text-align:center;white-space:nowrap">A cons</th>
            <th style="padding:3px 8px;white-space:nowrap;border-left:1px solid #dee2e6;border-right:1px solid #dee2e6">Free gaps</th>
            ${patternHdrs}
          </tr></thead>
          <tbody>${patternRows}</tbody>
        </table>
      </div>
    </div>
    <div>
      <div style="font-size:13px;font-weight:700;margin-bottom:6px">Home-away-pair gap (sorted worst first)</div>
      <div style="font-size:11px;color:#6c757d;margin-bottom:8px">
        <span style="background:#fee2e2;padding:1px 6px;border-radius:3px;margin-right:4px">≤3w</span>close
        <span style="background:#fff3cd;padding:1px 6px;border-radius:3px;margin:0 4px">4–6w</span>ok
        <span style="background:#d1fae5;padding:1px 6px;border-radius:3px;margin-left:4px">7w+</span>good
      </div>
      <table style="border-collapse:collapse;border:1px solid #dee2e6">
        <thead><tr style="background:#f8f9fa">
          <th style="padding:4px 8px;font-size:12px;text-align:left">Home</th>
          <th style="padding:4px 8px;font-size:12px;text-align:left">Away</th>
          <th style="padding:4px 8px;font-size:12px">Leg 1</th>
          <th style="padding:4px 8px;font-size:12px">Leg 2</th>
          <th style="padding:4px 8px;font-size:12px">Gap</th>
        </tr></thead>
        <tbody>${gapRows}</tbody>
      </table>
    </div>`;
}

// ---------------------------------------------------------------------------
// Constraints analysis tab
// ---------------------------------------------------------------------------
function renderConstraintsTab() {
  return `
    <div class="card">
      <div class="card-title">Team Constraints Analysis</div>
      <p class="text-sm" style="margin-bottom:12px">
        Auto-derived minimum consecutive home/away runs based on each team's blocked dates.
        NP = No Play, NH = No Home, H = forced Home.
        <span style="background:#fee2e2;padding:1px 6px;border-radius:3px;margin-left:8px">≥ 5</span>
        <span style="background:#fff3cd;padding:1px 6px;border-radius:3px;margin-left:4px">3–4</span>
        <span style="background:#d1fae5;padding:1px 6px;border-radius:3px;margin-left:4px">1–2</span>
      </p>
      <div style="margin-bottom:10px;display:flex;gap:12px;align-items:center">
        <label style="font-size:13px;font-weight:600">Division:
          <select id="ca-div-sel" onchange="renderConstraintsTable()" style="margin-left:6px;padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px">
            <option value="">All</option>
          </select>
        </label>
        <label style="font-size:13px">
          <input type="checkbox" id="ca-constrained-only" onchange="renderConstraintsTable()" checked>
          Constrained teams only
        </label>
      </div>
      <div id="ca-content">Loading…</div>
    </div>
  `;
}

async function loadConstraintsAnalysis() {
  try {
    const k = state.consecBuffer ?? 6;
    const res = await api("GET", `/seasons/${state.currentYear}/teams/constraints-analysis?k=${k}`);
    window._caData = res;
    // Populate division filter
    const sel = document.getElementById("ca-div-sel");
    if (sel) {
      const divs = [...new Set(res.teams.map(t => t.division))].sort();
      sel.innerHTML = `<option value="">All</option>` + divs.map(d => `<option value="${d}">${d}</option>`).join("");
    }
    renderConstraintsTable();
  } catch(e) {
    const el = document.getElementById("ca-content");
    if (el) el.textContent = "Could not load: " + e;
  }
}

function renderConstraintsTable() {
  const el = document.getElementById("ca-content");
  if (!el || !window._caData) return;
  const { dates, teams } = window._caData;
  const divSel = document.getElementById("ca-div-sel")?.value || "";
  const constrainedOnly = document.getElementById("ca-constrained-only")?.checked;

  const SHORT = { "No Play": "NP", "No Home": "NH", "Off Request": "OR", "Home": "H" };
  const blocked_home = new Set(["No Play", "No Home", "Off Request"]);
  const blocked_away = new Set(["No Play", "Off Request"]);

  let rows = teams;
  if (divSel) rows = rows.filter(t => t.division === divSel);
  if (constrainedOnly) rows = rows.filter(t =>
    Object.values(t.dates).some(v => v && v !== "")
  );

  if (!rows.length) { el.innerHTML = "<p>No constrained teams in this division.</p>"; return; }

  const cBg = v => v >= 5 ? "#fee2e2" : v >= 3 ? "#fff3cd" : "#d1fae5";
  const cellBg = v => blocked_home.has(v) ? "#fee2e2" : v === "Home" ? "#dbeafe" : "";

  const header = `<tr style="background:#f8f9fa">
    <th style="padding:5px 8px;font-size:12px;text-align:left;white-space:nowrap;border:1px solid #dee2e6">Team</th>
    <th style="padding:5px 6px;font-size:11px;text-align:center;border:1px solid #dee2e6">Games</th>
    <th style="padding:5px 6px;font-size:11px;text-align:center;border:1px solid #dee2e6;background:#fef9c3" title="Max consecutive home games enforced by solver">H consec limit</th>
    <th style="padding:5px 6px;font-size:11px;text-align:center;border:1px solid #dee2e6;background:#f0fdf4" title="Max consecutive away games enforced by solver">A consec limit</th>
    ${dates.map(d => `<th style="padding:3px 4px;font-size:10px;text-align:center;border:1px solid #dee2e6;writing-mode:vertical-lr;min-width:22px">${d.slice(5)}</th>`).join("")}
  </tr>`;

  const tableRows = rows.map(t => `<tr>
    <td style="padding:4px 8px;font-size:12px;white-space:nowrap;border:1px solid #dee2e6">${t.team}</td>
    <td style="padding:4px 6px;font-size:12px;text-align:center;border:1px solid #dee2e6">${t.H_games}</td>
    <td style="padding:4px 6px;font-size:12px;text-align:center;font-weight:700;background:${cBg(t.limit_H_consec)};border:1px solid #dee2e6">${t.limit_H_consec}</td>
    <td style="padding:4px 6px;font-size:12px;text-align:center;font-weight:700;background:${cBg(t.limit_A_consec)};border:1px solid #dee2e6">${t.limit_A_consec}</td>
    ${dates.map(d => {
      const v = t.dates[d] || "";
      const bg = cellBg(v);
      return `<td style="padding:2px 3px;font-size:10px;text-align:center;${bg ? `background:${bg};` : ""}border:1px solid #dee2e6">${SHORT[v] || "·"}</td>`;
    }).join("")}
  </tr>`).join("");

  el.innerHTML = `<div style="overflow-x:auto"><table style="border-collapse:collapse;font-size:12px">
    <thead>${header}</thead>
    <tbody>${tableRows}</tbody>
  </table></div>`;
}

// ---------------------------------------------------------------------------
// Settings tab
// ---------------------------------------------------------------------------
let _settingsRoles = null;
let _settingsLocked = null;

function renderSettingsTab() {
  return `
    <div class="tab-section">

      <h3 style="font-size:15px;font-weight:600;margin-bottom:12px">User Roles</h3>
      <div style="display:flex;gap:12px;margin-bottom:20px;flex-wrap:wrap">
        <div style="flex:1;min-width:160px;background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px 14px">
          <div style="font-weight:600;font-size:13px;margin-bottom:4px">Admin</div>
          <div style="font-size:12px;color:#6c757d">Full access — setup, solve, edit constraints, view results, manage users</div>
        </div>
        <div style="flex:1;min-width:160px;background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px 14px">
          <div style="font-weight:600;font-size:13px;margin-bottom:4px">Constraint Editor</div>
          <div style="font-size:12px;color:#6c757d">Can edit constraints and view results. Cannot run solver or change setup.</div>
        </div>
        <div style="flex:1;min-width:160px;background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px 14px">
          <div style="font-weight:600;font-size:13px;margin-bottom:4px">Reader</div>
          <div style="font-size:12px;color:#6c757d">View-only access to results and quality tabs.</div>
        </div>
      </div>
      <div id="settings-roles-content" style="max-width:560px">Loading…</div>

      <hr style="border:none;border-top:1px solid #dee2e6;margin:28px 0">

      <h3 style="font-size:15px;font-weight:600;margin-bottom:4px">Locked Divisions</h3>
      <p style="font-size:12px;color:#6c757d;margin-bottom:14px">
        Fixtures in locked divisions are read from <code>partial_full.xlsx</code> / <code>partial.xlsx</code> / <code>partial.csv</code> and treated as hard constraints — the solver cannot change them. Use this for divisions whose schedule is already finalised (e.g. Onyx leagues).
      </p>
      <div id="settings-locked-content" style="max-width:560px">Loading…</div>

      <hr style="border:none;border-top:1px solid #dee2e6;margin:28px 0">

      <h3 style="font-size:15px;font-weight:600;margin-bottom:4px">Solver Defaults</h3>
      <p style="font-size:12px;color:#6c757d;margin-bottom:14px">These values pre-fill the solver parameters in the Solve tab. Changes are saved locally in your browser.</p>
      <div style="display:flex;flex-direction:column;gap:14px;max-width:400px">
        <label style="display:flex;align-items:center;justify-content:space-between;font-size:13px;gap:12px">
          <span>
            <span style="font-weight:500">Consecutive buffer K</span>
            <span style="display:block;font-size:12px;color:#6c757d">Slack added on top of each team's minimum consecutive home/away run. </span>
          </span>
          <input type="number" value="${state.consecBuffer ?? 6}" min="0" step="1"
            style="width:60px;padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;flex-shrink:0"
            onchange="state.consecBuffer=parseInt(this.value)||0; localStorage.setItem('consecBuffer',state.consecBuffer)">
        </label>
        <label style="display:flex;align-items:center;justify-content:space-between;font-size:13px;gap:12px">
          <span>
            <span style="font-weight:500">Min gap (weeks)</span>
            <span style="display:block;font-size:12px;color:#6c757d">Minimum weeks between the two legs of every fixture pair. Default 3 = at least 4 Saturdays apart.</span>
          </span>
          <input type="number" value="${state.minGap ?? 3}" min="1" step="1"
            style="width:60px;padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;flex-shrink:0"
            onchange="state.minGap=parseInt(this.value)||3; localStorage.setItem('minGap',state.minGap)">
        </label>
        <label style="display:flex;align-items:center;justify-content:space-between;font-size:13px;gap:12px">
          <span>
            <span style="font-weight:500">Consecutive penalty weight</span>
            <span style="display:block;font-size:12px;color:#6c757d">How hard the solver tries to avoid back-to-back home/away runs in the objective. 0 = ignore in objective (hard limit still applies).</span>
          </span>
          <input type="number" value="${state.weightConsecutive ?? 10}" min="0" step="1"
            style="width:60px;padding:4px 8px;border:1px solid #dee2e6;border-radius:4px;font-size:13px;flex-shrink:0"
            onchange="state.weightConsecutive=parseInt(this.value)||0; localStorage.setItem('weightConsecutive',state.weightConsecutive)">
        </label>
      </div>

      <hr style="border:none;border-top:1px solid #dee2e6;margin:28px 0">

      <h3 style="font-size:15px;font-weight:600;margin-bottom:12px">Advanced</h3>
      <label style="display:flex;align-items:center;gap:10px;cursor:pointer;font-size:13px">
        <input type="checkbox" id="toggle-advanced-tools"
          ${localStorage.getItem("showAdvancedTools") === "true" ? "checked" : ""}
          onchange="localStorage.setItem('showAdvancedTools', this.checked); renderMain()">
        Show advanced tools in Setup tab (Import/Export xlsx, Import Grounds doc, re-fetch from Play Cricket)
      </label>
    </div>`;
}

async function loadSettings() {
  try {
    [_settingsRoles, _settingsLocked] = await Promise.all([
      api("GET", `/seasons/${state.currentYear}/roles`),
      api("GET", `/seasons/${state.currentYear}/locked_divisions`),
    ]);
    renderSettingsRoles();
    renderSettingsLocked();
  } catch (e) {
    const el = document.getElementById("settings-roles-content");
    if (el) el.textContent = "Failed to load: " + e.message;
  }
}

function renderSettingsRoles() {
  const el = document.getElementById("settings-roles-content");
  if (!el || !_settingsRoles) return;
  const ROLE_LABELS = { admin: "Admin", constraint_editor: "Constraint Editor", reader: "Reader" };
  const rows = Object.entries(_settingsRoles).flatMap(([role, emails]) =>
    (emails || []).map(email => ({ email, role }))
  ).sort((a, b) => a.email.localeCompare(b.email));

  el.innerHTML = `
    <table style="width:100%;border-collapse:collapse;margin-bottom:20px">
      <thead>
        <tr style="border-bottom:2px solid #dee2e6;text-align:left">
          <th style="padding:8px 12px;font-size:13px;font-weight:600">Email</th>
          <th style="padding:8px 12px;font-size:13px;font-weight:600">Role</th>
          <th style="padding:8px 12px"></th>
        </tr>
      </thead>
      <tbody>
        ${rows.map(({ email, role }) => `
          <tr style="border-bottom:1px solid #f0f0f0">
            <td style="padding:8px 12px;font-size:13px">${email}</td>
            <td style="padding:8px 12px;font-size:13px">${ROLE_LABELS[role] || role}</td>
            <td style="padding:8px 12px;text-align:right">
              <button onclick="removeSettingsUser('${email}')"
                style="background:none;border:1px solid #dee2e6;border-radius:4px;padding:2px 10px;font-size:12px;cursor:pointer;color:#dc3545">
                Remove
              </button>
            </td>
          </tr>`).join("")}
      </tbody>
    </table>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <input id="settings-email" type="email" placeholder="email@example.com"
        style="flex:1;min-width:200px;padding:6px 10px;border:1px solid #dee2e6;border-radius:4px;font-size:13px">
      <select id="settings-role" style="padding:6px 10px;border:1px solid #dee2e6;border-radius:4px;font-size:13px">
        <option value="admin">Admin</option>
        <option value="constraint_editor" selected>Constraint Editor</option>
        <option value="reader">Reader</option>
      </select>
      <button class="btn btn-primary" onclick="addSettingsUser()" style="white-space:nowrap">Add User</button>
    </div>
    <div id="settings-status" style="font-size:13px;margin-top:10px"></div>`;
}

function removeSettingsUser(email) {
  if (!_settingsRoles) return;
  for (const role of Object.keys(_settingsRoles)) {
    _settingsRoles[role] = (_settingsRoles[role] || []).filter(e => e !== email);
  }
  saveSettings();
}

async function addSettingsUser() {
  const email = document.getElementById("settings-email").value.trim().toLowerCase();
  const role  = document.getElementById("settings-role").value;
  if (!email) return;
  if (!_settingsRoles) _settingsRoles = { admin: [], constraint_editor: [], reader: [] };
  // Remove from any existing role first
  for (const r of Object.keys(_settingsRoles)) {
    _settingsRoles[r] = (_settingsRoles[r] || []).filter(e => e !== email);
  }
  _settingsRoles[role] = [...(_settingsRoles[role] || []), email];
  document.getElementById("settings-email").value = "";
  await saveSettings();
}

async function saveSettings() {
  const status = document.getElementById("settings-status");
  if (status) { status.textContent = "Saving…"; status.className = ""; }
  try {
    _settingsRoles = await api("PUT", `/seasons/${state.currentYear}/roles`, { roles: _settingsRoles });
    renderSettingsRoles();
    const s = document.getElementById("settings-status");
    if (s) { s.textContent = "Saved"; s.className = "text-success"; setTimeout(() => { if (s) s.textContent = ""; }, 2000); }
  } catch (e) {
    const s = document.getElementById("settings-status");
    if (s) { s.textContent = "Error: " + e.message; s.className = "text-error"; }
  }
}

function renderSettingsLocked() {
  const el = document.getElementById("settings-locked-content");
  if (!el) return;
  const divs = getDivisions();
  if (!divs.length) { el.innerHTML = '<p style="font-size:13px;color:#6c757d">No divisions loaded yet.</p>'; return; }
  const locked = new Set(_settingsLocked || []);

  const getGroup = d => {
    if (/onyx/i.test(d)) return "Onyx";
    if (/senior/i.test(d)) return "Senior";
    const m = d.match(/junior\s+league\s+(\d+)/i);
    if (m) return `Junior ${m[1]}`;
    return "Other";
  };
  const groups = {};
  for (const d of divs) {
    const g = getGroup(d);
    if (!groups[g]) groups[g] = [];
    groups[g].push(d);
  }

  const cb = d => `<label style="display:flex;flex-direction:row;align-items:center;gap:8px;font-size:13px;font-weight:400;cursor:pointer"><input type="checkbox" ${locked.has(d) ? "checked" : ""} onchange="toggleLockedDivision('${d.replace(/'/g,"\\'")}', this.checked)">${d}</label>`;

  const html = Object.entries(groups).map(([group, members]) => `
    <div style="margin-bottom:12px">
      <div style="font-size:11px;font-weight:700;color:#6c757d;text-transform:uppercase;letter-spacing:.05em;margin-bottom:5px">${group}</div>
      <div style="display:flex;flex-direction:column;gap:5px">${members.map(cb).join("")}</div>
    </div>`).join("");

  el.innerHTML = html + `<div id="settings-locked-status" style="font-size:13px;margin-top:4px"></div>`;
}

async function toggleLockedDivision(div, checked) {
  const locked = new Set(_settingsLocked || []);
  if (checked) locked.add(div); else locked.delete(div);
  _settingsLocked = [...locked];
  const status = document.getElementById("settings-locked-status");
  if (status) { status.textContent = "Saving…"; status.className = ""; }
  try {
    _settingsLocked = await api("PUT", `/seasons/${state.currentYear}/locked_divisions`, { locked_divisions: _settingsLocked });
    if (status) { status.textContent = "Saved"; status.className = "text-success"; setTimeout(() => { if (status) status.textContent = ""; }, 2000); }
  } catch (e) {
    if (status) { status.textContent = "Error: " + e.message; status.className = "text-error"; }
  }
}

// ---------------------------------------------------------------------------
// Utils
// ---------------------------------------------------------------------------
function capitalize(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------
async function init() {
  await loadSeasons();
  const saved = localStorage.getItem("selectedYear");
  const year = saved ? parseInt(saved) : null;
  const target = (year && state.seasons.find(s => s.year === year))
    || state.seasons[0]; // auto-select most recent
  if (target) {
    await selectSeason(target.year);
    return;
  }
  renderMain();
}

// init() is called by the login flow in index.html after Google auth succeeds
