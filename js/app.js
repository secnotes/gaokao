// 应用主逻辑。
document.addEventListener("DOMContentLoaded", init);

let schoolsIndex = null;   // 学校联想清单(懒加载)

async function init() {
  initTabs();
  try {
    await initProvinceView();
  } catch (err) {
    document.getElementById("province-meta").textContent =
      "⚠️ 加载 index.json 失败, 请通过本地 HTTP 服务打开(如 python3 -m http.server)";
    console.error(err);
  }
  initSchoolView();
  initBackTop();
  initThemeToggle();
}

/* ===================== 主题切换(白天/夜间) ===================== */
function initThemeToggle() {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const sync = () => {
    const dark = document.documentElement.dataset.theme === "dark";
    btn.textContent = dark ? "☀️" : "🌙";
    btn.title = (dark ? "白天" : "夜间") + "主题(当前: " + (dark ? "夜间" : "白天") + ")";
    btn.setAttribute("aria-label", (dark ? "切换到白天" : "切换到夜间") + "主题");
  };
  sync();
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("theme", next);
    sync();
  });
}

/* ===================== 回到顶部 ===================== */
function initBackTop() {
  const btn = document.getElementById("back-top");
  if (!btn) return;
  window.addEventListener("scroll", () => {
    btn.classList.toggle("show", window.scrollY > 320);
  }, { passive: true });
  btn.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
}

/* ===================== 通用工具 ===================== */
function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderTags(tags) {
  if (!tags || !tags.length) return "";
  return tags.map(t => {
    const cls = ["985", "211", "双一流", "民办"].includes(t) ? `t-${t}` : "";
    return `<span class="tag ${cls}">${esc(t)}</span>`;
  }).join("");
}

// 数据溯源角标: origin(ocr/cleaned/llm/unrepaired) + fixes(悬停看具体修复)
const ORIGIN_LABEL = { ocr: "OCR", pdf: "PDF", xls: "XLS", cleaned: "清洗", llm: "LLM", unrepaired: "未修复" };
function renderOrigin(r) {
  const o = r.origin || "ocr";
  const fixes = (r.fixes && r.fixes.length) ? "修复: " + r.fixes.join(", ") : "";
  return `<span class="origin o-${o}"${fixes ? ` title="${esc(fixes)}"` : ""}>${esc(ORIGIN_LABEL[o] || o)}</span>`;
}

/* ===================== 标签页切换 ===================== */
function initTabs() {
  const tabs = Array.from(document.querySelectorAll(".tab"));
  tabs.forEach((btn, i) => {
    btn.addEventListener("click", () => switchTab(btn, tabs));
    btn.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        const dir = e.key === "ArrowRight" ? 1 : -1;
        const next = tabs[(i + dir + tabs.length) % tabs.length];
        next.focus();
        switchTab(next, tabs);
      }
    });
  });
}

function switchTab(btn, tabs) {
  tabs.forEach(b => {
    b.classList.remove("active");
    b.setAttribute("aria-selected", "false");
  });
  btn.classList.add("active");
  btn.setAttribute("aria-selected", "true");
  const tab = btn.dataset.tab;
  document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
  document.getElementById("view-" + tab).classList.add("active");
}

/* ===================== 视图一: 按省查校 ===================== */
let provinceData = null;       // 当前加载的数据集
let sortKey = "min_score";
let sortDir = -1;              // 默认分数降序; 无分数时由 loadProvinceTable 切为 rank 降序

// 分页: 3+3 省份按专业投档, 单维度可达 2 万条, 一次全渲染会卡。
// 每页 3000 条 + 批量插入(tbody.innerHTML = rows.join(""), 单次 reflow)。
const PAGE_SIZE = 3000;
let pageNo = 1;                // 当前页(1-based)
let viewRecords = [];          // 过滤+排序后的记录(翻页时复用, 不重算)
let vShowNoteCol = false;      // 数据含 note(备注)时显示独立备注列
let searchTimer = 0;

