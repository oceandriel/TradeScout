(() => {
  "use strict";

  const state = {
    activeTaskId: null,
    pollTimer: null,
    pollSeq: 0, // 轮询代次：切换/删除任务时递增，作废进行中的旧响应
    leadsSeq: 0, // 客户库加载代次：防止过期响应覆盖最新结果
    llmPresets: [],
    clearSerperKey: false,
    clearLlmKey: false,
    leadsCache: [],
    leadsView: "active", // active=客户库，trash=回收站
    leadsSelection: new Set(), // 客户库勾选的客户 ID（字符串形式）
  };

  // ------------------------------------------------------------------
  // Helpers
  // ------------------------------------------------------------------

  async function api(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { error: text };
    }
    if (!res.ok) {
      throw new Error(data.error || data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  function showToast(msg, isError = false) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.toggle("error", isError);
    el.classList.remove("hidden");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), 3400);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function safeUrl(url) {
    const s = String(url || "").trim();
    if (!s) return "";
    if (/^https?:\/\//i.test(s)) return s;
    return `https://${s}`;
  }

  function isValidEmail(email) {
    const s = String(email || "").trim();
    return /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(s);
  }

  // 邮件草稿完全由用户自己编写，保存在本机浏览器，所有客户共用同一份
  const MAIL_DRAFT_KEY = "tradescout.mailDraft.v1";
  let composeDraftTimer = null;

  function readMailDraft() {
    try {
      const raw = localStorage.getItem(MAIL_DRAFT_KEY);
      if (!raw) return { subject: "", body: "", updated_at: "" };
      const parsed = JSON.parse(raw);
      return {
        subject: String(parsed.subject || ""),
        body: String(parsed.body || ""),
        updated_at: String(parsed.updated_at || ""),
      };
    } catch {
      return { subject: "", body: "", updated_at: "" };
    }
  }

  function writeMailDraft(subject, body) {
    try {
      localStorage.setItem(
        MAIL_DRAFT_KEY,
        JSON.stringify({ subject: String(subject || ""), body: String(body || ""), updated_at: new Date().toISOString() })
      );
      return true;
    } catch {
      return false;
    }
  }

  function clearMailDraft() {
    try {
      localStorage.removeItem(MAIL_DRAFT_KEY);
    } catch {
      // 浏览器禁用本地存储时忽略
    }
  }

  function buildDraftMailto(email) {
    const draft = readMailDraft();
    return buildMailtoUri(email, draft.subject.trim(), draft.body.trim());
  }

  function buildMailtoUri(email, subject, body) {
    const cleanEmail = String(email || "").trim();
    const params = [];
    if (subject) params.push(`subject=${encodeURIComponent(subject)}`);
    if (body) params.push(`body=${encodeURIComponent(body)}`);
    return params.length ? `mailto:${cleanEmail}?${params.join("&")}` : `mailto:${cleanEmail}`;
  }

  function switchTab(tabName) {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });
    if (tabName === "leads") {
      loadLeads();
    } else if (tabName === "settings") {
      loadSettings();
    } else if (tabName === "search") {
      loadTasks();
    }
  }

  // ------------------------------------------------------------------
  // Quick tags (customizable, stored per browser)
  // ------------------------------------------------------------------

  // v2：保存的是完整标签列表（含默认标签），允许修改或删除默认标签
  const QUICK_TAGS_PREFIX = "tradescout.quickTags.v2.";
  const LEGACY_QUICK_TAGS_PREFIX = "tradescout.quickTags.";

  function readStorageTags(prefix, targetId) {
    try {
      const raw = localStorage.getItem(prefix + targetId);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return null;
      return normalizeQuickTags(parsed.filter((tag) => typeof tag === "string"));
    } catch {
      return null;
    }
  }

  function readQuickTags(targetId) {
    return readStorageTags(QUICK_TAGS_PREFIX, targetId);
  }

  // 旧版本只保存增量自定义标签，首次读取时与默认标签合并后迁移
  function migrateLegacyQuickTags(targetId, defaults) {
    const legacy = readStorageTags(LEGACY_QUICK_TAGS_PREFIX, targetId);
    if (!legacy) return;
    if (readQuickTags(targetId) === null) {
      writeQuickTags(targetId, normalizeQuickTags([...defaults, ...legacy]));
    }
    try {
      localStorage.removeItem(LEGACY_QUICK_TAGS_PREFIX + targetId);
    } catch {
      // ignore
    }
  }

  function writeQuickTags(targetId, tags) {
    try {
      localStorage.setItem(QUICK_TAGS_PREFIX + targetId, JSON.stringify(tags));
    } catch {
      // 浏览器禁用本地存储时仅当前页面生效
    }
  }

  function normalizeQuickTags(tags) {
    const seen = new Set();
    const result = [];
    (tags || []).forEach((tag) => {
      const value = String(tag || "").trim();
      if (!value) return;
      const key = value.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      result.push(value);
    });
    return result;
  }

  function parseQuickTags(text) {
    return normalizeQuickTags(String(text || "").split(/[,，]/)).slice(0, 24);
  }

  // 自定义状态下直接在原标签上加 ×，点击即删除，不再在面板里复制一份
  function renderQuickChips(list, tags, editing) {
    list.innerHTML = tags
      .map((tag) =>
        editing
          ? `<span class="chip chip-editing">${escapeHtml(tag)}<button type="button" class="tag-remove" data-remove="${escapeHtml(tag)}" aria-label="删除 ${escapeHtml(tag)}">×</button></span>`
          : `<button type="button" class="chip" data-value="${escapeHtml(tag)}">${escapeHtml(tag)}</button>`
      )
      .join("");
  }

  // 处于「自定义」状态的标签组，退出时统一还原
  const activeQuickEditors = new Set();

  function closeQuickEditors() {
    Array.from(activeQuickEditors).forEach((exit) => exit());
    activeQuickEditors.clear();
  }

  // ------------------------------------------------------------------
  // Tag input fields (each value is an independent removable tag)
  // ------------------------------------------------------------------

  const tagFields = new Map();

  function createTagField(targetId) {
    const root = document.querySelector(`.tag-field[data-target="${targetId}"]`);
    const hidden = document.getElementById(targetId);
    if (!root || !hidden) return null;

    const listEl = root.querySelector("[data-tag-list]");
    const entry = root.querySelector(".tag-field-entry");
    let tags = [];

    const render = () => {
      listEl.innerHTML = tags
        .map(
          (tag) =>
            `<span class="tag">${escapeHtml(tag)}<button type="button" class="tag-remove" data-tag="${escapeHtml(tag)}" aria-label="移除 ${escapeHtml(tag)}">×</button></span>`
        )
        .join("");
      hidden.value = tags.join(", ");
    };

    const setTags = (next) => {
      tags = normalizeQuickTags(next);
      render();
    };

    const toggle = (tag) => {
      const index = tags.findIndex((value) => value.toLowerCase() === tag.toLowerCase());
      if (index >= 0) {
        tags.splice(index, 1);
      } else {
        tags.push(tag);
      }
      render();
    };

    // 把输入框里尚未回车确认的文字转为标签
    const commitEntry = () => {
      const values = parseQuickTags(entry.value);
      entry.value = "";
      if (values.length) setTags([...tags, ...values]);
    };

    root.addEventListener("click", (e) => {
      const removeBtn = e.target.closest("[data-tag]");
      if (removeBtn) {
        toggle(removeBtn.dataset.tag);
        entry.focus();
        return;
      }
      if (!e.target.closest(".tag-field-entry")) entry.focus();
    });

    entry.addEventListener("keydown", (e) => {
      if (e.isComposing) return; // 中文输入法组词中不处理
      if (e.key === "Enter") {
        e.preventDefault();
        commitEntry();
      } else if (e.key === "," || e.key === "，") {
        e.preventDefault();
        commitEntry();
      } else if (e.key === "Backspace" && !entry.value && tags.length) {
        tags.pop();
        render();
      }
    });

    entry.addEventListener("blur", commitEntry);

    const api = { getTags: () => [...tags], setTags, toggle, commitEntry, focus: () => entry.focus() };
    tagFields.set(targetId, api);
    return api;
  }

  // 自定义面板只负责新增标签，删除直接点原标签上的 ×
  function createQuickEditor(group, targetId, currentTags, renderChips, exitEditing) {
    const editor = document.createElement("div");
    editor.className = "quick-editor";
    editor.innerHTML = `
      <input type="text" class="quick-editor-input" placeholder="输入一个标签，回车添加" />
    `;
    const input = editor.querySelector(".quick-editor-input");

    const addFromInput = () => {
      const values = parseQuickTags(input.value);
      if (!values.length) return;
      input.value = "";
      const next = normalizeQuickTags([...currentTags(), ...values]);
      writeQuickTags(targetId, next);
      renderChips(next);
      showToast(values.length > 1 ? `已添加 ${values.length} 个标签` : `已添加「${values[0]}」`);
    };

    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return; // 中文输入法组词中不处理
      if (e.key === "Enter") {
        e.preventDefault();
        addFromInput();
      } else if (e.key === "Escape") {
        exitEditing();
      }
    });

    group.appendChild(editor);
    input.focus();
  }

  // ------------------------------------------------------------------
  // Stats & Navigation
  // ------------------------------------------------------------------

  async function loadStats() {
    try {
      const stats = await api("/api/stats");
      document.getElementById("navLeadsCount").textContent = stats.total_leads;
      document.getElementById("statWithEmail").textContent = stats.with_email;
      document.getElementById("statStarred").textContent = stats.starred;
      const trashCount = document.getElementById("trashCount");
      trashCount.textContent = stats.trashed ?? 0;
      trashCount.classList.toggle("hidden", !stats.trashed);
    } catch {
      // ignore transient error
    }
  }

  // ------------------------------------------------------------------
  // Tab 1: Search Agent & Tasks
  // ------------------------------------------------------------------

  async function loadTasks() {
    try {
      const data = await api("/api/tasks?limit=15");
      const listEl = document.getElementById("recentTasksList");
      const items = data.items || [];
      if (!items.length) {
        listEl.innerHTML = '<div class="empty-state">暂无搜索任务，请在左侧输入行业和国家开始。</div>';
        return;
      }
      listEl.innerHTML = items
        .map(
          (t) => `
          <div class="task-item ${t.id === state.activeTaskId ? "active" : ""}" data-task-id="${escapeHtml(t.id)}">
            <div class="task-item-top">
              <span class="task-item-title">${escapeHtml(t.industry)} · ${escapeHtml(t.country)}</span>
              <span class="task-item-right">
                <span class="status-badge ${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>
                <button type="button" class="task-delete" data-task-id="${escapeHtml(t.id)}" title="删除该任务">删除</button>
              </span>
            </div>
            <div class="task-item-sub">
              <span>线索: ${t.leads_count} 家</span>
              <span>${escapeHtml((t.created_at || "").replace("T", " ").slice(0, 16))}</span>
            </div>
          </div>`
        )
        .join("");

      listEl.querySelectorAll(".task-item").forEach((el) => {
        el.addEventListener("click", () => selectTask(el.dataset.taskId));
      });

      listEl.querySelectorAll(".task-delete").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          deleteTask(btn.dataset.taskId);
        });
      });

      if (!state.activeTaskId && items.length) {
        selectTask(items[0].id);
      }
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function selectTask(taskId) {
    state.activeTaskId = taskId;
    state.pollSeq++; // 作废进行中的旧任务轮询响应
    document.querySelectorAll(".task-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.taskId === taskId);
    });
    await pollTaskOnce(taskId);
  }

  async function deleteTask(taskId) {
    if (!confirm("确定删除这条搜索任务吗？已入库的客户资料会保留。")) return;
    try {
      await api(`/api/tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
      if (state.activeTaskId === taskId) {
        clearTimeout(state.pollTimer);
        state.activeTaskId = null;
        state.pollSeq++; // 作废该任务进行中的轮询响应，防止卡片被过期数据重新打开
        document.getElementById("activeTaskCard").classList.add("hidden");
      }
      showToast("搜索任务已删除");
      await loadTasks();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function pollTaskOnce(taskId) {
    if (!taskId) return;
    const mySeq = state.pollSeq;
    try {
      const data = await api(`/api/tasks/${encodeURIComponent(taskId)}`);
      // 已切换/删除任务：丢弃过期响应，避免覆盖当前视图或恢复错误任务的轮询
      if (mySeq !== state.pollSeq || state.activeTaskId !== taskId) return;
      renderActiveTask(data.task, data.leads || []);

      if (data.task.status === "pending" || data.task.status === "running") {
        clearTimeout(state.pollTimer);
        state.pollTimer = setTimeout(() => pollTaskOnce(taskId), 1500);
      } else {
        clearTimeout(state.pollTimer);
        loadTasks();
        loadStats();
      }
    } catch (err) {
      if (mySeq !== state.pollSeq || state.activeTaskId !== taskId) return;
      clearTimeout(state.pollTimer);
      showToast(err.message, true);
    }
  }

  function renderActiveTask(task, leads) {
    const card = document.getElementById("activeTaskCard");
    card.classList.remove("hidden");

    document.getElementById("taskTitle").textContent = `${task.industry} · ${task.country}`;
    document.getElementById("taskMeta").textContent =
      `任务 ID: ${task.id} | 引擎: ${task.search_provider} | 模型: ${task.llm_model || "rule-based"}`;

    const badge = document.getElementById("taskStatusBadge");
    badge.textContent = task.status;
    badge.className = `status-badge ${task.status}`;

    const exportBtn = document.getElementById("btnExportTaskCsv");
    exportBtn.classList.toggle("hidden", !leads.length);
    exportBtn.onclick = () => {
      window.location.href = `/api/leads/export?format=csv&task_id=${encodeURIComponent(task.id)}`;
    };

    document.getElementById("taskProgressFill").style.width = `${task.progress || 0}%`;
    document.getElementById("taskProgressPct").textContent = `${task.progress || 0}%`;
    document.getElementById("taskCurrentStep").textContent = task.current_step || "";

    const queries = task.queries || [];
    document.getElementById("taskQueriesList").innerHTML = queries.length
      ? queries.map((q) => `<li><code>${escapeHtml(q)}</code></li>`).join("")
      : '<li class="hint-text">等待生成...</li>';

    const logsBox = document.getElementById("taskLogsBox");
    logsBox.textContent = (task.logs || []).join("\n") || "暂无日志";
    logsBox.scrollTop = logsBox.scrollHeight;

    document.getElementById("taskLeadsCount").textContent = leads.length;
    const tbody = document.getElementById("taskLeadsBody");
    if (!leads.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty-state">暂无提取结果</td></tr>';
      return;
    }

    tbody.innerHTML = leads
      .map(
        (lead) => `
        <tr>
          <td>
            <div class="company-cell">${escapeHtml(lead.company_name)}</div>
            ${lead.notes ? `<div class="note-sub">${escapeHtml(lead.notes)}</div>` : ""}
          </td>
          <td>${renderWebsiteLink(lead.website)}</td>
          <td>${escapeHtml(lead.country)}</td>
          <td>${escapeHtml(lead.industry)}</td>
          <td>${renderEmailCell(lead)}</td>
          <td>${renderSourceCell(lead)}</td>
        </tr>`
      )
      .join("");
    bindEmailActions(tbody, leads);
  }

  // ------------------------------------------------------------------
  // Tab 2: Leads CRM
  // ------------------------------------------------------------------

  async function loadLeads() {
    const mySeq = ++state.leadsSeq; // 仅最新一次加载允许渲染，防止过期响应覆盖
    const params = new URLSearchParams();
    const q = document.getElementById("filterQ").value.trim();
    const country = document.getElementById("filterCountry").value.trim();
    const industry = document.getElementById("filterIndustry").value.trim();
    const status = document.getElementById("filterStatus").value;
    const hasEmail = document.getElementById("filterHasEmail").checked;

    if (state.leadsView === "trash") params.set("trash", "true");
    if (q) params.set("q", q);
    if (country) params.set("country", country);
    if (industry) params.set("industry", industry);
    if (status) params.set("status", status);
    if (hasEmail) params.set("has_email", "true");

    try {
      const data = await api(`/api/leads?${params.toString()}`);
      if (mySeq !== state.leadsSeq) return; // 已有更新的加载请求，丢弃过期结果
      const items = data.items || [];
      state.leadsCache = items;
      renderLeadsTable(items);
    } catch (err) {
      if (mySeq !== state.leadsSeq) return;
      showToast(err.message, true);
    }
  }

  function renderLeadsTable(items) {
    const tbody = document.getElementById("leadsTableBody");
    const emptyEl = document.getElementById("leadsEmpty");

    // 仅保留当前列表仍存在的勾选项
    const visibleIds = new Set(items.map((lead) => String(lead.id)));
    state.leadsSelection = new Set([...state.leadsSelection].filter((id) => visibleIds.has(id)));

    if (!items.length) {
      tbody.innerHTML = "";
      emptyEl.classList.remove("hidden");
      updateLeadsSelectionUI();
      return;
    }
    emptyEl.classList.add("hidden");

    const trashMode = state.leadsView === "trash";
    tbody.innerHTML = items
      .map((lead) => {
        const deletedLine =
          trashMode && lead.deleted_at
            ? `<div class="note-sub">删除于 ${escapeHtml((lead.deleted_at || "").replace("T", " ").slice(0, 16))}</div>`
            : "";
        const actions = trashMode
          ? `<div class="row-actions">
              <button class="btn btn-ghost btn-sm" data-action="restore">恢复</button>
              <button class="btn btn-danger-ghost" data-action="purge">彻底删除</button>
            </div>`
          : `<div class="row-actions">
              <button class="star-btn ${lead.status === "starred" ? "starred" : ""}" title="星标/取消星标" data-action="star">★</button>
              <button class="btn btn-ghost btn-sm" data-action="edit">编辑</button>
              <button class="btn btn-danger-ghost" data-action="delete">删除</button>
            </div>`;
        return `
        <tr data-lead-id="${lead.id}">
          <td class="col-check">
            <input class="lead-check" type="checkbox" data-lead-id="${lead.id}" aria-label="选择该客户" />
          </td>
          <td>
            <div class="company-cell">${escapeHtml(lead.company_name)}</div>
            ${lead.notes ? `<div class="note-sub">${escapeHtml(lead.notes)}</div>` : ""}
            ${deletedLine}
          </td>
          <td>${renderWebsiteLink(lead.website)}</td>
          <td>${escapeHtml(lead.country)}</td>
          <td>${escapeHtml(lead.industry)}</td>
          <td>${renderEmailCell(lead)}</td>
          <td>${renderSourceCell(lead)}</td>
          <td>${actions}</td>
        </tr>`;
      })
      .join("");

    bindEmailActions(tbody, items);
    tbody.querySelectorAll("tr").forEach((row) => {
      const leadId = Number(row.dataset.leadId);
      const lead = items.find((x) => x.id === leadId);
      if (!lead) return;

      if (trashMode) {
        row.querySelector('[data-action="restore"]').addEventListener("click", () => restoreLead(lead));
        row.querySelector('[data-action="purge"]').addEventListener("click", () => purgeLead(lead));
        return;
      }
      row.querySelector('[data-action="star"]').addEventListener("click", () => toggleStarLead(lead));
      row.querySelector('[data-action="edit"]').addEventListener("click", () => openEditModal(lead));
      row.querySelector('[data-action="delete"]').addEventListener("click", () => deleteLead(lead));
    });

    tbody.onchange = (event) => {
      const checkbox = event.target.closest(".lead-check");
      if (!checkbox) return;
      const leadId = String(checkbox.dataset.leadId);
      if (checkbox.checked) {
        state.leadsSelection.add(leadId);
      } else {
        state.leadsSelection.delete(leadId);
      }
      updateLeadsSelectionUI();
    };

    updateLeadsSelectionUI();
  }

  function getSelectedLeads() {
    return state.leadsCache.filter((lead) => state.leadsSelection.has(String(lead.id)));
  }

  function updateLeadsSelectionUI() {
    const items = state.leadsCache;
    const selectedCount = items.filter((lead) => state.leadsSelection.has(String(lead.id))).length;

    document.getElementById("leadsSelCount").textContent = selectedCount;
    document.getElementById("leadsBatchBar").classList.toggle("hidden", selectedCount === 0);

    const selectAll = document.getElementById("leadsSelectAll");
    selectAll.disabled = !items.length;
    selectAll.checked = items.length > 0 && selectedCount === items.length;
    selectAll.indeterminate = selectedCount > 0 && selectedCount < items.length;

    document.querySelectorAll("#leadsTableBody .lead-check").forEach((checkbox) => {
      checkbox.checked = state.leadsSelection.has(String(checkbox.dataset.leadId));
    });
  }

  function renderWebsiteLink(url) {
    if (!url) return "-";
    const href = safeUrl(url);
    const label = url.replace(/^https?:\/\//i, "").replace(/\/$/, "");
    return `<a class="ext-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)}</a>`;
  }

  function renderEmailCell(lead) {
    const email = String(lead.email || "").trim();
    if (!email) return '<span class="hint-text">-</span>';
    if (!isValidEmail(email)) {
      return `
        <div class="email-cell">
          <span>${escapeHtml(email)}</span>
          <div class="email-actions">
            <button type="button" class="copy-btn" data-copy="${escapeHtml(email)}">复制</button>
          </div>
        </div>`;
    }
    const mailtoHref = buildDraftMailto(email);
    return `
      <div class="email-cell">
        <a class="email-mailto-link" data-email="${escapeHtml(email)}" href="${escapeHtml(mailtoHref)}" title="使用你保存的草稿打开系统默认邮件客户端">${escapeHtml(email)}</a>
        <div class="email-actions">
          <button type="button" class="copy-btn compose-btn" data-compose-id="${escapeHtml(lead.id ?? "")}" data-compose-email="${escapeHtml(email)}">写信</button>
          <button type="button" class="copy-btn" data-copy="${escapeHtml(email)}">复制</button>
        </div>
      </div>`;
  }

  function renderSourceCell(lead) {
    const provider = lead.source_provider ? `<span class="source-badge">${escapeHtml(lead.source_provider)}</span><br/>` : "";
    const url = lead.source_url
      ? `<a class="ext-link" href="${escapeHtml(safeUrl(lead.source_url))}" target="_blank" rel="noopener noreferrer">查看来源</a>`
      : "-";
    return `${provider}${url}`;
  }

  async function copyText(text, successMsg) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(successMsg);
    } catch {
      showToast("复制失败，请手动选中复制", true);
    }
  }

  function bindEmailActions(container, leads) {
    container.querySelectorAll(".copy-btn[data-copy]").forEach((btn) => {
      btn.addEventListener("click", () => copyText(btn.dataset.copy, "邮箱已复制到剪贴板"));
    });
    container.querySelectorAll(".compose-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idStr = btn.dataset.composeId;
        const email = btn.dataset.composeEmail;
        const matched =
          (leads || []).find((x) => String(x.id ?? "") === idStr && (!email || x.email === email)) ||
          (leads || []).find((x) => x.email === email) ||
          { email };
        openComposeModal(matched);
      });
    });
  }

  async function toggleStarLead(lead) {
    const nextStatus = lead.status === "starred" ? "new" : "starred";
    try {
      await api(`/api/leads/${lead.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function deleteLead(lead) {
    if (!confirm(`确定将客户「${lead.company_name}」移入回收站吗？可随时恢复。`)) return;
    try {
      await api(`/api/leads/${lead.id}`, { method: "DELETE" });
      showToast("已移入回收站");
      state.leadsSelection.delete(String(lead.id));
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function batchUpdateSelectedStatus(status) {
    const leads = getSelectedLeads();
    if (!leads.length) return;
    try {
      await Promise.all(
        leads.map((lead) =>
          api(`/api/leads/${lead.id}`, {
            method: "PATCH",
            body: JSON.stringify({ status }),
          })
        )
      );
      showToast(status === "starred" ? `已星标 ${leads.length} 位客户` : `已取消星标 ${leads.length} 位客户`);
      state.leadsSelection.clear();
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function batchDeleteSelectedLeads() {
    const leads = getSelectedLeads();
    if (!leads.length) return;
    if (!confirm(`确定将选中的 ${leads.length} 条客户移入回收站吗？可随时恢复。`)) return;
    try {
      await Promise.all(leads.map((lead) => api(`/api/leads/${lead.id}`, { method: "DELETE" })));
      showToast(`已将 ${leads.length} 条客户移入回收站`);
      state.leadsSelection.clear();
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function restoreLead(lead) {
    try {
      await api(`/api/leads/${lead.id}/restore`, { method: "POST", body: "{}" });
      showToast(`已恢复客户「${lead.company_name}」`);
      state.leadsSelection.delete(String(lead.id));
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function purgeLead(lead) {
    if (!confirm(`确定彻底删除客户「${lead.company_name}」吗？此操作不可恢复。`)) return;
    try {
      await api(`/api/leads/${lead.id}?purge=true`, { method: "DELETE" });
      showToast("客户已彻底删除");
      state.leadsSelection.delete(String(lead.id));
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function batchRestoreSelectedLeads() {
    const leads = getSelectedLeads();
    if (!leads.length) return;
    try {
      await Promise.all(
        leads.map((lead) => api(`/api/leads/${lead.id}/restore`, { method: "POST", body: "{}" }))
      );
      showToast(`已恢复 ${leads.length} 位客户`);
      state.leadsSelection.clear();
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function batchPurgeSelectedLeads() {
    const leads = getSelectedLeads();
    if (!leads.length) return;
    if (!confirm(`确定彻底删除选中的 ${leads.length} 条客户记录吗？此操作不可恢复。`)) return;
    try {
      await Promise.all(leads.map((lead) => api(`/api/leads/${lead.id}?purge=true`, { method: "DELETE" })));
      showToast(`已彻底删除 ${leads.length} 条客户记录`);
      state.leadsSelection.clear();
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function emptyTrash() {
    if (!state.leadsCache.length) {
      showToast("回收站已经是空的", true);
      return;
    }
    if (!confirm("确定彻底删除回收站中的全部客户记录吗？此操作不可恢复。")) return;
    try {
      const res = await api("/api/leads/trash/empty", { method: "POST", body: "{}" });
      showToast(res.message || "回收站已清空");
      state.leadsSelection.clear();
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function setLeadsView(view) {
    state.leadsView = view;
    state.leadsSelection.clear();
    const trashMode = view === "trash";

    document.getElementById("trashBtnLabel").textContent = trashMode ? "返回客户库" : "回收站";
    document.getElementById("trashNotice").classList.toggle("hidden", !trashMode);
    document.getElementById("btnExportCsv").classList.toggle("hidden", trashMode);
    document.getElementById("btnExportJson").classList.toggle("hidden", trashMode);

    ["btnBatchStar", "btnBatchUnstar", "btnBatchCopyEmail", "btnBatchExport", "btnBatchDelete"].forEach((id) => {
      document.getElementById(id).classList.toggle("hidden", trashMode);
    });
    ["btnBatchRestore", "btnBatchPurge"].forEach((id) => {
      document.getElementById(id).classList.toggle("hidden", !trashMode);
    });

    document.getElementById("leadsEmpty").textContent = trashMode ? "回收站暂无客户" : "暂无符合条件的客户资料";
    loadLeads();
  }

  function batchCopySelectedEmails() {
    const emails = getSelectedLeads()
      .map((lead) => String(lead.email || "").trim())
      .filter((email) => isValidEmail(email));
    if (!emails.length) {
      showToast("所选客户暂无可用的有效邮箱", true);
      return;
    }
    copyText(emails.join("\n"), `已复制 ${emails.length} 个邮箱`);
  }

  function csvCell(value) {
    const text = value === null || value === undefined ? "" : String(value);
    return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  }

  function downloadFile(filename, content, mime) {
    const url = URL.createObjectURL(new Blob([content], { type: mime }));
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function batchExportSelectedLeads() {
    const leads = getSelectedLeads();
    if (!leads.length) return;
    const header = ["ID", "公司名称", "官网", "国家", "行业", "联系人", "邮箱", "信息来源URL", "搜索引擎", "备注", "状态", "创建时间"];
    const rows = leads.map((lead) => [
      lead.id,
      lead.company_name,
      lead.website,
      lead.country,
      lead.industry,
      lead.contact_person,
      lead.email,
      lead.source_url,
      lead.source_provider,
      lead.notes,
      lead.status,
      lead.created_at,
    ]);
    const csv = [header, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
    // UTF-8 BOM 保证 Excel 正确显示中文
    downloadFile("tradescout-leads-selected.csv", `\ufeff${csv}`, "text/csv;charset=utf-8");
    showToast(`已导出 ${leads.length} 条客户记录`);
  }

  function collectEditModalLeadSnapshot() {
    return {
      id: document.getElementById("editLeadId").value,
      company_name: document.getElementById("editCompanyName").value.trim(),
      website: document.getElementById("editWebsite").value.trim(),
      country: document.getElementById("editCountry").value.trim(),
      industry: document.getElementById("editIndustry").value.trim(),
      email: document.getElementById("editEmail").value.trim(),
      status: document.getElementById("editStatus").value,
      notes: document.getElementById("editNotes").value.trim(),
    };
  }

  function syncEditModalEmailActions() {
    const snapshot = collectEditModalLeadSnapshot();
    const actionsEl = document.getElementById("editEmailActions");
    if (!isValidEmail(snapshot.email)) {
      actionsEl.classList.add("hidden");
      return;
    }
    const draft = readMailDraft();
    document.getElementById("editMailtoLink").href = buildMailtoUri(snapshot.email, draft.subject.trim(), draft.body.trim());
    actionsEl.classList.remove("hidden");
  }

  function openEditModal(lead) {
    document.getElementById("editLeadId").value = lead.id;
    document.getElementById("editCompanyName").value = lead.company_name || "";
    document.getElementById("editWebsite").value = lead.website || "";
    document.getElementById("editCountry").value = lead.country || "";
    document.getElementById("editIndustry").value = lead.industry || "";
    document.getElementById("editEmail").value = lead.email || "";
    document.getElementById("editStatus").value = lead.status || "new";
    document.getElementById("editNotes").value = lead.notes || "";
    syncEditModalEmailActions();
    document.getElementById("editModal").classList.remove("hidden");
  }

  function closeEditModal() {
    document.getElementById("editModal").classList.add("hidden");
  }

  function syncComposeMailtoAnchor() {
    const email = document.getElementById("composeTo").value.trim();
    const subject = document.getElementById("composeSubject").value;
    const body = document.getElementById("composeBody").value;
    document.getElementById("composeMailtoAnchor").href = buildMailtoUri(email, subject, body);
  }

  function formatDraftTime(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function updateComposeDraftStatus() {
    const el = document.getElementById("composeDraftStatus");
    if (!el) return;
    const draft = readMailDraft();
    el.textContent = draft.updated_at
      ? `草稿已保存在本机 · ${formatDraftTime(draft.updated_at)}`
      : "尚未保存草稿，编写内容后会自动保存";
  }

  // 保存草稿后同步刷新表格中已渲染的邮件链接，避免仍指向旧内容
  function refreshDraftMailtoLinks() {
    document.querySelectorAll(".email-mailto-link[data-email]").forEach((link) => {
      link.href = buildDraftMailto(link.dataset.email);
    });
    const editLink = document.getElementById("editMailtoLink");
    const editEmail = document.getElementById("editEmail")?.value.trim();
    if (editLink && isValidEmail(editEmail)) {
      editLink.href = buildDraftMailto(editEmail);
    }
  }

  function saveComposeDraft(silent) {
    clearTimeout(composeDraftTimer);
    composeDraftTimer = null;
    const subject = document.getElementById("composeSubject").value;
    const body = document.getElementById("composeBody").value;
    if (!writeMailDraft(subject, body)) {
      if (!silent) showToast("草稿保存失败，请检查浏览器本地存储设置", true);
      return;
    }
    refreshDraftMailtoLinks();
    updateComposeDraftStatus();
    if (!silent) showToast("草稿已保存，所有客户共用这份内容");
  }

  function scheduleComposeDraftSave() {
    clearTimeout(composeDraftTimer);
    composeDraftTimer = setTimeout(() => saveComposeDraft(true), 500);
  }

  function clearComposeDraft() {
    if (!confirm("确定清空草稿吗？清空后需要重新编写邮件内容。")) return;
    clearTimeout(composeDraftTimer);
    composeDraftTimer = null;
    clearMailDraft();
    document.getElementById("composeSubject").value = "";
    document.getElementById("composeBody").value = "";
    syncComposeMailtoAnchor();
    refreshDraftMailtoLinks();
    updateComposeDraftStatus();
    showToast("草稿已清空");
  }

  function openComposeModal(lead) {
    const email = String(lead.email || "").trim();
    if (!isValidEmail(email)) {
      showToast("该客户暂无有效邮箱地址", true);
      return;
    }
    const draft = readMailDraft();
    document.getElementById("composeTo").value = email;
    document.getElementById("composeSubject").value = draft.subject;
    document.getElementById("composeBody").value = draft.body;
    syncComposeMailtoAnchor();
    updateComposeDraftStatus();
    document.getElementById("composeModal").classList.remove("hidden");
  }

  function closeComposeModal() {
    // 关闭前保存一次，确保输入中的草稿不丢失
    saveComposeDraft(true);
    document.getElementById("composeModal").classList.add("hidden");
  }

  // ------------------------------------------------------------------
  // Tab 3: Settings
  // ------------------------------------------------------------------

  async function loadSettings() {
    try {
      const data = await api("/api/settings");
      const s = data.settings || {};
      const providers = data.search_providers || [];
      state.llmPresets = data.llm_presets || [];
      state.clearSerperKey = false;
      state.clearLlmKey = false;

      // Search providers dropdown
      const spSelect = document.getElementById("setSearchProvider");
      spSelect.innerHTML = providers
        .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
        .join("");
      spSelect.value = s.search_provider || "serper";

      // Serper key status
      const serperBadge = document.getElementById("serperKeyStatus");
      serperBadge.textContent = s.has_serper_api_key ? `已配置 (${s.serper_api_key})` : "未配置";
      serperBadge.className = `key-badge ${s.has_serper_api_key ? "set" : "unset"}`;
      document.getElementById("setSerperKey").value = "";
      document.getElementById("configWarningBtn").classList.toggle("hidden", Boolean(s.has_serper_api_key));

      document.getElementById("setSerperEndpoint").value = s.serper_endpoint || "https://google.serper.dev/search";
      document.getElementById("setSerperHl").value = s.serper_default_hl || "en";
      document.getElementById("setResultsPerQuery").value = s.search_results_per_query || 10;

      // LLM presets dropdown
      const llmPresetSelect = document.getElementById("setLlmPreset");
      llmPresetSelect.innerHTML = state.llmPresets
        .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
        .join("");
      llmPresetSelect.value = s.llm_provider_preset || "openai";

      document.getElementById("setLlmEnabled").checked = Boolean(s.llm_enabled);
      document.getElementById("setLlmBaseUrl").value = s.llm_base_url || "";
      document.getElementById("setLlmModel").value = s.llm_model || "";
      document.getElementById("setLlmTemp").value = s.llm_temperature ?? 0.2;

      const llmBadge = document.getElementById("llmKeyStatus");
      llmBadge.textContent = s.has_llm_api_key ? `已配置 (${s.llm_api_key})` : "未配置";
      llmBadge.className = `key-badge ${s.has_llm_api_key ? "set" : "unset"}`;
      document.getElementById("setLlmKey").value = "";

      // Crawler / Agent settings
      document.getElementById("setCrawlWebsites").checked = Boolean(s.crawl_websites);
      document.getElementById("setSearchCacheEnabled").checked = s.search_cache_enabled !== false;
      document.getElementById("setSearchCacheTtl").value = s.search_cache_ttl_hours || 168;
      document.getElementById("setMaxSites").value = s.max_sites_to_crawl || 12;
      document.getElementById("setCrawlTimeout").value = s.crawl_timeout_seconds || 8;
      document.getElementById("setMaxQueries").value = s.max_queries_per_task || 3;
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function collectSettingsPayload() {
    const payload = {
      search_provider: document.getElementById("setSearchProvider").value,
      serper_endpoint: document.getElementById("setSerperEndpoint").value.trim(),
      serper_default_hl: document.getElementById("setSerperHl").value.trim(),
      search_results_per_query: Number(document.getElementById("setResultsPerQuery").value || 10),
      llm_enabled: document.getElementById("setLlmEnabled").checked,
      llm_provider_preset: document.getElementById("setLlmPreset").value,
      llm_base_url: document.getElementById("setLlmBaseUrl").value.trim(),
      llm_model: document.getElementById("setLlmModel").value.trim(),
      llm_temperature: Number(document.getElementById("setLlmTemp").value || 0.2),
      crawl_websites: document.getElementById("setCrawlWebsites").checked,
      search_cache_enabled: document.getElementById("setSearchCacheEnabled").checked,
      search_cache_ttl_hours: Number(document.getElementById("setSearchCacheTtl").value || 168),
      max_sites_to_crawl: Number(document.getElementById("setMaxSites").value || 12),
      crawl_timeout_seconds: Number(document.getElementById("setCrawlTimeout").value || 8),
      max_queries_per_task: Number(document.getElementById("setMaxQueries").value || 3),
    };

    const serperKey = document.getElementById("setSerperKey").value.trim();
    if (serperKey) payload.serper_api_key = serperKey;
    if (state.clearSerperKey) payload.clear_serper_api_key = true;

    const llmKey = document.getElementById("setLlmKey").value.trim();
    if (llmKey) payload.llm_api_key = llmKey;
    if (state.clearLlmKey) payload.clear_llm_api_key = true;

    return payload;
  }

  function showTestResult(elId, ok, msg) {
    const el = document.getElementById(elId);
    el.textContent = msg;
    el.className = `test-result ${ok ? "ok" : "err"}`;
    el.classList.remove("hidden");
  }

  // ------------------------------------------------------------------
  // Event Wiring
  // ------------------------------------------------------------------

  function init() {
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.getElementById("configWarningBtn").addEventListener("click", () => switchTab("settings"));

    // 多值标签输入框（每个值渲染为独立标签）
    document.querySelectorAll(".tag-field").forEach((el) => createTagField(el.dataset.target));

    // Quick-fill chips (customizable per browser)
    document.querySelectorAll(".quick-chips").forEach((group) => {
      const targetId = group.dataset.target;
      const field = tagFields.get(targetId);
      if (!field) return;

      const defaults = normalizeQuickTags(
        Array.from(group.querySelectorAll(".chip")).map((chip) => chip.dataset.value)
      );

      // 标签容器与「+ 自定义」按钮、编辑面板互相独立，重绘标签不会破坏其他结构
      const list = document.createElement("div");
      list.className = "chip-list";
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "chip chip-edit";
      editBtn.dataset.action = "edit-quick-tags";
      editBtn.title = "自定义快捷标签（保存在本机浏览器）";
      editBtn.textContent = "+ 自定义";
      group.replaceChildren(list, editBtn);

      let editing = false;
      const renderChips = (tags) => renderQuickChips(list, tags, editing);
      // 本地无自定义列表时以 HTML 里的默认标签为准
      const currentTags = () => readQuickTags(targetId) || defaults;

      const exitEditing = () => {
        if (!editing) return;
        editing = false;
        activeQuickEditors.delete(exitEditing);
        editBtn.textContent = "+ 自定义";
        editBtn.title = "自定义快捷标签（保存在本机浏览器）";
        group.querySelector(".quick-editor")?.remove();
        renderChips(currentTags());
      };

      const enterEditing = () => {
        if (editing) return;
        closeQuickEditors(); // 同一时刻只允许一个标签组处于自定义状态
        editing = true;
        activeQuickEditors.add(exitEditing);
        editBtn.textContent = "完成";
        editBtn.title = "退出自定义";
        renderChips(currentTags());
        createQuickEditor(group, targetId, currentTags, renderChips, exitEditing);
        showToast("点标签后的 × 直接删除，输入框回车添加");
      };

      migrateLegacyQuickTags(targetId, defaults);
      renderChips(currentTags());

      group.addEventListener("click", (e) => {
        const chip = e.target.closest(".chip");
        if (!chip) return;
        // 自定义状态下的 × 直接删除该标签并即时保存
        const removeBtn = e.target.closest("[data-remove]");
        if (removeBtn) {
          const tag = removeBtn.dataset.remove;
          const next = currentTags().filter((value) => value.toLowerCase() !== tag.toLowerCase());
          writeQuickTags(targetId, next);
          renderChips(next);
          showToast(`已删除「${tag}」`);
          return;
        }
        if (chip.dataset.action === "edit-quick-tags") {
          if (editing) {
            exitEditing();
          } else {
            enterEditing();
          }
          return;
        }
        if (chip.dataset.value) field.toggle(chip.dataset.value);
      });
    });

    // Search form submit
    document.getElementById("searchForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      // 输入框里尚未回车确认的文字先转成标签
      ["inputIndustry", "inputCountry", "inputKeywords"].forEach((targetId) => {
        tagFields.get(targetId)?.commitEntry();
      });
      const industry = document.getElementById("inputIndustry").value.trim();
      const country = document.getElementById("inputCountry").value.trim();
      if (!industry || !country) {
        showToast("请至少填写目标行业与目标国家 / 地区", true);
        tagFields.get(industry ? "inputCountry" : "inputIndustry")?.focus();
        return;
      }
      const btn = document.getElementById("btnStartSearch");
      btn.disabled = true;
      try {
        const res = await api("/api/tasks", {
          method: "POST",
          body: JSON.stringify({
            industry,
            country,
            keywords: document.getElementById("inputKeywords").value.trim(),
            max_queries: Number(document.getElementById("selectDepth").value),
            crawl_websites: document.getElementById("chkCrawl").checked,
          }),
        });
        showToast("搜索任务已启动");
        await loadTasks();
        await selectTask(res.task.id);
      } catch (err) {
        showToast(err.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("btnRefreshTasks").addEventListener("click", loadTasks);

    // Leads filters & exports
    document.getElementById("btnApplyFilter").addEventListener("click", loadLeads);
    document.getElementById("btnResetFilter").addEventListener("click", () => {
      document.getElementById("filterQ").value = "";
      document.getElementById("filterCountry").value = "";
      document.getElementById("filterIndustry").value = "";
      document.getElementById("filterStatus").value = "";
      document.getElementById("filterHasEmail").checked = false;
      loadLeads();
    });

    // 客户库全选与批量操作
    document.getElementById("leadsSelectAll").addEventListener("change", (event) => {
      if (event.target.checked) {
        state.leadsCache.forEach((lead) => state.leadsSelection.add(String(lead.id)));
      } else {
        state.leadsSelection.clear();
      }
      updateLeadsSelectionUI();
    });
    document.getElementById("btnBatchStar").addEventListener("click", () => batchUpdateSelectedStatus("starred"));
    document.getElementById("btnBatchUnstar").addEventListener("click", () => batchUpdateSelectedStatus("new"));
    document.getElementById("btnBatchCopyEmail").addEventListener("click", batchCopySelectedEmails);
    document.getElementById("btnBatchExport").addEventListener("click", batchExportSelectedLeads);
    document.getElementById("btnBatchDelete").addEventListener("click", batchDeleteSelectedLeads);
    document.getElementById("btnBatchRestore").addEventListener("click", batchRestoreSelectedLeads);
    document.getElementById("btnBatchPurge").addEventListener("click", batchPurgeSelectedLeads);
    document.getElementById("btnBatchClear").addEventListener("click", () => {
      state.leadsSelection.clear();
      updateLeadsSelectionUI();
    });

    // 回收站
    document.getElementById("btnTrashToggle").addEventListener("click", () => {
      setLeadsView(state.leadsView === "trash" ? "active" : "trash");
    });
    document.getElementById("btnEmptyTrash").addEventListener("click", emptyTrash);

    const buildExportUrl = (fmt) => {
      const params = new URLSearchParams({ format: fmt });
      const q = document.getElementById("filterQ").value.trim();
      const country = document.getElementById("filterCountry").value.trim();
      const industry = document.getElementById("filterIndustry").value.trim();
      const status = document.getElementById("filterStatus").value;
      if (q) params.set("q", q);
      if (country) params.set("country", country);
      if (industry) params.set("industry", industry);
      if (status) params.set("status", status);
      if (document.getElementById("filterHasEmail").checked) params.set("has_email", "true");
      return `/api/leads/export?${params.toString()}`;
    };
    document.getElementById("btnExportCsv").addEventListener("click", () => {
      window.location.href = buildExportUrl("csv");
    });
    document.getElementById("btnExportJson").addEventListener("click", () => {
      window.location.href = buildExportUrl("json");
    });

    // Edit modal
    document.getElementById("btnCloseModal").addEventListener("click", closeEditModal);
    document.getElementById("btnCancelModal").addEventListener("click", closeEditModal);
    document.querySelector("#editModal .modal-backdrop").addEventListener("click", closeEditModal);
    ["editEmail", "editCompanyName", "editIndustry", "editCountry", "editWebsite"].forEach((id) => {
      document.getElementById(id).addEventListener("input", syncEditModalEmailActions);
    });
    document.getElementById("btnEditCompose").addEventListener("click", () => {
      openComposeModal(collectEditModalLeadSnapshot());
    });
    document.getElementById("btnEditCopyEmail").addEventListener("click", () => {
      const email = document.getElementById("editEmail").value.trim();
      if (email) copyText(email, "邮箱已复制到剪贴板");
    });

    // Compose mailto modal
    document.getElementById("btnCloseComposeModal").addEventListener("click", closeComposeModal);
    document.getElementById("btnCancelComposeModal").addEventListener("click", closeComposeModal);
    document.querySelector("#composeModal .modal-backdrop").addEventListener("click", closeComposeModal);
    document.getElementById("composeSubject").addEventListener("input", () => {
      syncComposeMailtoAnchor();
      scheduleComposeDraftSave();
    });
    document.getElementById("composeBody").addEventListener("input", () => {
      syncComposeMailtoAnchor();
      scheduleComposeDraftSave();
    });
    document.getElementById("btnComposeSave").addEventListener("click", () => saveComposeDraft(false));
    document.getElementById("btnComposeClear").addEventListener("click", clearComposeDraft);
    document.getElementById("btnComposeCopyEmail").addEventListener("click", () => {
      const email = document.getElementById("composeTo").value.trim();
      if (email) copyText(email, "邮箱已复制到剪贴板");
    });
    document.getElementById("btnComposeCopyAll").addEventListener("click", () => {
      const subject = document.getElementById("composeSubject").value.trim();
      const body = document.getElementById("composeBody").value.trim();
      copyText(`Subject: ${subject}\n\n${body}`, "邮件主题与正文已复制到剪贴板");
    });
    document.getElementById("editLeadForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = document.getElementById("editLeadId").value;
      try {
        await api(`/api/leads/${id}`, {
          method: "PATCH",
          body: JSON.stringify({
            company_name: document.getElementById("editCompanyName").value.trim(),
            website: document.getElementById("editWebsite").value.trim(),
            country: document.getElementById("editCountry").value.trim(),
            industry: document.getElementById("editIndustry").value.trim(),
            email: document.getElementById("editEmail").value.trim(),
            status: document.getElementById("editStatus").value,
            notes: document.getElementById("editNotes").value.trim(),
          }),
        });
        closeEditModal();
        showToast("客户信息已更新");
        await loadLeads();
        await loadStats();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    // Settings presets & actions
    document.getElementById("setLlmPreset").addEventListener("change", (e) => {
      const preset = state.llmPresets.find((p) => p.id === e.target.value);
      if (!preset || preset.id === "custom") return;
      document.getElementById("setLlmBaseUrl").value = preset.base_url;
      document.getElementById("setLlmModel").value = preset.default_model;
    });

    document.getElementById("btnClearSerperKey").addEventListener("click", () => {
      state.clearSerperKey = true;
      document.getElementById("setSerperKey").value = "";
      const badge = document.getElementById("serperKeyStatus");
      badge.textContent = "待清空（请点击保存）";
      badge.className = "key-badge unset";
    });

    document.getElementById("btnClearLlmKey").addEventListener("click", () => {
      state.clearLlmKey = true;
      document.getElementById("setLlmKey").value = "";
      const badge = document.getElementById("llmKeyStatus");
      badge.textContent = "待清空（请点击保存）";
      badge.className = "key-badge unset";
    });

    document.getElementById("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/settings", {
          method: "PUT",
          body: JSON.stringify(collectSettingsPayload()),
        });
        showToast("系统设置已保存到本地数据库");
        await loadSettings();
      } catch (err) {
        showToast(err.message, true);
      }
    });

    document.getElementById("btnTestSearch").addEventListener("click", async () => {
      const btn = document.getElementById("btnTestSearch");
      btn.disabled = true;
      try {
        const res = await api("/api/settings/test-search", {
          method: "POST",
          body: JSON.stringify(collectSettingsPayload()),
        });
        showTestResult("searchTestResult", res.ok, res.message);
      } catch (err) {
        showTestResult("searchTestResult", false, err.message);
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById("btnTestLlm").addEventListener("click", async () => {
      const btn = document.getElementById("btnTestLlm");
      btn.disabled = true;
      try {
        const res = await api("/api/settings/test-llm", {
          method: "POST",
          body: JSON.stringify(collectSettingsPayload()),
        });
        showTestResult("llmTestResult", res.ok, res.message);
      } catch (err) {
        showTestResult("llmTestResult", false, err.message);
      } finally {
        btn.disabled = false;
      }
    });

    // Initial load
    loadStats();
    loadSettings();
    loadTasks();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
