/**
 * process-tools 前端伴生组件：事件驱动自动刷新（2026-12-05 改版）。
 *
 * 取代旧的「每 3s 盲猜状态 + runKey 去重」方案——那个方案因 run_at 是
 * workspace 全局 last_run_at（跨会话漂移）导致重复刷 / 丢补刷。新方案
 * 用「进程通知气泡到达」当作「有事发生」的明确事件信号：
 *
 *  1. 每 6s 读宿主非消费气泡端点 GET /console/push-messages（不带
 *     session_id → get_recent 只读，不与宿主消费型 take() 抢）；页面切到
 *     后台时停轮询，回前台立即补探一次（后台零请求）。
 *  2. 气泡文本格式（后端 _push_bubble）：首行状态 + chat_id=<真 chat UUID>。
 *     解析 chat_id，非当前会话略过。
 *  3. T1：A1=前端活跃（发送按钮 loading 类）+ B1=后端活跃（官方
 *     GET /api/chats/{chat_id}/status）。两者都活跃 → 页面正在显示生成 → 略过。
 *  4. 否则随机等 3~4s。
 *  5. T2：A2 + B2 再查。B2 活跃而 A2 不活跃（后端在跑、页面没跟上）→
 *     reload 前复核 URL chat_id 未变（防用户期间切换）→ location.reload()。
 *     其余情况（都空闲 / 前端活跃 / 后端不活跃）一律略过。
 *
 * 两道安全闸（气泡 chat_id 匹配当前会话 + reload 前 URL 复核）确保不刷错
 * 会话。只管理 /chat/<UUID> 页面，草稿由宿主 localStorage 自动存取。
 */