async function initProvinceView() {
  const idx = await GK.api.loadIndex();
  const sel = document.getElementById("f-province");

  idx.provinces.forEach(p => {
    const o = document.createElement("option");
    o.value = p.code;
    o.textContent = p.name + (p.model ? ` (${p.model})` : "");
    sel.appendChild(o);
  });

  sel.addEventListener("change", populateYearCategory);
  document.getElementById("f-year").addEventListener("change", onComboChange);
  document.getElementById("f-category").addEventListener("change", onComboChange);
  document.getElementById("f-batch").addEventListener("change", onComboChange);
  // 搜索防抖
  document.getElementById("f-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { computeView(); renderPage(); }, 150);
  });
  // 筛选开关
  ["f-aggregate","f-exclude-special","f-hide-shortfall","f-local-only","f-985","f-211","f-syl"].forEach(id => {
    document.getElementById(id).addEventListener("change", () => { computeView(); renderPage(); });
  });
  document.querySelector("#tbl-province thead").addEventListener("click", onSortHeader);

  // 分页控件
  document.getElementById("pg-prev").addEventListener("click", () => { if (pageNo > 1) { pageNo--; renderPage(); scrollTopToTable(); } });
  document.getElementById("pg-next").addEventListener("click", () => { pageNo++; renderPage(); scrollTopToTable(); });
  document.getElementById("pg-jump").addEventListener("change", (e) => {
    const totalPages = Math.max(1, Math.ceil(viewRecords.length / PAGE_SIZE));
    const v = parseInt(e.target.value, 10);
    if (!isNaN(v)) { pageNo = Math.min(Math.max(1, v), totalPages); renderPage(); scrollTopToTable(); }
  });

  if (idx.provinces.length) {
    sel.value = idx.provinces[0].code;
    populateYearCategory();
  } else {
    document.getElementById("province-meta").textContent = "暂无数据, 请先运行爬虫或示例数据脚本。";
  }
}

// 取当前省下某(年, 科类)可用的层次列表(按 BATCH_ORDER 排序)
function availableLevels(provCode, year, cat) {
  const prov = GK.api._index.provinces.find(p => p.code === provCode);
  if (!prov) return [];
  const yearMap = prov.years[year] || {};
  const set = new Set(yearMap[cat] || []);
  // 按 BATCH_ORDER 顺序, 缺省补 "本科"
  const ordered = GK.BATCH_ORDER.filter(l => set.has(l));
  if (!ordered.length && GK.BATCH_ORDER.length) ordered.push(GK.BATCH_ORDER[0]);
  return ordered;
}

function populateYearCategory() {
  const prov = GK.api._index.provinces.find(p => p.code === document.getElementById("f-province").value);
  const ysel = document.getElementById("f-year");
  const csel = document.getElementById("f-category");
  ysel.innerHTML = "";
  csel.innerHTML = "";

  if (!prov) return;
  const years = Object.keys(prov.years).sort((a, b) => b - a);
  years.forEach(y => {
    const o = document.createElement("option");
    o.value = y; o.textContent = y + " 年";
    ysel.appendChild(o);
  });
  // 默认选最新年份, 然后让 onComboChange 推科类/层次
  if (years.length) {
    ysel.value = years[0];
    onComboChange();
  }
}

// 年份/科类/层次 任一改变后, 刷新其他下拉的可用选项并加载表格
function onComboChange() {
  const provCode = document.getElementById("f-province").value;
  const prov = GK.api._index.provinces.find(p => p.code === provCode);
  const year = document.getElementById("f-year").value;
  const csel = document.getElementById("f-category");
  const bsel = document.getElementById("f-batch");
  const curCat = csel.value;
  const curBatch = bsel.value || GK.DEFAULT_BATCH;

  if (!prov || !year) return;

  // 刷新科类下拉: 该年份下所有出现过的科类(并集)
  const yearMap = prov.years[year] || {};
  const cats = Object.keys(yearMap).sort((a, b) =>
    GK.BATCH_ORDER.length - GK.BATCH_ORDER.length || a.localeCompare(b, "zh")
  );
  csel.innerHTML = "";
  cats.forEach(c => {
    const o = document.createElement("option");
    o.value = c; o.textContent = c;
    if (c === curCat || (!curCat && cats[0] === c)) o.selected = true;
    csel.appendChild(o);
  });

  // 刷新层次下拉: 当前科类在该年份下可用层次(若没有则退到该年所有层次的并集)
  let levels = availableLevels(provCode, year, csel.value);
  if (!levels.length) {
    const all = new Set();
    Object.values(yearMap).forEach(arr => arr.forEach(l => all.add(l)));
    levels = GK.BATCH_ORDER.filter(l => all.has(l));
  }
  bsel.innerHTML = "";
  levels.forEach(l => {
    const o = document.createElement("option");
    o.value = l; o.textContent = l;
    if (l === curBatch || (!curBatch && l === GK.DEFAULT_BATCH)) o.selected = true;
    bsel.appendChild(o);
  });

  loadProvinceTable();
}

