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
    composeLead: null,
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

  function buildEmailDraft(lead) {
    const company = String(lead.company_name || "").trim() || "your company";
    const contact = String(lead.contact_person || "").trim();
    const industry = String(lead.industry || "").trim() || "your industry";
    const country = String(lead.country || "").trim();
    const website = String(lead.website || "").trim();

    const greeting = contact ? `Dear ${contact},` : `Dear ${company} Team,`;
    const locationPart = country ? ` in ${country}` : "";
    const websitePart = website ? `\nCompany Website: ${website}` : "";

    const subject = `B2B Cooperation Inquiry - ${industry} (${company})`;
    const body =
      `${greeting}\n\n` +
      `I hope this email finds you well.\n\n` +
      `We came across ${company}${locationPart} while researching partners in the ${industry} sector and would love to explore potential B2B supply or distribution cooperation.` +
      `${websitePart}\n\n` +
      `If this aligns with your sourcing needs, please let us know and we would be happy to share our product catalog and quotation.\n\n` +
      `Best regards,\n` +
      `[Your Name]\n` +
      `[Your Company]`;

    return { subject, body };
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

  const QUICK_TAGS_PREFIX = "tradescout.quickTags.";

  function readQuickTags(targetId) {
    try {
      const raw = localStorage.getItem(QUICK_TAGS_PREFIX + targetId);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return null;
      return parsed.filter((tag) => typeof tag === "string" && tag.trim());
    } catch {
      return null;
    }
  }

  function writeQuickTags(targetId, tags) {
    try {
      localStorage.setItem(QUICK_TAGS_PREFIX + targetId, JSON.stringify(tags));
    } catch {
      // 浏览器禁用本地存储时仅当前页面生效
    }
  }

  function removeQuickTags(targetId) {
    try {
      localStorage.removeItem(QUICK_TAGS_PREFIX + targetId);
    } catch {
      // ignore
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
    return normalizeQuickTags(String(text || "").split(/[,，]/)).slice(0, 16);
  }

  // 自定义标签只做增量合并，不再覆盖默认标签
  function mergeQuickTags(defaults, custom) {
    return normalizeQuickTags([...(defaults || []), ...(custom || [])]);
  }

  function renderQuickChips(list, tags) {
    list.innerHTML = tags
      .map(
        (tag) =>
          `<button type="button" class="chip" data-value="${escapeHtml(tag)}">${escapeHtml(tag)}</button>`
      )
      .join("");
  }

  function closeQuickEditors() {
    document.querySelectorAll(".quick-editor").forEach((editor) => editor.remove());
  }

  // 快捷标签点击统一按多值追加/取消，避免覆盖输入框里已有的内容
  function toggleQuickTag(input, tag) {
    const values = input.value
      .split(/[,，]/)
      .map((value) => value.trim())
      .filter(Boolean);
    const index = values.findIndex((value) => value.toLowerCase() === tag.toLowerCase());
    if (index >= 0) {
      values.splice(index, 1);
    } else {
      values.push(tag);
    }
    input.value = values.join(", ");
    input.focus();
  }

  function openQuickTagEditor(group, targetId, defaults, renderChips) {
    if (group.querySelector(".quick-editor")) return;
    closeQuickEditors(); // 同一时刻只允许一个编辑面板，避免多个面板互相覆盖标签状态

    const defaultKeys = new Set(defaults.map((tag) => tag.toLowerCase()));
    const customTags = (readQuickTags(targetId) || []).filter(
      (tag) => !defaultKeys.has(tag.toLowerCase())
    );
    const editor = document.createElement("div");
    editor.className = "quick-editor";
    editor.innerHTML = `
      <input type="text" class="quick-editor-input" placeholder="用逗号分隔，追加到默认标签之后" />
      <button type="button" class="btn btn-primary btn-sm" data-action="save">保存</button>
      <button type="button" class="btn btn-ghost btn-sm" data-action="reset">恢复默认</button>
      <button type="button" class="btn btn-ghost btn-sm" data-action="cancel">取消</button>
    `;
    const input = editor.querySelector(".quick-editor-input");
    input.value = customTags.join(", ");
    group.appendChild(editor);
    input.focus();
    input.select();

    const save = () => {
      // 默认标签已单独渲染，自定义列表里不再重复保存它们
      const tags = parseQuickTags(input.value).filter((tag) => !defaultKeys.has(tag.toLowerCase()));
      writeQuickTags(targetId, tags);
      renderChips(tags);
      editor.remove();
      showToast("快捷标签已保存");
    };

    editor.addEventListener("click", (e) => {
      const action = e.target.closest("[data-action]")?.dataset.action;
      if (action === "save") {
        save();
      } else if (action === "reset") {
        removeQuickTags(targetId);
        renderChips([]);
        editor.remove();
        showToast("已恢复默认快捷标签");
      } else if (action === "cancel") {
        editor.remove();
      }
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        save();
      } else if (e.key === "Escape") {
        editor.remove();
      }
    });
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
    if (!items.length) {
      tbody.innerHTML = "";
      emptyEl.classList.remove("hidden");
      return;
    }
    emptyEl.classList.add("hidden");

    tbody.innerHTML = items
      .map(
        (lead) => `
        <tr data-lead-id="${lead.id}">
          <td>
            <div class="company-cell">${escapeHtml(lead.company_name)}</div>
            ${lead.notes ? `<div class="note-sub">${escapeHtml(lead.notes)}</div>` : ""}
          </td>
          <td>${renderWebsiteLink(lead.website)}</td>
          <td>${escapeHtml(lead.country)}</td>
          <td>${escapeHtml(lead.industry)}</td>
          <td>${renderEmailCell(lead)}</td>
          <td>${renderSourceCell(lead)}</td>
          <td>
            <div class="row-actions">
              <button class="star-btn ${lead.status === "starred" ? "starred" : ""}" title="星标/取消星标" data-action="star">★</button>
              <button class="btn btn-ghost btn-sm" data-action="edit">编辑</button>
              <button class="btn btn-danger-ghost" data-action="delete">删除</button>
            </div>
          </td>
        </tr>`
      )
      .join("");

    bindEmailActions(tbody, items);
    tbody.querySelectorAll("tr").forEach((row) => {
      const leadId = Number(row.dataset.leadId);
      const lead = items.find((x) => x.id === leadId);
      if (!lead) return;

      row.querySelector('[data-action="star"]').addEventListener("click", () => toggleStarLead(lead));
      row.querySelector('[data-action="edit"]').addEventListener("click", () => openEditModal(lead));
      row.querySelector('[data-action="delete"]').addEventListener("click", () => deleteLead(lead));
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
    const draft = buildEmailDraft(lead);
    const mailtoHref = buildMailtoUri(email, draft.subject, draft.body);
    return `
      <div class="email-cell">
        <a class="email-mailto-link" href="${escapeHtml(mailtoHref)}" title="点击调用系统默认邮件客户端">${escapeHtml(email)}</a>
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
    if (!confirm(`确定删除客户「${lead.company_name}」吗？`)) return;
    try {
      await api(`/api/leads/${lead.id}`, { method: "DELETE" });
      showToast("已删除客户记录");
      await loadLeads();
      await loadStats();
    } catch (err) {
      showToast(err.message, true);
    }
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
    const draft = buildEmailDraft(snapshot);
    document.getElementById("editMailtoLink").href = buildMailtoUri(snapshot.email, draft.subject, draft.body);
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

  function openComposeModal(lead) {
    const email = String(lead.email || "").trim();
    if (!isValidEmail(email)) {
      showToast("该客户暂无有效邮箱地址", true);
      return;
    }
    state.composeLead = { ...lead, email };
    const draft = buildEmailDraft(state.composeLead);
    document.getElementById("composeTo").value = email;
    document.getElementById("composeSubject").value = draft.subject;
    document.getElementById("composeBody").value = draft.body;
    syncComposeMailtoAnchor();
    document.getElementById("composeModal").classList.remove("hidden");
  }

  function closeComposeModal() {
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

    // Quick-fill chips (customizable per browser)
    document.querySelectorAll(".quick-chips").forEach((group) => {
      const targetId = group.dataset.target;
      const targetInput = document.getElementById(targetId);
      if (!targetInput) return;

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

      const renderChips = (custom) => renderQuickChips(list, mergeQuickTags(defaults, custom));
      renderChips(readQuickTags(targetId) || []);

      group.addEventListener("click", (e) => {
        const chip = e.target.closest(".chip");
        if (!chip) return;
        if (chip.dataset.action === "edit-quick-tags") {
          openQuickTagEditor(group, targetId, defaults, renderChips);
          return;
        }
        toggleQuickTag(targetInput, chip.dataset.value);
      });
    });

    // Search form submit
    document.getElementById("searchForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("btnStartSearch");
      btn.disabled = true;
      try {
        const res = await api("/api/tasks", {
          method: "POST",
          body: JSON.stringify({
            industry: document.getElementById("inputIndustry").value.trim(),
            country: document.getElementById("inputCountry").value.trim(),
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
    document.getElementById("composeSubject").addEventListener("input", syncComposeMailtoAnchor);
    document.getElementById("composeBody").addEventListener("input", syncComposeMailtoAnchor);
    document.getElementById("btnComposeReset").addEventListener("click", () => {
      if (!state.composeLead) return;
      const draft = buildEmailDraft(state.composeLead);
      document.getElementById("composeSubject").value = draft.subject;
      document.getElementById("composeBody").value = draft.body;
      syncComposeMailtoAnchor();
      showToast("已恢复默认邮件模板");
    });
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
