(() => {
  "use strict";

  const NODE_WIDTH = 224;
  const GRID_SNAP = 8;

  const state = {
    schema: { categories: [], nodes: {} },
    catColor: {},
    catName: {},
    flows: [],
    currentFlowId: "demo_notepad",
    graph: { name: "未命名流程", nodes: [], edges: [] },
    selectedNodeId: null,
    selectedEdgeId: null,
    view: { x: 40, y: 40, zoom: 1 },
    running: false,
    nodeStatus: {}, // nodeId -> { status, ms, error }
    activeEdgeId: null,
    logs: [],
    unreadLogs: 0,
    vars: {},
    compiledCode: "",
    history: [],
    historyIndex: -1,
    activeTab: "inspector",
    ctxWorldPos: { x: 200, y: 200 },
    targets: [],
    flylanAgents: [],
    fb: { configured: false, config: {}, runner: {}, error: "" },
    selectedTargetId: "",
  };

  // DOM refs
  const $ = (id) => document.getElementById(id);
  const elFlowSelect = $("flowListSelect");
  const elFlowName = $("flowNameInput");
  const elTargetSelect = $("targetSelect");
  const elTargetDialog = $("targetDialog");
  const elTargetList = $("targetList");
  const elPaletteSearch = $("paletteSearch");
  const elPaletteList = $("paletteList");
  const elStage = $("canvasStage");
  const elWorld = $("canvasWorld");
  const elEdgesGroup = $("edgesGroup");
  const elDraftWire = $("draftWire");
  const elNodesLayer = $("nodesLayer");
  const elZoomLabel = $("zoomLabel");
  const elStatusDot = $("runStatusDot");
  const elStatusText = $("runStatusText");
  const elInspector = $("inspectorBody");
  const elCompiledCode = $("compiledCodeEl");
  const elCompileMeta = $("compileMeta");
  const elCompileWarnings = $("compileWarnings");
  const elConsoleList = $("consoleList");
  const elLogBadge = $("logBadge");
  const elVarsList = $("varsList");
  const elRunBtn = $("btnRunToggle");
  const elRunIcon = $("runBtnIcon");
  const elRunText = $("runBtnText");
  const elUndo = $("btnUndo");
  const elRedo = $("btnRedo");
  const elCtxMenu = $("contextMenu");
  const elCtxSearch = $("ctxSearch");
  const elCtxList = $("ctxList");
  const elWinDialog = $("windowDialog");
  const elWinDialogList = $("windowDialogList");

  let compileTimer = null;

  // ---------- Utilities ----------
  function escHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function genId(prefix = "n") {
    return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
  }

  function snap(v) {
    return Math.round(v / GRID_SNAP) * GRID_SNAP;
  }

  function toast(msg, kind = "info") {
    const stack = $("toastStack");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 200ms ease";
      setTimeout(() => el.remove(), 220);
    }, 2800);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    return await res.json();
  }

  function screenToWorld(clientX, clientY) {
    const rect = elStage.getBoundingClientRect();
    return {
      x: (clientX - rect.left - state.view.x) / state.view.zoom,
      y: (clientY - rect.top - state.view.y) / state.view.zoom,
    };
  }

  function pushHistory() {
    const snapshot = JSON.stringify(state.graph);
    if (state.historyIndex >= 0 && state.history[state.historyIndex] === snapshot) return;
    state.history = state.history.slice(0, state.historyIndex + 1);
    state.history.push(snapshot);
    if (state.history.length > 40) state.history.shift();
    state.historyIndex = state.history.length - 1;
    updateUndoButtons();
  }

  function updateUndoButtons() {
    elUndo.disabled = state.historyIndex <= 0;
    elRedo.disabled = state.historyIndex >= state.history.length - 1;
  }

  function undo() {
    if (state.historyIndex <= 0) return;
    state.historyIndex -= 1;
    state.graph = JSON.parse(state.history[state.historyIndex]);
    elFlowName.value = state.graph.name || "未命名流程";
    state.selectedNodeId = null;
    state.selectedEdgeId = null;
    updateUndoButtons();
    renderAll();
    scheduleCompile();
  }

  function redo() {
    if (state.historyIndex >= state.history.length - 1) return;
    state.historyIndex += 1;
    state.graph = JSON.parse(state.history[state.historyIndex]);
    elFlowName.value = state.graph.name || "未命名流程";
    state.selectedNodeId = null;
    state.selectedEdgeId = null;
    updateUndoButtons();
    renderAll();
    scheduleCompile();
  }

  // ---------- Init & Boot ----------
  function initStaticIcons() {
    $("paletteSearchIcon").innerHTML = FlowIcons.get("search", 13);
    $("btnManageTargets").innerHTML = FlowIcons.get("server", 14);
    elUndo.innerHTML = FlowIcons.get("undo", 14);
    elRedo.innerHTML = FlowIcons.get("redo", 14);
    updateRunButtonUI();
  }

  async function boot() {
    initStaticIcons();
    const schema = await api("/api/schema");
    state.schema = schema;
    for (const c of schema.categories) {
      state.catColor[c.id] = c.color;
      state.catName[c.id] = c.name;
    }

    renderPalette();
    await refreshTargets();
    await refreshFlyButter(true);
    await refreshFlowList();

    if (state.flows.length > 0) {
      await loadFlow(state.flows[0].id);
    } else {
      createNewFlow();
    }

    connectEvents();
    bindEvents();
  }

  function renderTargetSelect() {
    const prev = state.selectedTargetId;
    let html = '<option value="">本机执行</option>';
    const onlineFly = (state.flylanAgents || []).filter((a) => a.online);
    if (onlineFly.length) {
      html += '<optgroup label="FlyLan 在线电脑">';
      html += onlineFly
        .map((a) => {
          const disp = a.alias || a.name || a.id;
          return `<option value="flylan:${escHtml(a.id)}">FlyLan: ${escHtml(disp)}</option>`;
        })
        .join("");
      html += "</optgroup>";
    }
    if (state.targets.length) {
      html += '<optgroup label="手动 FlowAgent 主机">';
      html += state.targets.map((t) => `<option value="${escHtml(t.id)}">远程: ${escHtml(t.name)}</option>`).join("");
      html += "</optgroup>";
    }
    elTargetSelect.innerHTML = html;
    const validIds = new Set([
      ...onlineFly.map((a) => `flylan:${a.id}`),
      ...state.targets.map((t) => t.id),
    ]);
    if (prev && validIds.has(prev)) {
      elTargetSelect.value = prev;
    } else {
      state.selectedTargetId = "";
      elTargetSelect.value = "";
    }
    elTargetSelect.classList.toggle("is-remote", Boolean(state.selectedTargetId));
  }

  function getSelectedTargetLabel() {
    if (!state.selectedTargetId) return "";
    if (state.selectedTargetId.startsWith("flylan:")) {
      const aid = state.selectedTargetId.slice(7);
      const a = (state.flylanAgents || []).find((x) => x.id === aid);
      return `FlyLan: ${(a && (a.alias || a.name)) || aid}`;
    }
    const t = state.targets.find((x) => x.id === state.selectedTargetId);
    return t ? `远程: ${t.name}` : "";
  }

  async function refreshTargets() {
    try {
      const res = await api("/api/targets");
      state.targets = res.targets || [];
    } catch (_) {
      state.targets = [];
    }
    renderTargetSelect();
    renderTargetManagerList();
  }

  async function refreshFlyButter(fetchAgents = true) {
    try {
      const res = await api(`/api/flybutter/status?fetch=${fetchAgents ? "1" : "0"}`);
      state.fb = {
        configured: Boolean(res.configured),
        config: res.config || {},
        runner: res.runner || {},
        error: res.error || "",
      };
      if (fetchAgents && Array.isArray(res.agents)) {
        state.flylanAgents = res.agents;
      }
    } catch (_) {
      state.fb = { configured: false, config: {}, runner: {}, error: "" };
    }
    renderTargetSelect();
    renderFlyButterUI();
    updateRunButtonUI();
  }

  function renderFlyButterUI() {
    const cfg = state.fb.config || {};
    const onlineCnt = (state.flylanAgents || []).filter((a) => a.online).length;
    const connected = Boolean(state.fb.configured && !state.fb.error);
    const mgrBtn = $("btnManageTargets");
    if (mgrBtn) mgrBtn.classList.toggle("fb-online", connected);

    const inpSrv = $("inpFbServer");
    if (inpSrv && document.activeElement !== inpSrv) inpSrv.value = cfg.server || "";
    const inpTok = $("inpFbToken");
    if (inpTok && document.activeElement !== inpTok) inpTok.value = cfg.token || "";

    const dot = $("fbRunnerDot");
    const stText = $("fbRunnerStatusText");
    if (dot && stText) {
      if (connected) {
        dot.className = "status-dot running";
        stText.textContent = `已连接 FlyButter 中心 · ${onlineCnt} 台 FlyLan 在线电脑可用于抓图与调试`;
      } else if (state.fb.configured && state.fb.error) {
        dot.className = "status-dot error";
        stText.textContent = `连接异常：${state.fb.error}`;
      } else {
        dot.className = "status-dot";
        stText.textContent = "尚未连接 FlyButter（可不连接，直接点顶部「导出流程包」上传到网页）";
      }
    }

    const listEl = $("fbAgentList");
    if (!listEl) return;
    if (!state.fb.configured) {
      listEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:12px;">填写上方 FlyButter「自动脚本」插件的接口地址与令牌后，将自动列出所有 FlyLan 在线电脑。</div>';
      return;
    }
    if (state.fb.error && !(state.flylanAgents || []).length) {
      listEl.innerHTML = `<div style="padding:12px;color:#fca5a5;font-size:12px;">连接提示：${escHtml(state.fb.error)}</div>`;
      return;
    }
    const sorted = (state.flylanAgents || []).slice().sort((a, b) => Number(b.online) - Number(a.online));
    if (!sorted.length) {
      listEl.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:12px;">FlyLan 中暂无电脑，请先在 FlyLan 插件中安装被控端。</div>';
      return;
    }
    listEl.innerHTML = sorted
      .map((a) => {
        const disp = a.alias || a.name || a.id;
        const sub = [a.alias && a.name ? a.name : "", a.version ? `v${a.version}` : ""].filter(Boolean).join(" · ");
        return `
        <div class="target-row">
          <div class="target-row-info">
            <div class="target-row-name">${escHtml(disp)} <span class="${a.online ? "fb-pill-online" : "fb-pill-offline"}">${a.online ? "在线" : "离线"}</span></div>
            <div class="target-row-url">${escHtml(sub || a.id)}</div>
          </div>
          <div class="target-row-actions">
            ${a.online ? `<button type="button" class="btn btn-xs btn-secondary" data-fb-ping="${escHtml(a.id)}">测速</button>` : ""}
            ${a.online ? `<button type="button" class="btn btn-xs btn-ghost" data-fb-use="${escHtml(a.id)}">选用</button>` : ""}
          </div>
        </div>`;
      })
      .join("");

    listEl.querySelectorAll("[data-fb-ping]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        btn.textContent = "...";
        const res = await api("/api/targets/ping", {
          method: "POST",
          body: JSON.stringify({ id: `flylan:${btn.dataset.fbPing}` }),
        });
        btn.disabled = false;
        btn.textContent = "测速";
        if (res.ok) {
          toast(`FlyLan 通道正常 · ${res.hostname || ""} (${res.screen_width}×${res.screen_height}) · ${res.latency_ms}ms`, "ok");
        } else {
          toast(res.error || "通道测试失败（请确认 FlyLan 已升级到 v1.2.2-pre.1+）", "err");
        }
      });
    });

    listEl.querySelectorAll("[data-fb-use]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedTargetId = `flylan:${btn.dataset.fbUse}`;
        elTargetSelect.value = state.selectedTargetId;
        elTargetSelect.classList.add("is-remote");
        elTargetDialog.close();
        updateRunButtonUI();
        toast(`已切换执行目标：${getSelectedTargetLabel()}`, "ok");
      });
    });
  }

  async function exportCurrentFlowBundle() {
    state.graph.name = elFlowName.value.trim() || "未命名流程";
    const res = await api("/api/export/bundle", {
      method: "POST",
      body: JSON.stringify({
        name: state.graph.name,
        graph: state.graph,
      }),
    });
    if (!res.ok) {
      toast(res.error || "导出流程包失败", "err");
      return;
    }
    try {
      const blob = new Blob([JSON.stringify(res.bundle, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = res.filename || `${state.graph.name}.flow.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (_) {
      // File is also saved in exports/ on disk
    }
    toast(`已导出流程包 exports/${res.filename}（${res.paramCount || 0} 个参数，${res.templateCount || 0} 张模板图），可直接上传 FlyButter`, "ok");
  }

  async function pushCurrentFlowToFlyButter() {
    if (!state.fb.configured) {
      toast("请先配置 FlyButter 接口地址与执行器令牌", "err");
      await refreshFlyButter(false);
      elTargetDialog.showModal();
      return;
    }
    state.graph.name = elFlowName.value.trim() || "未命名流程";
    const res = await api("/api/flybutter/upload_flow", {
      method: "POST",
      body: JSON.stringify({
        name: state.graph.name,
        graph: state.graph,
      }),
    });
    if (res.ok) {
      const f = res.flow || {};
      toast(`已推送「${f.name || state.graph.name}」到 FlyButter 流程库（${(f.params || []).length} 个参数）`, "ok");
    } else {
      toast(res.error || "推送失败", "err");
    }
  }

  function renderTargetManagerList() {
    if (!state.targets.length) {
      elTargetList.innerHTML = '<div style="padding:12px;color:var(--text-muted);font-size:12px;">尚未添加远程被控电脑，在下方填入局域网 IP 添加。</div>';
      return;
    }
    elTargetList.innerHTML = state.targets
      .map(
        (t) => `
      <div class="target-row">
        <div class="target-row-info">
          <div class="target-row-name">${escHtml(t.name)}</div>
          <div class="target-row-url">${escHtml(t.url)}${t.token ? " · 已设 Token" : ""}</div>
        </div>
        <div class="target-row-actions">
          <button type="button" class="btn btn-xs btn-secondary" data-ping-id="${escHtml(t.id)}">测速</button>
          <button type="button" class="btn btn-xs btn-ghost" data-use-id="${escHtml(t.id)}">选用</button>
          <button type="button" class="btn btn-xs btn-danger-ghost" data-del-id="${escHtml(t.id)}">删除</button>
        </div>
      </div>`
      )
      .join("");

    elTargetList.querySelectorAll("[data-ping-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        btn.textContent = "...";
        const res = await api("/api/targets/ping", { method: "POST", body: JSON.stringify({ id: btn.dataset.pingId }) });
        btn.disabled = false;
        btn.textContent = "测速";
        if (res.ok) {
          toast(`连通正常 · ${res.hostname} (${res.screen_width}×${res.screen_height}) · ${res.latency_ms}ms`, "ok");
        } else {
          toast(res.error || "连接失败", "err");
        }
      });
    });

    elTargetList.querySelectorAll("[data-use-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedTargetId = btn.dataset.useId;
        elTargetSelect.value = state.selectedTargetId;
        elTargetSelect.classList.add("is-remote");
        elTargetDialog.close();
        updateRunButtonUI();
        toast("已切换为远程目标执行模式", "ok");
      });
    });

    elTargetList.querySelectorAll("[data-del-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api(`/api/targets/${encodeURIComponent(btn.dataset.delId)}`, { method: "DELETE" });
        await refreshTargets();
        updateRunButtonUI();
      });
    });
  }

  async function refreshFlowList() {
    const res = await api("/api/flows");
    state.flows = res.flows || [];
    elFlowSelect.innerHTML = state.flows.length
      ? state.flows.map((f) => `<option value="${escHtml(f.id)}">${escHtml(f.name)} (${f.nodeCount})</option>`).join("")
      : '<option value="">暂无已保存流程</option>';
    if (state.currentFlowId) {
      elFlowSelect.value = state.currentFlowId;
    }
  }

  async function loadFlow(flowId) {
    const res = await api(`/api/flows/${encodeURIComponent(flowId)}`);
    if (!res.ok) {
      toast(res.error || "加载流程失败", "err");
      return;
    }
    state.currentFlowId = res.id;
    state.graph = res.flow;
    state.selectedNodeId = null;
    state.selectedEdgeId = null;
    state.nodeStatus = {};
    elFlowName.value = state.graph.name || res.id;
    elFlowSelect.value = res.id;
    state.history = [];
    state.historyIndex = -1;
    pushHistory();
    renderAll();
    requestAnimationFrame(() => fitView());
    scheduleCompile(0);
  }

  function createNewFlow() {
    state.currentFlowId = `flow_${Date.now().toString(36)}`;
    state.graph = {
      name: "新建自动化流程",
      nodes: [createNodeObj("start", 120, 180)],
      edges: [],
    };
    state.selectedNodeId = state.graph.nodes[0].id;
    state.selectedEdgeId = null;
    state.nodeStatus = {};
    elFlowName.value = state.graph.name;
    state.history = [];
    state.historyIndex = -1;
    pushHistory();
    renderAll();
    fitView();
    scheduleCompile(0);
  }

  async function saveCurrentFlow() {
    state.graph.name = elFlowName.value.trim() || "未命名流程";
    const res = await api("/api/flows/save", {
      method: "POST",
      body: JSON.stringify({ id: state.currentFlowId, name: state.graph.name, flow: state.graph }),
    });
    if (res.ok) {
      state.currentFlowId = res.id;
      await refreshFlowList();
      elFlowSelect.value = res.id;
      toast(`已保存流程「${state.graph.name}」`, "ok");
    } else {
      toast("保存失败", "err");
    }
  }

  // ---------- Palette ----------
  function renderPalette(filterText = "") {
    const q = filterText.trim().toLowerCase();
    const html = [];
    for (const cat of state.schema.categories) {
      const items = Object.values(state.schema.nodes).filter((n) => {
        if (n.category !== cat.id) return false;
        if (!q) return true;
        return (
          n.title.toLowerCase().includes(q) ||
          n.description.toLowerCase().includes(q) ||
          n.type.toLowerCase().includes(q)
        );
      });
      if (!items.length) continue;

      html.push(`
        <div class="cat-group" data-cat="${cat.id}">
          <button class="cat-header" type="button">
            <span class="cat-title-left">
              <span class="cat-dot" style="background:${cat.color}"></span>
              <span>${escHtml(cat.name)}</span>
            </span>
            <span class="cat-chevron">${FlowIcons.get("chevron-down", 13)}</span>
          </button>
          <div class="cat-items">
            ${items
              .map(
                (n) => `
              <div class="palette-item" draggable="true" data-node-type="${n.type}" title="${escHtml(n.description)}">
                <span class="palette-item-icon" style="color:${cat.color}">${FlowIcons.get(n.icon, 14)}</span>
                <span class="palette-item-name">${escHtml(n.title)}</span>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      `);
    }
    elPaletteList.innerHTML = html.join("") || '<div style="padding:16px;color:var(--text-muted);font-size:12px;">没有匹配的节点</div>';

    elPaletteList.querySelectorAll(".cat-header").forEach((btn) => {
      btn.addEventListener("click", () => {
        btn.closest(".cat-group").classList.toggle("collapsed");
      });
    });

    elPaletteList.querySelectorAll(".palette-item").forEach((item) => {
      item.addEventListener("dragstart", (e) => {
        e.dataTransfer.setData("text/node-type", item.dataset.nodeType);
      });
      item.addEventListener("click", () => {
        addNodeSmart(item.dataset.nodeType);
      });
    });
  }

  function createNodeObj(type, x, y) {
    const schema = state.schema.nodes[type];
    const params = {};
    for (const f of schema.fields || []) {
      params[f.key] = f.default;
    }
    return {
      id: genId(type === "start" ? "start" : "node"),
      type,
      label: schema.title,
      x: snap(x),
      y: snap(y),
      params,
    };
  }

  function addNodeAt(type, wx, wy, autoLinkFrom = null) {
    if (type === "start" && state.graph.nodes.some((n) => n.type === "start")) {
      toast("画布中已存在「开始」节点", "err");
      return null;
    }
    const node = createNodeObj(type, wx, wy);
    state.graph.nodes.push(node);

    // Optional auto-wire from currently selected node if it has an open output port
    if (autoLinkFrom && type !== "start") {
      const srcSchema = state.schema.nodes[autoLinkFrom.type];
      const freePort = (srcSchema.outputs || []).find(
        (p) => !state.graph.edges.some((e) => e.from === autoLinkFrom.id && e.fromPort === p.id)
      );
      if (freePort) {
        state.graph.edges.push({
          id: genId("e"),
          from: autoLinkFrom.id,
          fromPort: freePort.id,
          to: node.id,
          toPort: "in",
        });
      }
    }

    state.selectedNodeId = node.id;
    state.selectedEdgeId = null;
    pushHistory();
    renderAll();
    scheduleCompile();
    return node;
  }

  function findFreeSpot(startX, startY) {
    let x = snap(startX);
    let y = snap(startY);
    for (let tries = 0; tries < 12; tries++) {
      const collides = state.graph.nodes.some(
        (n) => Math.abs(n.x - x) < 200 && Math.abs(n.y - y) < 110
      );
      if (!collides) return { x, y };
      y = snap(y + 152);
    }
    return { x: snap(startX + 40), y: snap(startY + 40) };
  }

  function ensureNodeVisible(node) {
    const rect = elStage.getBoundingClientRect();
    const sx = node.x * state.view.zoom + state.view.x;
    const sy = node.y * state.view.zoom + state.view.y;
    const sw = NODE_WIDTH * state.view.zoom;
    const sh = 120 * state.view.zoom;
    const pad = 48;
    let changed = false;
    if (sx + sw > rect.width - pad) {
      state.view.x -= sx + sw - (rect.width - pad);
      changed = true;
    } else if (sx < pad) {
      state.view.x += pad - sx;
      changed = true;
    }
    if (sy + sh > rect.height - pad) {
      state.view.y -= sy + sh - (rect.height - pad);
      changed = true;
    } else if (sy < pad) {
      state.view.y += pad - sy;
      changed = true;
    }
    if (changed) {
      applyWorldTransform();
      renderEdges();
    }
  }

  function addNodeSmart(type) {
    const sel = state.graph.nodes.find((n) => n.id === state.selectedNodeId);
    if (sel) {
      const spot = findFreeSpot(sel.x + 272, sel.y);
      const created = addNodeAt(type, spot.x, spot.y, sel);
      if (created) ensureNodeVisible(created);
      return created;
    }
    const rect = elStage.getBoundingClientRect();
    const center = screenToWorld(rect.left + rect.width * 0.42, rect.top + rect.height * 0.4);
    const spot = findFreeSpot(center.x, center.y);
    const created = addNodeAt(type, spot.x, spot.y, null);
    if (created) ensureNodeVisible(created);
    return created;
  }

  function summarizeNode(node) {
    const p = node.params || {};
    switch (node.type) {
      case "start":
        return p.note || `延时 ${p.delay_before || 0}s 后启动`;
      case "delay":
        return `等待 ${p.seconds ?? 1} 秒${Number(p.random_jitter) > 0 ? ` (+0~${p.random_jitter}s)` : ""}`;
      case "set_var":
        return `${p.var_name || "var"} = ${p.value ?? ""}`;
      case "if_condition":
        return `${p.left || "?"} ${p.operator || "=="} ${p.right || ""}`;
      case "loop_count":
        return `重复 ${p.count || 1} 次 · 变量 {{${p.index_var || "loop_i"}}}`;
      case "loop_while":
        if (p.operator === "always") {
          return `一直循环 (while True) · 间隔 ${p.interval ?? 0.3}s`;
        }
        return `当 ${p.left || "?"} ${p.operator || "<="} ${p.right || ""} 时循环`;
      case "break_loop":
        return p.reason || "立即跳出当前 For / While 循环";
      case "log":
        return p.message || "空日志";
      case "mouse_move":
        return `移动到 (${p.x || 0}, ${p.y || 0})`;
      case "mouse_click": {
        const bMap = { left: "左键", right: "右键", middle: "中键" };
        const cMap = { "1": "单击", "2": "双击", "3": "三击" };
        const pos = p.x !== "" && p.y !== "" ? `@ (${p.x}, ${p.y})` : "@ 当前位置";
        return `${bMap[p.button] || "左键"}${cMap[String(p.clicks)] || "单击"} ${pos}`;
      }
      case "mouse_drag":
        return `(${p.start_x},${p.start_y}) → (${p.end_x},${p.end_y})`;
      case "mouse_scroll":
        return `${Number(p.amount) >= 0 ? "向上" : "向下"}滚动 ${Math.abs(Number(p.amount) || 0)}`;
      case "key_press":
        return `按下 ${p.keys || "enter"}${Number(p.presses) > 1 ? ` ×${p.presses}` : ""}`;
      case "type_text":
        return p.text ? `“${p.text}”` : "未设置文本";
      case "find_image":
        return p.template_path ? `相似度 ≥ ${p.confidence ?? 0.85} · ${p.click_action || "left"}` : "未截取模板图";
      case "check_pixel":
        return `(${p.x || 0}, ${p.y || 0}) 颜色 ${p.color || "#FFFFFF"} ±${p.tolerance ?? 15}`;
      case "ocr_screen":
        return p.target_text ? `查找文字「${p.target_text}」` : `识别文字 -> {{${p.save_var || "ocr_text"}}}`;
      case "screenshot":
        return `保存到 ${p.save_path || "exports/screen.png"}`;
      case "check_process":
        return `${p.action_if_found === "kill" ? "检测并结束" : "检测进程"} ${p.process_name || "未填进程"}`;
      case "window_control": {
        const aMap = {
          activate: "激活置顶",
          topmost: "始终置顶",
          untopmost: "取消置顶",
          is_foreground: "检测最前",
          maximize: "最大化",
          minimize: "最小化",
          restore: "还原",
          move_resize: "调整位置",
          close: "关闭",
        };
        const tag = p.match_by === "process" ? "[进程] " : "";
        return `${aMap[p.action] || "操作"} ${tag}「${p.title_keyword || "未填目标"}」`;
      }
      case "launch_app":
        return p.target || "未设置路径";
      case "run_command":
        return p.command || "未填写命令";
      case "read_external_txt": {
        const fp = p.file_path || "输入内容.txt";
        if (p.parse_mode === "kv") return `加载配置 ${fp} (键=值)`;
        if (p.parse_mode === "line") return `${fp} 第 ${p.line_index || 1} 行 -> {{${p.var_name || "txt_text"}}}`;
        return `读取 ${fp} -> {{${p.var_name || "txt_text"}}}`;
      }
      case "clipboard":
        return p.mode === "write" ? `写入: ${p.text || ""}` : `读取 -> {{${p.var_name || "clip_text"}}}`;
      case "file_rw":
        return `${p.mode === "read" ? "读取" : p.mode === "write" ? "覆盖" : "追加"} ${p.file_path || ""}`;
      default:
        return "";
    }
  }

  // ---------- Canvas Rendering ----------
  function applyWorldTransform() {
    elWorld.style.transform = `translate(${state.view.x}px, ${state.view.y}px) scale(${state.view.zoom})`;
    elStage.style.backgroundPosition = `${state.view.x}px ${state.view.y}px`;
    const gridSize = 22 * state.view.zoom;
    elStage.style.backgroundSize = `${gridSize}px ${gridSize}px`;
    elZoomLabel.textContent = `${Math.round(state.view.zoom * 100)}%`;
  }

  function renderAll() {
    applyWorldTransform();
    renderNodes();
    renderEdges();
    renderInspector();
  }

  function renderNodes() {
    elNodesLayer.innerHTML = "";
    for (const node of state.graph.nodes) {
      const schema = state.schema.nodes[node.type];
      if (!schema) continue;
      const color = state.catColor[schema.category] || "#3b82f6";
      const st = state.nodeStatus[node.id];

      const el = document.createElement("div");
      el.className = "flow-node";
      el.dataset.nodeId = node.id;
      el.style.left = `${node.x}px`;
      el.style.top = `${node.y}px`;

      if (state.selectedNodeId === node.id) el.classList.add("selected");
      if (st?.status) el.classList.add(st.status);

      let statusBadge = "";
      if (st?.status === "running") {
        statusBadge = '<span class="node-status-pill running">运行中</span>';
      } else if (st?.status === "done") {
        statusBadge = `<span class="node-status-pill done">${st.ms ?? 0}ms</span>`;
      } else if (st?.status === "error") {
        statusBadge = '<span class="node-status-pill error">出错</span>';
      }

      let thumbHtml = "";
      if (node.type === "find_image" && node.params?.template_path) {
        const fname = String(node.params.template_path).split(/[\\/]/).pop();
        if (fname) {
          thumbHtml = `<img class="node-thumb" src="/assets/templates/${encodeURIComponent(fname)}" alt="模板预览" onerror="this.style.display='none'" />`;
        }
      }

      const inHtml = (schema.inputs || [])
        .map(
          (p) => `
          <div class="port-row in-port">
            <span class="port-dot" data-role="in" data-node="${node.id}" data-port="${p.id}" title="连接到此节点"></span>
            <span class="port-label">${escHtml(p.label)}</span>
          </div>`
        )
        .join("");

      const outHtml = (schema.outputs || [])
        .map(
          (p) => `
          <div class="port-row out-port">
            <span class="port-label">${escHtml(p.label)}</span>
            <span class="port-dot" data-role="out" data-node="${node.id}" data-port="${p.id}" data-kind="${p.kind || "exec"}" title="拖拽连线"></span>
          </div>`
        )
        .join("");

      el.innerHTML = `
        <div class="node-header">
          <div class="node-title-wrap">
            <span class="node-icon-badge" style="background:${color}22;color:${color}">${FlowIcons.get(schema.icon, 13)}</span>
            <span class="node-title">${escHtml(node.label || schema.title)}</span>
          </div>
          ${statusBadge}
        </div>
        <div class="node-body">
          <div class="node-summary">${escHtml(summarizeNode(node))}</div>
          ${thumbHtml}
        </div>
        <div class="node-ports-row">
          <div class="ports-col inputs">${inHtml}</div>
          <div class="ports-col outputs">${outHtml}</div>
        </div>
      `;

      elNodesLayer.appendChild(el);
    }
  }

  function getPortWorldCenter(nodeId, role, portId) {
    const dot = elNodesLayer.querySelector(
      `.port-dot[data-node="${CSS.escape(nodeId)}"][data-role="${role}"][data-port="${CSS.escape(portId)}"]`
    );
    if (!dot) return null;
    const dotRect = dot.getBoundingClientRect();
    const worldPoint = screenToWorld(dotRect.left + dotRect.width / 2, dotRect.top + dotRect.height / 2);
    return worldPoint;
  }

  function makeBezier(x1, y1, x2, y2, isSelfLoop = false) {
    if (isSelfLoop) {
      const bottomY = Math.max(y1, y2) + 52;
      const outX = x1 + 38;
      const inX = x2 - 38;
      return `M ${x1} ${y1} C ${outX} ${y1}, ${outX} ${bottomY}, ${x1 - 10} ${bottomY} L ${x2 + 10} ${bottomY} C ${inX} ${bottomY}, ${inX} ${y2}, ${x2} ${y2}`;
    }
    if (x2 < x1 - 24 && Math.abs(y2 - y1) < 92) {
      const bottomY = Math.max(y1, y2) + 64;
      const outX = x1 + 44;
      const inX = x2 - 44;
      return `M ${x1} ${y1} C ${outX} ${y1}, ${outX} ${bottomY}, ${x1 - 10} ${bottomY} L ${x2 + 10} ${bottomY} C ${inX} ${bottomY}, ${inX} ${y2}, ${x2} ${y2}`;
    }
    const dx = Math.max(48, Math.abs(x2 - x1) * 0.45);
    return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
  }

  function renderEdges() {
    elEdgesGroup.innerHTML = "";
    for (const edge of state.graph.edges) {
      const p1 = getPortWorldCenter(edge.from, "out", edge.fromPort || "out");
      const p2 = getPortWorldCenter(edge.to, "in", edge.toPort || "in");
      if (!p1 || !p2) continue;

      const isSelfLoop = edge.from === edge.to;
      const isBackLoop = isSelfLoop || p2.x < p1.x - 24;
      const d = makeBezier(p1.x, p1.y, p2.x, p2.y, isSelfLoop);
      const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
      let cls = "wire-group";
      if (edge.fromPort === "true") cls += " wire-true";
      else if (edge.fromPort === "false") cls += " wire-false";
      else if (edge.fromPort === "body") cls += " wire-loop";
      if (state.selectedEdgeId === edge.id) cls += " selected";
      if (state.activeEdgeId === edge.id) cls += " active";
      g.setAttribute("class", cls);
      g.dataset.edgeId = edge.id;

      const hit = document.createElementNS("http://www.w3.org/2000/svg", "path");
      hit.setAttribute("class", "wire-hit");
      hit.setAttribute("d", d);

      const vis = document.createElementNS("http://www.w3.org/2000/svg", "path");
      vis.setAttribute("class", "wire-path");
      vis.setAttribute("d", d);
      if (isBackLoop) {
        vis.setAttribute("marker-end", "url(#loopArrow)");
      }

      g.appendChild(hit);
      g.appendChild(vis);

      if (isSelfLoop) {
        const delayVal = edge.retryDelay !== undefined && edge.retryDelay !== "" ? Number(edge.retryDelay) : 0.5;
        const maxR = Number(edge.maxRetries) || 0;
        const labelText = maxR > 0 ? `等待 ${delayVal}s · 限${maxR}次` : `等待 ${delayVal}s 重试`;
        const midX = (p1.x + p2.x) / 2;
        const bottomY = Math.max(p1.y, p2.y) + 52;
        const pillW = Math.max(88, labelText.length * 9 + 18);
        const pillH = 20;

        const badgeG = document.createElementNS("http://www.w3.org/2000/svg", "g");
        badgeG.setAttribute("class", "wire-badge-g");
        const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
        rect.setAttribute("class", "wire-badge-bg");
        rect.setAttribute("x", String(midX - pillW / 2));
        rect.setAttribute("y", String(bottomY - pillH / 2));
        rect.setAttribute("width", String(pillW));
        rect.setAttribute("height", String(pillH));
        rect.setAttribute("rx", "10");

        const txt = document.createElementNS("http://www.w3.org/2000/svg", "text");
        txt.setAttribute("class", "wire-badge-txt");
        txt.setAttribute("x", String(midX));
        txt.setAttribute("y", String(bottomY));
        txt.textContent = labelText;

        badgeG.appendChild(rect);
        badgeG.appendChild(txt);
        g.appendChild(badgeG);
      }

      elEdgesGroup.appendChild(g);
    }
  }

  function fitView() {
    if (!state.graph.nodes.length) {
      state.view = { x: 40, y: 40, zoom: 1 };
      applyWorldTransform();
      return;
    }
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const n of state.graph.nodes) {
      minX = Math.min(minX, n.x);
      minY = Math.min(minY, n.y);
      maxX = Math.max(maxX, n.x + NODE_WIDTH);
      maxY = Math.max(maxY, n.y + 130);
    }
    const rect = elStage.getBoundingClientRect();
    const pad = 70;
    const contentW = Math.max(200, maxX - minX);
    const contentH = Math.max(150, maxY - minY);
    const scale = Math.min(1.05, Math.max(0.58, Math.min((rect.width - pad * 2) / contentW, (rect.height - pad * 2) / contentH)));
    state.view.zoom = scale;
    state.view.x = Math.round((rect.width - contentW * scale) / 2 - minX * scale);
    state.view.y = Math.round((rect.height - contentH * scale) / 2 - minY * scale);
    applyWorldTransform();
    renderEdges();
  }

  function autoLayout() {
    const start = state.graph.nodes.find((n) => n.type === "start") || state.graph.nodes[0];
    if (!start) return;

    const adj = {};
    for (const e of state.graph.edges) {
      if (!adj[e.from]) adj[e.from] = [];
      adj[e.from].push(e.to);
    }

    const level = {};
    const visited = new Set();
    const queue = [[start.id, 0]];
    visited.add(start.id);
    while (queue.length) {
      const [id, lv] = queue.shift();
      level[id] = Math.max(level[id] || 0, lv);
      for (const nxt of adj[id] || []) {
        if (!visited.has(nxt)) {
          visited.add(nxt);
          queue.push([nxt, lv + 1]);
        }
      }
    }

    // Place disconnected nodes neatly at the bottom
    let maxLv = Math.max(0, ...Object.values(level));
    const cols = {};
    for (const n of state.graph.nodes) {
      const lv = level[n.id] !== undefined ? level[n.id] : maxLv + 1;
      if (!cols[lv]) cols[lv] = [];
      cols[lv].push(n);
    }

    Object.keys(cols)
      .map(Number)
      .sort((a, b) => a - b)
      .forEach((lv) => {
        const list = cols[lv];
        list.forEach((n, idx) => {
          n.x = snap(72 + lv * 264);
          n.y = snap(88 + idx * 168);
        });
      });

    pushHistory();
    renderAll();
    fitView();
    toast("已自动整理节点布局", "ok");
  }

  // ---------- Inspector Panel ----------
  function renderEdgeInspector(edge) {
    const srcNode = state.graph.nodes.find((n) => n.id === edge.from);
    const dstNode = state.graph.nodes.find((n) => n.id === edge.to);
    const srcName = srcNode ? (srcNode.label || state.schema.nodes[srcNode.type]?.title || srcNode.type) : edge.from;
    const dstName = dstNode ? (dstNode.label || state.schema.nodes[dstNode.type]?.title || dstNode.type) : edge.to;
    const isSelfLoop = edge.from === edge.to;
    const delayVal = edge.retryDelay !== undefined && edge.retryDelay !== "" ? edge.retryDelay : 1;
    const maxR = edge.maxRetries !== undefined && edge.maxRetries !== "" ? edge.maxRetries : 0;

    if (isSelfLoop) {
      elInspector.innerHTML = `
        <div class="insp-head">
          <span class="insp-head-icon" style="background:rgba(245,158,11,0.16);color:#f59e0b">${FlowIcons.get("repeat", 16)}</span>
          <div class="insp-head-meta">
            <div class="insp-type-tag">自循环等待连线</div>
            <div class="insp-desc">${escHtml(srcName)}（${escHtml(edge.fromPort || "out")}）→ 重试自身</div>
          </div>
        </div>

        <div class="field-group">
          <label class="field-label">重试等待间隔 (秒)</label>
          <input type="number" class="field-input" id="edgeRetryDelay" value="${escHtml(delayVal)}" min="0.05" step="0.1" />
          <div class="preset-row">
            <button type="button" class="preset-chip" data-delay="0.5">0.5s</button>
            <button type="button" class="preset-chip" data-delay="1">1s</button>
            <button type="button" class="preset-chip" data-delay="2">2s</button>
            <button type="button" class="preset-chip" data-delay="5">5s</button>
            <button type="button" class="preset-chip" data-delay="10">10s</button>
          </div>
        </div>

        <div class="field-group">
          <label class="field-label">最大重试次数（0 = 一直等待直到成功）</label>
          <input type="number" class="field-input" id="edgeMaxRetries" value="${escHtml(maxR)}" min="0" step="1" />
        </div>

        <ul class="guide-list" style="margin-top:8px;">
          <li>未命中时会等待设定的秒数再重试，随时按 <strong>F10</strong> 可紧急停止。</li>
          <li>如果 OCR 耗时较长，建议点节点里的「框选识别区域」只识别按钮周围区域，速度可快 10 倍以上。</li>
        </ul>

        <div class="insp-footer">
          <button type="button" class="btn btn-danger-ghost" id="btnDeleteEdge">${FlowIcons.get("trash", 13)} 断开连线</button>
        </div>
      `;

      const inpDelay = $("edgeRetryDelay");
      const inpMax = $("edgeMaxRetries");
      const syncEdge = () => {
        edge.retryDelay = Math.max(0.05, Number(inpDelay.value) || 0.5);
        edge.maxRetries = Math.max(0, Math.floor(Number(inpMax.value) || 0));
        renderEdges();
        scheduleCompile();
      };
      inpDelay.addEventListener("input", syncEdge);
      inpDelay.addEventListener("change", () => { syncEdge(); pushHistory(); });
      inpMax.addEventListener("input", syncEdge);
      inpMax.addEventListener("change", () => { syncEdge(); pushHistory(); });

      elInspector.querySelectorAll(".preset-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          inpDelay.value = chip.dataset.delay;
          syncEdge();
          pushHistory();
        });
      });
      $("btnDeleteEdge").addEventListener("click", deleteSelected);
      return;
    }

    elInspector.innerHTML = `
      <div class="insp-head">
        <span class="insp-head-icon" style="background:var(--accent-soft);color:#60a5fa">${FlowIcons.get("git-branch", 16)}</span>
        <div class="insp-head-meta">
          <div class="insp-type-tag">流程连线</div>
          <div class="insp-desc">${escHtml(srcName)} → ${escHtml(dstName)}</div>
        </div>
      </div>
      <div class="insp-footer">
        <button type="button" class="btn btn-danger-ghost" id="btnDeleteEdge">${FlowIcons.get("trash", 13)} 断开连线</button>
      </div>
    `;
    $("btnDeleteEdge").addEventListener("click", deleteSelected);
  }

  function renderInspector() {
    const node = state.graph.nodes.find((n) => n.id === state.selectedNodeId);
    if (!node) {
      if (state.selectedEdgeId) {
        const edge = state.graph.edges.find((e) => e.id === state.selectedEdgeId);
        if (edge) {
          renderEdgeInspector(edge);
          return;
        }
      }
      elInspector.innerHTML = `
        <div class="inspector-empty">
          <h4>快速上手</h4>
          <ul class="guide-list">
            <li><strong>添加节点</strong>：点击或拖拽左侧节点，或在画布空白处<strong>右键</strong>快速插入。</li>
            <li><strong>自循环等待</strong>：把「未找到 / 不存在」拖回自身左侧「触发」口，点连线可设重试间隔秒数。</li>
            <li><strong>外部 TXT 填表</strong>：用「读取外部 TXT」加载同目录 TXT，后续「输入文本」写 <code>{{txt_text}}</code> 或 <code>{{账号}}</code> 即可自动填写。</li>
            <li><strong>编译导出</strong>：随时切到「编译代码」查看实时生成的 Python 脚本。</li>
          </ul>
        </div>
      `;
      return;
    }

    const schema = state.schema.nodes[node.type];
    const color = state.catColor[schema.category] || "#3b82f6";

    const toolsHtml = (schema.tools || []).length
      ? `<div class="insp-tools">
          ${schema.tools
            .map((t) => {
              const iconMap = {
                pick_window: "app-window",
                pick_process: "cpu",
                pick_process_for_win: "cpu",
                pick_txt_file: "folder-open",
                open_txt_file: "file-text",
              };
              const icon = iconMap[t.action] || (t.action.includes("capture") ? "crop" : "crosshair");
              return `<button type="button" class="tool-pill" data-tool-action="${t.action}">${FlowIcons.get(icon, 13)} ${escHtml(t.label)}</button>`;
            })
            .join("")}
        </div>`
      : "";

    const fieldsHtml = (schema.fields || [])
      .map((f) => {
        const val = node.params?.[f.key] ?? f.default ?? "";
        if (f.type === "boolean") {
          return `
            <div class="field-group">
              <label class="field-checkbox-row">
                <span>${escHtml(f.label)}</span>
                <input type="checkbox" data-field="${f.key}" ${val ? "checked" : ""} />
              </label>
            </div>
          `;
        }
        if (f.type === "select") {
          const opts = (f.options || [])
            .map((o) => `<option value="${escHtml(o.value)}" ${String(val) === String(o.value) ? "selected" : ""}>${escHtml(o.label)}</option>`)
            .join("");
          return `
            <div class="field-group">
              <label class="field-label">${escHtml(f.label)}</label>
              <select class="field-select" data-field="${f.key}">${opts}</select>
            </div>
          `;
        }
        if (f.type === "textarea") {
          return `
            <div class="field-group">
              <label class="field-label">${escHtml(f.label)}</label>
              <textarea class="field-textarea" data-field="${f.key}" placeholder="${escHtml(f.placeholder || "")}">${escHtml(val)}</textarea>
            </div>
          `;
        }
        if (f.type === "color") {
          return `
            <div class="field-group">
              <label class="field-label">${escHtml(f.label)}</label>
              <div class="color-input-row">
                <input type="color" class="color-swatch-input" data-color-swatch="${f.key}" value="${escHtml(/^#[0-9a-fA-F]{6}$/.test(val) ? val : "#ffffff")}" />
                <input type="text" class="field-input" data-field="${f.key}" value="${escHtml(val)}" />
              </div>
            </div>
          `;
        }
        if (f.type === "image") {
          const fname = val ? String(val).split(/[\\/]/).pop() : "";
          const preview = fname
            ? `<div class="tpl-preview-box"><img src="/assets/templates/${encodeURIComponent(fname)}" alt="模板图预览" onerror="this.parentElement.style.display='none'" /></div>`
            : "";
          return `
            <div class="field-group">
              <label class="field-label">${escHtml(f.label)}</label>
              <input type="text" class="field-input" data-field="${f.key}" value="${escHtml(val)}" placeholder="${escHtml(f.placeholder || "")}" />
              ${preview}
            </div>
          `;
        }
        const inputType = f.type === "number" ? "number" : "text";
        const attrs = f.type === "number" ? `step="${f.step ?? "any"}" ${f.min !== undefined ? `min="${f.min}"` : ""} ${f.max !== undefined ? `max="${f.max}"` : ""}` : "";
        return `
          <div class="field-group">
            <label class="field-label">${escHtml(f.label)}</label>
            <input type="${inputType}" class="field-input" data-field="${f.key}" value="${escHtml(val)}" placeholder="${escHtml(f.placeholder || "")}" ${attrs} />
          </div>
        `;
      })
      .join("");

    elInspector.innerHTML = `
      <div class="insp-head">
        <span class="insp-head-icon" style="background:${color}22;color:${color}">${FlowIcons.get(schema.icon, 16)}</span>
        <div class="insp-head-meta">
          <div class="insp-type-tag">${escHtml(schema.type)} · ${escHtml(node.id)}</div>
          <div class="insp-desc">${escHtml(schema.description)}</div>
        </div>
      </div>

      ${toolsHtml}

      <div class="field-group">
        <label class="field-label">节点名称</label>
        <input type="text" class="field-input" id="inspLabelInput" value="${escHtml(node.label || schema.title)}" />
      </div>

      ${fieldsHtml}

      <div class="insp-footer">
        <button type="button" class="btn btn-secondary" id="btnDuplicateNode">${FlowIcons.get("copy", 13)} 复制节点</button>
        <button type="button" class="btn btn-danger-ghost" id="btnDeleteNode" ${node.type === "start" ? "disabled" : ""}>${FlowIcons.get("trash", 13)} 删除</button>
      </div>
    `;

    // Bind inspector edits
    const labelInput = $("inspLabelInput");
    labelInput.addEventListener("input", () => {
      node.label = labelInput.value;
      updateSingleNodeCard(node);
      scheduleCompile();
    });
    labelInput.addEventListener("change", () => pushHistory());

    elInspector.querySelectorAll("[data-field]").forEach((input) => {
      const key = input.dataset.field;
      const onUpdate = () => {
        if (input.type === "checkbox") {
          node.params[key] = input.checked;
        } else if (input.type === "number") {
          node.params[key] = input.value === "" ? "" : Number(input.value);
        } else {
          node.params[key] = input.value;
          const sw = elInspector.querySelector(`[data-color-swatch="${key}"]`);
          if (sw && /^#[0-9a-fA-F]{6}$/.test(input.value)) sw.value = input.value;
        }
        updateSingleNodeCard(node);
        scheduleCompile();
      };
      input.addEventListener("input", onUpdate);
      input.addEventListener("change", () => {
        onUpdate();
        pushHistory();
      });
    });

    elInspector.querySelectorAll("[data-color-swatch]").forEach((sw) => {
      const key = sw.dataset.colorSwatch;
      sw.addEventListener("input", () => {
        const hex = sw.value.toUpperCase();
        node.params[key] = hex;
        const txt = elInspector.querySelector(`[data-field="${key}"]`);
        if (txt) txt.value = hex;
        updateSingleNodeCard(node);
        scheduleCompile();
      });
    });

    elInspector.querySelectorAll("[data-tool-action]").forEach((btn) => {
      btn.addEventListener("click", () => handleNodeTool(node, btn.dataset.toolAction));
    });

    $("btnDuplicateNode")?.addEventListener("click", () => duplicateNode(node));
    $("btnDeleteNode")?.addEventListener("click", () => deleteSelected());
  }

  function updateSingleNodeCard(node) {
    const el = elNodesLayer.querySelector(`.flow-node[data-node-id="${CSS.escape(node.id)}"]`);
    if (!el) return;
    const titleEl = el.querySelector(".node-title");
    const sumEl = el.querySelector(".node-summary");
    if (titleEl) titleEl.textContent = node.label || state.schema.nodes[node.type]?.title || node.type;
    if (sumEl) sumEl.textContent = summarizeNode(node);
  }

  function openSearchableDialog(title, items, onPick) {
    $("windowDialogTitle").textContent = title;
    const searchEl = $("dialogSearchInput");
    searchEl.value = "";
    const renderList = (q) => {
      const kw = q.trim().toLowerCase();
      const filtered = items.filter((it) => !kw || it.label.toLowerCase().includes(kw));
      elWinDialogList.innerHTML = filtered.length
        ? filtered
            .map(
              (it, i) => `
            <button type="button" class="win-row" data-idx="${i}">
              <span>${escHtml(it.label)}</span>
              <span class="win-size">${escHtml(it.meta || "")}</span>
            </button>`
            )
            .join("")
        : '<div style="padding:14px;color:var(--text-muted);">没有匹配项</div>';
      elWinDialogList.querySelectorAll(".win-row").forEach((row) => {
        row.addEventListener("click", () => {
          const picked = filtered[Number(row.dataset.idx)];
          elWinDialog.close();
          if (picked) onPick(picked);
        });
      });
    };
    searchEl.oninput = () => renderList(searchEl.value);
    renderList("");
    elWinDialog.showModal();
    searchEl.focus();
  }

  async function handleNodeTool(node, action) {
    const tq = state.selectedTargetId ? `?targetId=${encodeURIComponent(state.selectedTargetId)}` : "";

    if (action === "pick_window") {
      const res = await api(`/api/windows${tq}`);
      if (!res.ok) {
        toast(res.error || "获取窗口列表失败", "err");
        return;
      }
      const items = (res.windows || []).map((w) => ({
        label: w.process_name ? `${w.title}  [${w.process_name}]` : w.title,
        value: w.title,
        meta: `${w.width}×${w.height}`,
      }));
      openSearchableDialog(state.selectedTargetId ? "选择远程电脑打开的窗口" : "选择当前打开的 Windows 窗口", items, (picked) => {
        node.params.match_by = "title";
        node.params.title_keyword = picked.value;
        pushHistory();
        renderAll();
        scheduleCompile();
        toast(`已选中窗口「${picked.value}」`, "ok");
      });
      return;
    }

    if (action === "pick_process" || action === "pick_process_for_win") {
      const res = await api(`/api/processes${tq}`);
      if (!res.ok) {
        toast(res.error || "获取进程列表失败", "err");
        return;
      }
      const items = (res.processes || []).map((p) => ({
        label: p.name,
        value: p.name,
        meta: p.count > 1 ? `${p.count} 个实例` : `PID ${p.pids[0]}`,
      }));
      openSearchableDialog(state.selectedTargetId ? "选择远程电脑运行中的进程" : "选择当前运行中的进程", items, (picked) => {
        if (action === "pick_process_for_win") {
          node.params.match_by = "process";
          node.params.title_keyword = picked.value;
        } else {
          node.params.process_name = picked.value;
        }
        pushHistory();
        renderAll();
        scheduleCompile();
        toast(`已选中进程「${picked.label}」`, "ok");
      });
      return;
    }

    if (action === "pick_txt_file") {
      const res = await api("/api/file/pick_txt", { method: "POST" });
      if (!res.ok || res.cancelled) {
        if (res.error) toast(`选择失败: ${res.error}`, "err");
        return;
      }
      node.params.file_path = res.display_path || res.path;
      pushHistory();
      renderAll();
      scheduleCompile();
      toast(`已关联外部 TXT: ${node.params.file_path}`, "ok");
      return;
    }

    if (action === "open_txt_file") {
      const res = await api("/api/file/open_txt", {
        method: "POST",
        body: JSON.stringify({
          file_path: node.params.file_path || "输入内容.txt",
          parse_mode: node.params.parse_mode || "whole",
        }),
      });
      if (res.ok) {
        toast(`已打开 ${res.path}，保存后运行脚本即生效`, "ok");
      } else {
        toast(res.error || "打开文件失败", "err");
      }
      return;
    }

    const modeMap = {
      pick_point: "pick_point",
      pick_start_point: "pick_point",
      pick_end_point: "pick_point",
      pick_color: "pick_color",
      capture_region: "capture_region",
      capture_template: "capture_template",
    };
    const mode = modeMap[action];
    if (!mode) return;

    toast(state.selectedTargetId ? "正在获取远程电脑画面进行拾取（ESC 取消）..." : "窗口将暂时最小化，请在屏幕上直接拾取（ESC 取消）");
    const res = await api(`/api/screen/${mode}`, {
      method: "POST",
      body: JSON.stringify({ targetId: state.selectedTargetId || "" }),
    });
    if (!res.ok || res.cancelled) {
      if (res.error) toast(`拾取失败: ${res.error}`, "err");
      return;
    }

    if (action === "pick_point") {
      node.params.x = String(res.x);
      node.params.y = String(res.y);
      toast(`已拾取坐标 (${res.x}, ${res.y})`, "ok");
    } else if (action === "pick_start_point") {
      node.params.start_x = String(res.x);
      node.params.start_y = String(res.y);
      toast(`已拾取起点 (${res.x}, ${res.y})`, "ok");
    } else if (action === "pick_end_point") {
      node.params.end_x = String(res.x);
      node.params.end_y = String(res.y);
      toast(`已拾取终点 (${res.x}, ${res.y})`, "ok");
    } else if (action === "pick_color") {
      node.params.x = String(res.x);
      node.params.y = String(res.y);
      node.params.color = res.color;
      toast(`已拾取 (${res.x}, ${res.y}) 颜色 ${res.color}`, "ok");
    } else if (action === "capture_region") {
      node.params.region = res.region;
      toast(`已框选区域 ${res.region}`, "ok");
    } else if (action === "capture_template") {
      node.params.template_path = res.template_path;
      toast(`模板图已保存 (${res.w}×${res.h})`, "ok");
    }

    pushHistory();
    renderAll();
    scheduleCompile();
  }

  function duplicateNode(node) {
    if (node.type === "start") {
      toast("开始节点不可重复创建", "err");
      return;
    }
    const clone = JSON.parse(JSON.stringify(node));
    clone.id = genId("node");
    clone.x = snap(node.x + 36);
    clone.y = snap(node.y + 36);
    state.graph.nodes.push(clone);
    state.selectedNodeId = clone.id;
    pushHistory();
    renderAll();
    scheduleCompile();
  }

  function deleteSelected() {
    if (state.selectedEdgeId) {
      state.graph.edges = state.graph.edges.filter((e) => e.id !== state.selectedEdgeId);
      state.selectedEdgeId = null;
      pushHistory();
      renderAll();
      scheduleCompile();
      return;
    }
    if (state.selectedNodeId) {
      const node = state.graph.nodes.find((n) => n.id === state.selectedNodeId);
      if (!node) return;
      if (node.type === "start") {
        toast("不能删除「开始」入口节点", "err");
        return;
      }
      state.graph.nodes = state.graph.nodes.filter((n) => n.id !== node.id);
      state.graph.edges = state.graph.edges.filter((e) => e.from !== node.id && e.to !== node.id);
      state.selectedNodeId = null;
      pushHistory();
      renderAll();
      scheduleCompile();
    }
  }

  // ---------- Compiler ----------
  function scheduleCompile(delay = 180) {
    clearTimeout(compileTimer);
    compileTimer = setTimeout(runCompile, delay);
  }

  async function runCompile() {
    state.graph.name = elFlowName.value.trim() || "未命名流程";
    const res = await api("/api/compile", {
      method: "POST",
      body: JSON.stringify(state.graph),
    });
    state.compiledCode = res.code || "";
    elCompiledCode.textContent = state.compiledCode;

    if (res.ok) {
      const modeName = res.mode === "state_machine" ? "状态机模式" : "结构化模式";
      elCompileMeta.className = "compile-meta ok";
      elCompileMeta.textContent = `编译通过 · ${modeName} · ${res.node_count || 0} 个节点`;
    } else {
      elCompileMeta.className = "compile-meta err";
      elCompileMeta.textContent = "编译未通过";
    }

    if (res.warnings && res.warnings.length) {
      elCompileWarnings.classList.remove("hidden");
      elCompileWarnings.innerHTML = res.warnings.map((w) => `• ${escHtml(w)}`).join("<br>");
    } else {
      elCompileWarnings.classList.add("hidden");
    }
  }

  // ---------- Runtime & SSE ----------
  function updateRunButtonUI() {
    const remoteLabel = getSelectedTargetLabel();
    const targetTag = remoteLabel || "本机";
    if (state.running) {
      elRunBtn.classList.add("is-running");
      elRunIcon.innerHTML = FlowIcons.get("square", 13);
      elRunText.textContent = "停止 (F10)";
      elStatusDot.className = "status-dot running";
      elStatusText.textContent = `运行中 (${targetTag}) · 按 F10 随时急停`;
    } else {
      elRunBtn.classList.remove("is-running");
      elRunIcon.innerHTML = FlowIcons.get("play", 13);
      elRunText.textContent = "运行 (F5)";
      elStatusDot.className = "status-dot";
      elStatusText.textContent = remoteLabel
        ? `远程目标: ${remoteLabel} · 视觉计算在本机`
        : "就绪 · 右键画布快速添加节点";
    }
  }

  async function toggleRun() {
    if (state.running) {
      await api("/api/stop", { method: "POST" });
      return;
    }
    state.nodeStatus = {};
    state.vars = {};
    renderVars();
    renderNodes();
    state.graph.name = elFlowName.value.trim() || "未命名流程";
    const res = await api("/api/run", {
      method: "POST",
      body: JSON.stringify({ graph: state.graph, targetId: state.selectedTargetId || "" }),
    });
    if (!res.ok) {
      toast(res.message || "无法启动流程", "err");
    } else {
      switchTab("console");
    }
  }

  function appendLog(item) {
    state.logs.push(item);
    if (state.logs.length > 300) state.logs.shift();
    if (state.activeTab !== "console") {
      state.unreadLogs += 1;
      elLogBadge.textContent = String(state.unreadLogs);
      elLogBadge.classList.remove("hidden");
    }

    const row = document.createElement("div");
    row.className = `log-row ${item.level || "info"}${item.nodeId ? " clickable" : ""}`;
    row.innerHTML = `<span class="log-time">${escHtml(item.time || "")}</span><span class="log-msg">${escHtml(item.message || "")}</span>`;
    if (item.nodeId) {
      row.addEventListener("click", () => {
        state.selectedNodeId = item.nodeId;
        state.selectedEdgeId = null;
        renderNodes();
        renderInspector();
      });
    }
    elConsoleList.appendChild(row);
    elConsoleList.scrollTop = elConsoleList.scrollHeight;
  }

  function renderVars() {
    const keys = Object.keys(state.vars);
    if (!keys.length) {
      elVarsList.innerHTML = '<div class="vars-empty">运行流程后显示变量状态</div>';
      return;
    }
    elVarsList.innerHTML = keys
      .map((k) => `<div class="var-item"><span class="var-key">{{${escHtml(k)}}}</span><span class="var-val" title="${escHtml(state.vars[k])}">${escHtml(state.vars[k])}</span></div>`)
      .join("");
  }

  function connectEvents() {
    const es = new EventSource("/api/events");
    es.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.type === "connected") {
          state.running = Boolean(data.running);
          updateRunButtonUI();
        } else if (data.type === "run_start") {
          state.running = true;
          state.nodeStatus = {};
          updateRunButtonUI();
          renderNodes();
        } else if (data.type === "node_start") {
          state.nodeStatus[data.nodeId] = { status: "running" };
          renderNodes();
        } else if (data.type === "node_done") {
          state.nodeStatus[data.nodeId] = { status: "done", ms: data.ms };
          renderNodes();
        } else if (data.type === "node_error") {
          state.nodeStatus[data.nodeId] = { status: "error", error: data.error };
          renderNodes();
        } else if (data.type === "vars_update") {
          state.vars = data.vars || {};
          renderVars();
        } else if (data.type === "log") {
          appendLog(data);
        } else if (data.type === "run_end") {
          state.running = false;
          updateRunButtonUI();
          if (data.status === "error") {
            elStatusDot.className = "status-dot error";
            elStatusText.textContent = "流程运行出错，请查看日志";
          }
        }
      } catch (_) {}
    };
  }

  // ---------- Tabs ----------
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".panel-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
    if (tab === "console") {
      state.unreadLogs = 0;
      elLogBadge.classList.add("hidden");
    }
    if (tab === "code") {
      runCompile();
    }
  }

  // ---------- Context Menu ----------
  function openContextMenu(clientX, clientY) {
    state.ctxWorldPos = screenToWorld(clientX, clientY);
    elCtxMenu.classList.remove("hidden");
    const menuW = 230, menuH = 310;
    const left = Math.min(window.innerWidth - menuW - 10, clientX);
    const top = Math.min(window.innerHeight - menuH - 10, clientY);
    elCtxMenu.style.left = `${Math.max(8, left)}px`;
    elCtxMenu.style.top = `${Math.max(8, top)}px`;
    elCtxSearch.value = "";
    renderContextMenuList("");
    elCtxSearch.focus();
  }

  function closeContextMenu() {
    elCtxMenu.classList.add("hidden");
  }

  function renderContextMenuList(q) {
    const kw = q.trim().toLowerCase();
    const list = Object.values(state.schema.nodes).filter(
      (n) => !kw || n.title.toLowerCase().includes(kw) || n.type.toLowerCase().includes(kw) || n.description.toLowerCase().includes(kw)
    );
    elCtxList.innerHTML = list
      .map(
        (n) => `
        <button type="button" class="ctx-item" data-type="${n.type}">
          <span>${escHtml(n.title)}</span>
          <span class="ctx-item-cat">${escHtml(state.catName[n.category] || "")}</span>
        </button>`
      )
      .join("");
    elCtxList.querySelectorAll(".ctx-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        addNodeAt(btn.dataset.type, state.ctxWorldPos.x - NODE_WIDTH / 2, state.ctxWorldPos.y - 30);
        closeContextMenu();
      });
    });
  }

  // ---------- Mouse / Canvas / Keyboard Interactions ----------
  function bindEvents() {
    // Palette search
    elPaletteSearch.addEventListener("input", () => renderPalette(elPaletteSearch.value));

    // Flow switcher & name
    elFlowSelect.addEventListener("change", () => {
      if (elFlowSelect.value) loadFlow(elFlowSelect.value);
    });
    elFlowName.addEventListener("input", () => {
      state.graph.name = elFlowName.value;
      scheduleCompile();
    });

    $("btnNewFlow").addEventListener("click", createNewFlow);
    $("btnSaveFlow").addEventListener("click", saveCurrentFlow);
    elUndo.addEventListener("click", undo);
    elRedo.addEventListener("click", redo);
    $("btnAutoLayout").addEventListener("click", autoLayout);
    elRunBtn.addEventListener("click", toggleRun);

    // Export actions
    $("btnExportPy").addEventListener("click", async () => {
      state.graph.name = elFlowName.value.trim() || "未命名流程";
      const res = await api("/api/export/py", { method: "POST", body: JSON.stringify(state.graph) });
      if (res.ok) {
        toast(`已导出脚本: exports/${res.filename}`, "ok");
      } else {
        toast(res.error || "导出失败", "err");
      }
    });

    $("btnExportExe").addEventListener("click", async () => {
      const btn = $("btnExportExe");
      btn.disabled = true;
      btn.textContent = "打包中...";
      toast("正在用 PyInstaller 打包独立 .exe，大约需要 20~60 秒...");
      try {
        state.graph.name = elFlowName.value.trim() || "未命名流程";
        const res = await api("/api/export/exe", { method: "POST", body: JSON.stringify(state.graph) });
        if (res.ok) {
          toast(res.note ? `${res.note}: exports/${res.filename}` : `打包完成: exports/${res.filename}`, "ok");
        } else {
          toast(res.error || "打包失败", "err");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "打包 .exe";
      }
    });

    $("btnCopyCode").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(state.compiledCode);
        toast("已复制编译后的 Python 代码", "ok");
      } catch (_) {
        toast("复制失败，请手动全选复制", "err");
      }
    });

    $("btnOpenExports").addEventListener("click", () => api("/api/open_exports", { method: "POST" }));
    $("btnClearLogs").addEventListener("click", () => {
      state.logs = [];
      elConsoleList.innerHTML = "";
    });
    $("btnCloseWinDialog").addEventListener("click", () => elWinDialog.close());

    // Remote target selector & manager
    elTargetSelect.addEventListener("change", () => {
      state.selectedTargetId = elTargetSelect.value;
      elTargetSelect.classList.toggle("is-remote", Boolean(state.selectedTargetId));
      updateRunButtonUI();
    });
    $("btnManageTargets").addEventListener("click", async () => {
      renderTargetManagerList();
      elTargetDialog.showModal();
      await refreshFlyButter(true);
    });
    $("btnCloseTargetDialog").addEventListener("click", () => elTargetDialog.close());

    $("btnExportBundle").addEventListener("click", exportCurrentFlowBundle);
    if ($("btnDialogExportBundle")) {
      $("btnDialogExportBundle").addEventListener("click", exportCurrentFlowBundle);
    }
    $("btnPushFlyButter").addEventListener("click", pushCurrentFlowToFlyButter);
    $("btnDialogPushFlow").addEventListener("click", pushCurrentFlowToFlyButter);

    $("targetDialogTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-dtab]");
      if (!btn) return;
      const tab = btn.dataset.dtab;
      $("targetDialogTabs").querySelectorAll(".dialog-tab").forEach((b) => b.classList.toggle("active", b === btn));
      $("dtab-flybutter").classList.toggle("hidden", tab !== "flybutter");
      $("dtab-manual").classList.toggle("hidden", tab !== "manual");
    });

    $("btnSaveFbConfig").addEventListener("click", async () => {
      const btn = $("btnSaveFbConfig");
      btn.disabled = true;
      btn.textContent = "连接中...";
      try {
        const res = await api("/api/flybutter/config", {
          method: "POST",
          body: JSON.stringify({
            server: $("inpFbServer").value.trim(),
            token: $("inpFbToken").value.trim(),
            auto_runner: false,
          }),
        });
        if (res.ok) {
          state.fb = { configured: Boolean(res.configured), config: res.config || {}, runner: res.runner || {}, error: res.flylanError || "" };
          state.flylanAgents = res.agents || [];
          renderTargetSelect();
          renderFlyButterUI();
          toast(res.configured ? `FlyButter 连接成功（${(res.agents || []).filter((a) => a.online).length} 台在线 · ${res.latency_ms || 0}ms）` : "已清空 FlyButter 配置", "ok");
        } else {
          await refreshFlyButter(false);
          toast(res.error || "连接 FlyButter 失败，请检查地址与令牌", "err");
        }
      } finally {
        btn.disabled = false;
        btn.textContent = "保存并连接";
      }
    });

    $("btnRefreshFbAgents").addEventListener("click", async () => {
      await refreshFlyButter(true);
      toast(`已刷新 FlyLan 电脑列表（${(state.flylanAgents || []).filter((a) => a.online).length} 台在线）`, "ok");
    });
    $("btnAddTarget").addEventListener("click", async () => {
      const name = $("inpTargetName").value.trim();
      const url = $("inpTargetUrl").value.trim();
      const token = $("inpTargetToken").value.trim();
      if (!url) {
        toast("请填写远程主机地址，如 http://192.168.1.50:19876", "err");
        return;
      }
      const saved = await api("/api/targets", { method: "POST", body: JSON.stringify({ name, url, token }) });
      if (!saved.ok) {
        toast(saved.error || "保存失败", "err");
        return;
      }
      $("inpTargetName").value = "";
      $("inpTargetUrl").value = "";
      $("inpTargetToken").value = "";
      state.selectedTargetId = saved.target.id;
      await refreshTargets();
      updateRunButtonUI();
      const ping = await api("/api/targets/ping", { method: "POST", body: JSON.stringify({ id: saved.target.id }) });
      if (ping.ok) {
        toast(`已添加并连接成功 · ${ping.hostname} (${ping.latency_ms}ms)`, "ok");
      } else {
        toast(`已保存主机，但暂未连上：${ping.error || "请检查被控端 FlowAgent 是否运行"}`, "err");
      }
    });

    // Tabs
    document.querySelectorAll(".panel-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Zoom HUD
    $("btnZoomIn").addEventListener("click", () => zoomAroundCenter(1.15));
    $("btnZoomOut").addEventListener("click", () => zoomAroundCenter(1 / 1.15));
    $("btnFitView").addEventListener("click", fitView);

    // Drag-and-drop from palette onto canvas
    elStage.addEventListener("dragover", (e) => e.preventDefault());
    elStage.addEventListener("drop", (e) => {
      e.preventDefault();
      const ntype = e.dataTransfer.getData("text/node-type");
      if (!ntype) return;
      const pos = screenToWorld(e.clientX, e.clientY);
      addNodeAt(ntype, pos.x - NODE_WIDTH / 2, pos.y - 24);
    });

    // Right click context menu on canvas
    elStage.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      if (e.target.closest(".flow-node")) return;
      openContextMenu(e.clientX, e.clientY);
    });
    elCtxSearch.addEventListener("input", () => renderContextMenuList(elCtxSearch.value));
    document.addEventListener("mousedown", (e) => {
      if (!elCtxMenu.classList.contains("hidden") && !e.target.closest("#contextMenu")) {
        closeContextMenu();
      }
    });

    // Wheel zoom centered at pointer
    elStage.addEventListener(
      "wheel",
      (e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.09 : 1 / 1.09;
        const rect = elStage.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        const nextZoom = Math.min(1.8, Math.max(0.35, state.view.zoom * factor));
        const ratio = nextZoom / state.view.zoom;
        state.view.x = mx - (mx - state.view.x) * ratio;
        state.view.y = my - (my - state.view.y) * ratio;
        state.view.zoom = nextZoom;
        applyWorldTransform();
      },
      { passive: false }
    );

    // Pointer interaction on canvas (pan / drag node / draw wire / select edge)
    let interaction = null;

    elStage.addEventListener("mousedown", (e) => {
      if (e.button === 2) return;
      if (e.target.closest(".canvas-hud-left, .canvas-hud-right, .context-menu")) return;
      closeContextMenu();

      // 1) Start drawing wire from output port
      const portDot = e.target.closest(".port-dot[data-role='out']");
      if (portDot && e.button === 0) {
        e.stopPropagation();
        const fromId = portDot.dataset.node;
        const fromPort = portDot.dataset.port;
        const startPt = getPortWorldCenter(fromId, "out", fromPort);
        interaction = { type: "wire", fromId, fromPort, startPt };
        return;
      }

      // 2) Click wire to select
      const wireG = e.target.closest(".wire-group");
      if (wireG && e.button === 0) {
        e.stopPropagation();
        state.selectedEdgeId = wireG.dataset.edgeId;
        state.selectedNodeId = null;
        renderNodes();
        renderEdges();
        renderInspector();
        return;
      }

      // 3) Drag node
      const nodeEl = e.target.closest(".flow-node");
      if (nodeEl && e.button === 0) {
        e.stopPropagation();
        const nid = nodeEl.dataset.nodeId;
        const node = state.graph.nodes.find((n) => n.id === nid);
        if (!node) return;
        state.selectedNodeId = nid;
        state.selectedEdgeId = null;
        renderNodes();
        renderEdges();
        renderInspector();
        interaction = {
          type: "drag_node",
          node,
          startMouseX: e.clientX,
          startMouseY: e.clientY,
          origX: node.x,
          origY: node.y,
          moved: false,
        };
        return;
      }

      // 4) Pan canvas
      if (e.button === 0 || e.button === 1) {
        if (e.button === 0) {
          state.selectedNodeId = null;
          state.selectedEdgeId = null;
          renderNodes();
          renderEdges();
          renderInspector();
        }
        elStage.classList.add("is-panning");
        interaction = {
          type: "pan",
          startMouseX: e.clientX,
          startMouseY: e.clientY,
          origVx: state.view.x,
          origVy: state.view.y,
        };
      }
    });

    window.addEventListener("mousemove", (e) => {
      if (!interaction) return;

      if (interaction.type === "pan") {
        state.view.x = interaction.origVx + (e.clientX - interaction.startMouseX);
        state.view.y = interaction.origVy + (e.clientY - interaction.startMouseY);
        applyWorldTransform();
      } else if (interaction.type === "drag_node") {
        const dx = (e.clientX - interaction.startMouseX) / state.view.zoom;
        const dy = (e.clientY - interaction.startMouseY) / state.view.zoom;
        if (Math.abs(dx) > 2 || Math.abs(dy) > 2) interaction.moved = true;
        interaction.node.x = snap(interaction.origX + dx);
        interaction.node.y = snap(interaction.origY + dy);
        const el = elNodesLayer.querySelector(`.flow-node[data-node-id="${CSS.escape(interaction.node.id)}"]`);
        if (el) {
          el.style.left = `${interaction.node.x}px`;
          el.style.top = `${interaction.node.y}px`;
        }
        renderEdges();
      } else if (interaction.type === "wire") {
        const cur = screenToWorld(e.clientX, e.clientY);
        const selfIn = getPortWorldCenter(interaction.fromId, "in", "in");
        const nearSelfIn = selfIn && Math.hypot(cur.x - selfIn.x, cur.y - selfIn.y) < 52;
        if (nearSelfIn) {
          elDraftWire.setAttribute("d", makeBezier(interaction.startPt.x, interaction.startPt.y, selfIn.x, selfIn.y, true));
        } else {
          elDraftWire.setAttribute("d", makeBezier(interaction.startPt.x, interaction.startPt.y, cur.x, cur.y, false));
        }
      }
    });

    window.addEventListener("mouseup", (e) => {
      if (!interaction) return;

      if (interaction.type === "pan") {
        elStage.classList.remove("is-panning");
      } else if (interaction.type === "drag_node") {
        if (interaction.moved) pushHistory();
      } else if (interaction.type === "wire") {
        elDraftWire.setAttribute("d", "");
        // Magnetic snap to any nearby input port dot (within 28px screen radius)
        let toId = null;
        let bestDist = 28;
        elNodesLayer.querySelectorAll(".port-dot[data-role='in']").forEach((dot) => {
          const r = dot.getBoundingClientRect();
          const dist = Math.hypot(e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2));
          if (dist < bestDist) {
            bestDist = dist;
            toId = dot.dataset.node;
          }
        });

        // Fallback to node card drop (for self-loop, require dropping on left half or near input port)
        if (!toId) {
          const targetEl = document.elementFromPoint(e.clientX, e.clientY);
          const targetNodeEl = targetEl?.closest(".flow-node");
          if (targetNodeEl) {
            const candidateId = targetNodeEl.dataset.nodeId;
            if (candidateId !== interaction.fromId) {
              toId = candidateId;
            } else {
              const nr = targetNodeEl.getBoundingClientRect();
              if (e.clientX < nr.left + nr.width * 0.45) {
                toId = candidateId;
              }
            }
          }
        }

        if (toId) {
          const toNode = state.graph.nodes.find((n) => n.id === toId);
          const toSchema = toNode && state.schema.nodes[toNode.type];
          if (toSchema && (toSchema.inputs || []).length > 0) {
            // One wire per (fromId, fromPort) keeps execution deterministic
            state.graph.edges = state.graph.edges.filter(
              (ed) => !(ed.from === interaction.fromId && ed.fromPort === interaction.fromPort)
            );
            const newEdge = {
              id: genId("e"),
              from: interaction.fromId,
              fromPort: interaction.fromPort,
              to: toId,
              toPort: "in",
            };
            if (toId === interaction.fromId) {
              newEdge.retryDelay = 1;
              newEdge.maxRetries = 0;
            }
            state.graph.edges.push(newEdge);
            if (toId === interaction.fromId) {
              state.selectedEdgeId = newEdge.id;
              state.selectedNodeId = null;
              toast("已建立自循环等待，可在右侧设置重试间隔秒数", "ok");
            }
            pushHistory();
            renderAll();
            scheduleCompile();
          }
        }
      }

      interaction = null;
    });

    // Global keyboard shortcuts
    window.addEventListener("keydown", (e) => {
      const tag = document.activeElement?.tagName;
      const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

      if (e.key === "F5") {
        e.preventDefault();
        toggleRun();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentFlow();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !inInput) {
        e.preventDefault();
        undo();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y" && !inInput) {
        e.preventDefault();
        redo();
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && !inInput) {
        e.preventDefault();
        deleteSelected();
      }
      if (e.key === "Escape") {
        closeContextMenu();
      }
    });
  }

  function zoomAroundCenter(factor) {
    const rect = elStage.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const nextZoom = Math.min(1.8, Math.max(0.35, state.view.zoom * factor));
    const ratio = nextZoom / state.view.zoom;
    state.view.x = cx - (cx - state.view.x) * ratio;
    state.view.y = cy - (cy - state.view.y) * ratio;
    state.view.zoom = nextZoom;
    applyWorldTransform();
  }

  boot();
})();