(function () {
  "use strict";

  // 事件驱动自动刷新（2026-12-05，取代每 3s 盲猜状态）：
  // 气泡到达 = 「有事发生」信号 → 只处理命中当前会话的气泡 → T1/T2 判据
  // （3~4s 随机等待）+ reload 前 URL 复核，确保不误刷、不刷错会话。
  // 气泡文本格式（后端 _push_bubble）：固定前缀 + 首行 + chat_id 尾行。
  var PROBE_INTERVAL_MS = 6000; // 气泡在宿主 store 存活 60s，6s 轮询不会漏；后台停轮询
  var BUBBLE_PREFIX = "[进程通知]\n"; // 本插件气泡固定前缀，区分其他程序的通知
  var CHAT_ID_RE = /^chat_id=([0-9a-zA-Z_-]+)$/; // 只匹配尾行整行
  var SEEN_MAX = 500; // >= 宿主 store _MAX_MESSAGES，防裁剪导致重复处理
  var STATUS_TIMEOUT_MS = 3000; // 问后端最多等 3s，超时略过（幂等，无锁无补跑）
  var bubbleSeenKey = "qptBubbleProbeSeen";
  var BUSY_WAIT_MIN_MS = 3000;
  var BUSY_WAIT_MAX_MS = 4000;
  var TAG = "[process-tools/live-refresh]";
  var reloadTriggered = false; // 只在真正 reload 那一点置位，防并发流程重复导航
  // 无流程级 inFlight 互斥：每条命中本会话的气泡独立走完 T1/T2 检查（不阻塞、
  // 不丢气泡、fetch 超时不卡死）；reload() 是异步导航，导航提交前的窗口里
  // 其它流程可能也走到 T2，故用 reloadTriggered 在 reload 那一点做显式单次闸。

  if (window.__qptLiveRefreshInstalled) return; // SPA 重复加载防御
  window.__qptLiveRefreshInstalled = true;

  function getHeader() {
    var v = "";
    try {
      if (window.QwenPaw && window.QwenPaw.host) {
        v = window.QwenPaw.host.getApiToken ? window.QwenPaw.host.getApiToken() : "";
      }
    } catch (_) {}
    var h = {};
    if (v) h["Authorization"] = "Bearer " + v;
    return h;
  }

  // 当前 URL 的 chat UUID（每次现取，reload 前复核用）
  function chatIdFromUrl() {
    var m = (location.pathname || "").match(/^\/chat\/([0-9a-zA-Z_-]+)/);
    return m ? m[1] : null;
  }

  function getApiUrl(path) {
    try {
      if (window.QwenPaw && window.QwenPaw.host && window.QwenPaw.host.getApiUrl) {
        return window.QwenPaw.host.getApiUrl(path);
      }
    } catch (_) {}
    return window.location.origin + "/api" + path;
  }

  // 官方单 chat 活跃状态：GET /api/chats/{chat_id}/status → {status}
  // 最多等 3s（AbortController），超时 abort → 调用方 catch 略过，不卡流程。
  async function isChatRunning(chatId) {
    var controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    var timer = null;
    if (controller) {
      timer = setTimeout(function () { controller.abort(); }, STATUS_TIMEOUT_MS);
    }
    try {
      var opts = { headers: getHeader() };
      if (controller) opts.signal = controller.signal;
      var resp = await fetch(getApiUrl("/chats/" + encodeURIComponent(chatId) + "/status"), opts);
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      var d = await resp.json();
      return d.status === "running";
    } finally {
      if (timer) clearTimeout(timer); // 正常返回/异常都清表，防 timer 泄漏
    }
  }

  function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  // 前端活跃 A：本页发送按钮处于 loading 态——class
  // qwenpaw-sender-actions-btn-loading-button 从发出消息起覆盖整个 run
  // （含等待吐字的思考空窗），是「页面正在展示生成」的精确 UI 信号。
  function pageIsActive() {
    try {
      return !!document.querySelector(".qwenpaw-sender-actions-btn-loading-button");
    } catch (_) { return false; }
  }

  // 事件驱动 reload（2026-12-05 定稿）：气泡命中当前会话 →
  //   T1: A1=前端活跃 ∧ B1=后端活跃 → 都活跃则略过（页面在显示生成）
  //   等 3~4s 随机 →
  //   T2: B2 活跃 ∧ A2 不活跃 → reload（后端在跑、页面没跟上）；否则略过
  // 另加两道安全闸：气泡 chat_id 必须匹配当前会话；reload 前复核 URL 未切会话。
  async function handleBubble(chatId) {
    var urlChat = chatIdFromUrl();
    if (!urlChat || chatId !== urlChat) return; // 闸1：不是当前会话，略过

    // T1：前端活跃 A1 + 后端活跃 B1，都活跃 → 页面正在显示生成，略过
    var a1 = pageIsActive();
    var b1;
    try { b1 = await isChatRunning(chatId); } catch (_) { return; } // 查不到 → 保守不刷
    if (a1 && b1) return;

    var waitMs = BUSY_WAIT_MIN_MS + Math.random() * (BUSY_WAIT_MAX_MS - BUSY_WAIT_MIN_MS);
    await sleep(waitMs);

    // T2：后端活跃 B2 + 前端活跃 A2，B2 活跃而 A2 不活跃 → reload
    var a2 = pageIsActive();
    var b2;
    try { b2 = await isChatRunning(chatId); } catch (_) { return; }
    if (b2 && !a2) {
      if (chatIdFromUrl() !== urlChat) return; // 闸2：reload 前最后复核 URL（覆盖等待与后端查询期间的切会话）
      if (reloadTriggered) return; // 单次闸：并发流程已有一次 reload 在途
      reloadTriggered = true;
      console.info(TAG, "T2后端活跃而前端空闲，reload：", chatId);
      location.reload();
    }
    // 其余情况（含都空闲 / A2活跃 / B2不活跃）一律略过
  }

  async function probeBubbleOnce() {
    try {
      var resp = await fetch(getApiUrl("/console/push-messages"), { headers: getHeader() });
      if (!resp.ok) return;
      var data = await resp.json();
      var msgs = data.messages || [];
      var seen = {};
      try { seen = JSON.parse(sessionStorage.getItem(bubbleSeenKey) || "{}"); } catch (_) {}
      var changed = false;
      var urlChat = chatIdFromUrl() || "";
      for (var i = 0; i < msgs.length; i++) {
        var m = msgs[i];
        var id = m && m.id;
        if (!id || seen[id]) continue;
        var text = m.text || "";
        if (text.indexOf(BUBBLE_PREFIX) !== 0) continue; // 非本插件气泡，跳过
        var lines = text.split("\n");
        var match = CHAT_ID_RE.exec(lines[lines.length - 1] || ""); // 只从尾行取 chat_id
        if (!match) continue; // 尾行不是 chat_id=xxx，跳过（防首行 name 误匹配）
        seen[id] = 1;
        changed = true;
        if (match[1] === urlChat) {
          handleBubble(match[1]).catch(function (e) {
            console.warn(TAG, "handleBubble 异常（已吞，不影响轮询）:", e);
          });
        }
      }
      if (changed) {
        var keys = Object.keys(seen);
        if (keys.length > SEEN_MAX) {
          var trimmed = {};
          for (var j = keys.length - SEEN_MAX; j < keys.length; j++) trimmed[keys[j]] = 1;
          seen = trimmed;
        }
        try { sessionStorage.setItem(bubbleSeenKey, JSON.stringify(seen)); } catch (_) {}
      }
    } catch (e) {
      // 探针静默：不影响任何宿主行为
    }
  }

  // 后台休眠：切到别的标签页停轮询（零请求），回前台立即补探一次再恢复定时。
  var probeTimer = null;
  function startProbe() {
    if (probeTimer === null) {
      probeTimer = setInterval(probeBubbleOnce, PROBE_INTERVAL_MS);
    }
  }
  function stopProbe() {
    if (probeTimer !== null) {
      clearInterval(probeTimer);
      probeTimer = null;
    }
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      stopProbe();
    } else {
      probeBubbleOnce();
      startProbe();
    }
  });
  if (!document.hidden) {
    probeBubbleOnce();
    startProbe();
  }

})();