async function loadProvinceTable() {
  const prov = document.getElementById("f-province").value;
  const year = document.getElementById("f-year").value;
  const cat = document.getElementById("f-category").value;
  const batch = document.getElementById("f-batch").value || GK.DEFAULT_BATCH;
  if (!prov || !year || !cat) return;
  const cSlug = GK.CATEGORY_SLUG[cat] || "other";
  const bSlug = GK.BATCH_SLUG[batch] || "benke";
  provinceData = await GK.api.loadProvince(prov, year, cSlug, bSlug);
  // 无分数(山东)时默认按位次升序排
  if (provinceData && !provinceData.records.some(r => r.min_score != null)) {
    sortKey = "min_rank"; sortDir = 1;
  } else {
    sortKey = "min_score"; sortDir = -1;
  }
  computeView();
  renderPage();
}

// 过滤 + 排序 -> viewRecords(缓存), 更新 meta, 翻页回第 1 页。换数据/搜索/排序时调。
function computeView() {
  const q = (document.getElementById("f-search").value || "").trim().toLowerCase();
  let recs = (provinceData && provinceData.records) || [];
  const provName = provinceData ? provinceData.province : "";

  // --- 筛选 ---
  if (q) recs = recs.filter(r => (r.school_name || "").toLowerCase().includes(q));
  if (document.getElementById("f-exclude-special").checked) {
    recs = recs.filter(r => {
      const n = r.note || "";
      return !["中外合作","中外合办","国家专项","地方专项","高校专项","民族","预科","定向"].some(k => n.includes(k));
    });
  }
  if (document.getElementById("f-hide-shortfall").checked) {
    recs = recs.filter(r => r.min_score != null);   // 隐藏缺额组(无出档, min_score=null)
  }
  if (document.getElementById("f-local-only").checked) {
    recs = recs.filter(r => (r.school_province || "") === provName);
  }
  // tag 筛选(多选 OR: 勾了 985+211 -> 含 985 或 211 的都出)
  const tagFilters = [];
  if (document.getElementById("f-985").checked) tagFilters.push("985");
  if (document.getElementById("f-211").checked) tagFilters.push("211");
  if (document.getElementById("f-syl").checked) tagFilters.push("双一流");
  if (tagFilters.length) {
    recs = recs.filter(r => {
      const tags = r.tags || [];
      return tagFilters.some(t => tags.includes(t));
    });
  }

  // --- 聚合: 同校(按 school_name, 区分校区)取最低分 ---
  const aggregate = document.getElementById("f-aggregate").checked;
  if (aggregate) {
    const best = {};
    recs.forEach(r => {
      const key = r.school_name;
      if (!best[key] || (r.min_score != null && (best[key].min_score == null || r.min_score < best[key].min_score))) {
        best[key] = r;
      }
    });
    recs = Object.values(best);
  }

  // --- 排序 ---
  if (sortKey) {
    recs = [...recs].sort((a, b) => cmpVal(getVal(a, sortKey), getVal(b, sortKey)) * sortDir);
  }
  viewRecords = recs;
  pageNo = 1;

  const meta = document.getElementById("province-meta");
  const subtitle = document.getElementById("subtitle");
  if (provinceData) {
    const levelName = provinceData.level_name
      || GK.BATCH_NAME[GK.BATCH_SLUG[document.getElementById("f-batch").value]] || provinceData.batch || "";
    const mode = aggregate ? "（每校最低分）" : "";
    const filters = [];
    if (document.getElementById("f-exclude-special").checked) filters.push("排除中外合作/专项");
    if (document.getElementById("f-hide-shortfall").checked) filters.push("隐藏缺额组");
    if (document.getElementById("f-local-only").checked) filters.push("只看本省");
    const tags = [];
    if (document.getElementById("f-985").checked) tags.push("985");
    if (document.getElementById("f-211").checked) tags.push("211");
    if (document.getElementById("f-syl").checked) tags.push("双一流");
    if (tags.length) filters.push("只看" + tags.join("/"));
    const filterText = filters.length ? `（${filters.join("·")}）` : "";
    subtitle.textContent = `${provinceData.province} ${provinceData.year} 年 ${provinceData.category} 普通批${levelName}投档线${mode}${filterText}`;
    meta.innerHTML = `<span class="muted">共 <b>${recs.length}</b> 条${q ? " (已筛选)" : ""}${aggregate ? " · 聚合后" : ""}</span>`;
  } else {
    subtitle.textContent = "各省高校 · 普通批最低投档线 / 位次查询";
    meta.innerHTML = `<span class="muted">该省 / 年 / 科类 / 层次 暂无数据</span>`;
  }
  document.getElementById("province-empty").classList.toggle("hidden", recs.length > 0);
}

// 渲染当前页: 切片后一次性 innerHTML(单次 reflow), 不再逐行 appendChild
function renderPage() {
  const body = document.querySelector("#tbl-province tbody");
  const total = viewRecords.length;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  if (pageNo > totalPages) pageNo = totalPages;
  if (pageNo < 1) pageNo = 1;
  const start = (pageNo - 1) * PAGE_SIZE;
  const end = Math.min(total, start + PAGE_SIZE);
  body.innerHTML = viewRecords.slice(start, end).map(rowHtml).join("");

  applyColumnVisibility();    // 重建行后重设列显隐(原逻辑)
  updatePager(total, totalPages);
}

function rowHtml(r) {
  // 数据层已统一: major_group 含"组号 选科"; note 只放备注(中外合作办学/专项…)。
  // 故专业组列只放 major_group, note 进独立备注列(有 note 才显示该列)。
  const mgCell = `<span class="mg-code">${esc(r.major_group || "")}</span>`;
  return `<tr>` +
    `<td class="name">${esc(r.school_name)}</td>` +
    `<td>${esc(r.school_province || "-")}</td>` +
    `<td>${renderTags(r.tags)}</td>` +
    `<td class="mg">${mgCell}</td>` +
    `<td class="note col-note">${esc(r.note || "")}</td>` +
    `<td class="num col-score">${r.min_score ?? "-"}</td>` +
    `<td class="num col-rank">${r.min_rank ?? "-"}</td>` +
    `<td>${renderOrigin(r)}</td>` +
    `</tr>`;
}

// 按数据显隐列: 无分数(山东)隐藏最低分; 无位次隐藏位次; 数据含 note 则显示备注列;
// 聚合模式下隐藏专业组 + 备注(已合并, 每校一行无组信息)
function applyColumnVisibility() {
  const hasRank = provinceData && provinceData.records.some(r => r.min_rank != null);
  const hasScore = provinceData && provinceData.records.some(r => r.min_score != null);
  vShowNoteCol = !!(provinceData && provinceData.records.some(r => r.note));
  const agg = document.getElementById("f-aggregate").checked;
  document.querySelectorAll(".col-note").forEach(el => el.style.display = (vShowNoteCol && !agg) ? "" : "none");
  document.querySelectorAll(".col-rank").forEach(el => el.style.display = hasRank ? "" : "none");
  document.querySelectorAll(".col-score").forEach(el => el.style.display = hasScore ? "" : "none");
  // 聚合模式隐藏专业组列
  document.querySelectorAll("th[data-key='major_group']").forEach(el => el.style.display = agg ? "none" : "");
  document.querySelectorAll("td.mg").forEach(el => el.style.display = agg ? "none" : "");
}

function updatePager(total, totalPages) {
  const pager = document.getElementById("province-pager");
  if (!pager) return;
  if (total === 0 || totalPages <= 1) { pager.classList.add("hidden"); return; }
  pager.classList.remove("hidden");
  document.getElementById("pg-no").textContent = pageNo;
  document.getElementById("pg-total").textContent = totalPages;
  document.getElementById("pg-count").textContent = total;
  document.getElementById("pg-prev").disabled = (pageNo <= 1);
  document.getElementById("pg-next").disabled = (pageNo >= totalPages);
  const jump = document.getElementById("pg-jump");
  jump.max = totalPages;
  if (parseInt(jump.value, 10) !== pageNo) jump.value = pageNo;
}

// 翻页后滚到表格顶部, 让新页首行可见(pager 为 sticky 底部, 不受影响)
function scrollTopToTable() {
  document.getElementById("province-meta")?.scrollIntoView({ block: "start" });
}

function getVal(r, key) {
  return r[key];
}
function cmpVal(a, b) {
  // 数字比大小, 其它按字符串; null 排最后
  const an = a == null, bn = b == null;
  if (an && bn) return 0;
  if (an) return 1;
  if (bn) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), "zh");
}

function onSortHeader(e) {
  const th = e.target.closest("th.sortable");
  if (!th) return;
  const key = th.dataset.key;
  if (sortKey === key) {
    sortDir = -sortDir;
  } else {
    sortKey = key;
    sortDir = (key === "school_name" || key === "school_province" || key === "major_group" || key === "origin") ? 1 : -1;
  }
  document.querySelectorAll("#tbl-province thead th").forEach(t => {
    t.classList.remove("asc", "desc");
  });
  th.classList.add(sortDir === 1 ? "asc" : "desc");
  computeView();
  renderPage();
}

/* ===================== 视图二: 搜校查分 ===================== */
function initSchoolView() {
  const input = document.getElementById("s-input");
  input.addEventListener("input", onSchoolSearch);
  input.addEventListener("focus", onSchoolSearch);
  document.addEventListener("click", e => {
    if (!e.target.closest(".search-box")) {
      document.getElementById("s-suggest").classList.add("hidden");
    }
  });
}

async function onSchoolSearch() {
  if (!schoolsIndex) schoolsIndex = await GK.api.loadSchoolsIndex();
  const q = document.getElementById("s-input").value.trim().toLowerCase();
  const ul = document.getElementById("s-suggest");
  if (!q) { ul.classList.add("hidden"); ul.innerHTML = ""; return; }
  const matches = schoolsIndex
    .filter(s => (s.school_name || "").toLowerCase().includes(q))
    .slice(0, 15);
  ul.innerHTML = "";
  for (const s of matches) {
    const li = document.createElement("li");
    li.innerHTML = `<span>${esc(s.school_name)}</span>` +
                   `<small>${esc(s.school_province || "—")} ${renderTags(s.tags)}</small>`;
    li.addEventListener("click", () => {
      document.getElementById("s-input").value = s.school_name;
      ul.classList.add("hidden");
      showSchool(s.school_code);
    });
    ul.appendChild(li);
  }
  ul.classList.toggle("hidden", matches.length === 0);
}

async function showSchool(code) {
  const data = await GK.api.loadSchool(code);
  const el = document.getElementById("school-detail");
  if (!data) { el.innerHTML = `<p class="hint">未找到该学校的数据。</p>`; return; }

  // 按省 -> 科类 -> 年份(降序) 排列
  const recs = [...(data.records || [])].sort((a, b) =>
    String(a.province).localeCompare(String(b.province), "zh") ||
    String(a.category).localeCompare(String(b.category), "zh") ||
    (b.year - a.year)
  );
  const rows = recs.map(r =>
    `<tr><td>${esc(r.province)}</td><td>${esc(r.category)}</td>` +
    `<td class="num">${r.year}</td><td>${esc(r.batch || "—")}</td>` +
    `<td class="num">${r.min_score ?? "—"}</td><td class="num">${r.min_rank ?? "—"}</td></tr>`
  ).join("");

  el.innerHTML = `
    <div class="school-head">
      <h2>${esc(data.school_name)}</h2>
      <span class="muted">${esc(data.school_province || "")}</span>
      ${renderTags(data.tags)}
      <span class="muted" style="margin-left:auto">${data.count} 条记录</span>
    </div>
    <div class="table-wrap school-table">
      <table>
        <thead><tr>
          <th>省份</th><th>科类</th><th class="num">年份</th>
          <th>批次</th><th class="num">最低分</th><th class="num">位次</th>
        </tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>`;
}
