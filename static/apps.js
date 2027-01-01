(() => {
  const $ = (id) => document.getElementById(id);

  let cachedApps = [];
  let activeAppFilter = "all";
  let appsSettingsInitialized = false;
  let toastTimer = null;

  const fmt = (n, d = 1) => {
    const num = Number(n);
    return Number.isFinite(num) ? num.toFixed(d) : "0";
  };

  function escapeHtml(str) {
    return String(str || "").replace(/[&<>"']/g, (ch) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
    ));
  }

  function formatProcCount(n) {
    if (n === 1) return "عملية واحدة";
    if (n === 2) return "عمليتان";
    if (n >= 3 && n <= 10) return `${n} عمليات`;
    return `${n} عملية`;
  }

  /* Sync Apple Light / Dark Theme across both pages */
  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("power_ui_theme", next);
    $("themeIconSun").classList.toggle("hidden", next === "dark");
    $("themeIconMoon").classList.toggle("hidden", next !== "dark");
  }

  applyTheme(localStorage.getItem("power_ui_theme") || "light");

  $("themeToggleBtn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  function showToast(msg) {
    const el = $("appsToast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3500);
  }

  async function fetchLiveHeader() {
    try {
      const res = await fetch("/api/live", { cache: "no-store" });
      if (!res.ok) return;
      const snap = await res.json();
      const sys = snap.system || {};
      const batt = sys.battery || {};
      const p = snap.power || {};

      const pill = $("powerStatusPill");
      const txt = $("powerStatusText");
      pill.className = "status-pill";
      if (snap.power_mode === "charging") {
        pill.classList.add("status-charging");
        txt.textContent = `يشحن · ${fmt(p.wall_ac_w, 0)} W`;
      } else if (snap.power_mode === "ac_full") {
        pill.classList.add("status-ac");
        txt.textContent = `على الشاحن · ${fmt(p.wall_ac_w, 0)} W`;
      } else if (snap.power_mode === "battery") {
        pill.classList.add("status-battery");
        txt.textContent = `بطارية · ${fmt(p.system_dc_w, 0)} W`;
      } else {
        txt.textContent = "غير محدد";
      }

      const pct = batt.percent !== null && batt.percent !== undefined ? Math.max(0, Math.min(100, batt.percent)) : null;
      $("batteryPercent").textContent = pct !== null ? `${fmt(pct, 0)}%` : "--%";
      const bFill = $("batteryFill");
      bFill.style.width = `${pct !== null ? Math.max(6, pct) : 0}%`;
      bFill.className = "battery-fill";
      if (snap.power_mode === "charging") bFill.classList.add("is-charging");
      else if (pct !== null && pct <= 20) bFill.classList.add("is-low");
    } catch (_) {
      $("powerStatusText").textContent = "انقطع الاتصال";
    }
  }

  function updateKPIs(apps) {
    let openCnt = 0;
    let bgCnt = 0;
    let bgRam = 0;
    let managedCnt = 0;
    let sysCnt = 0;

    for (const a of apps) {
      if (a.protected || a.status === "system") {
        sysCnt++;
      } else {
        if (a.managed) managedCnt++;
        if (a.status === "open") {
          openCnt++;
        } else if (a.status === "background" || a.status === "closing") {
          bgCnt++;
          bgRam += Number(a.ram_mb) || 0;
        }
      }
    }

    $("kpiOpenCount").textContent = openCnt;
    $("kpiBgCount").textContent = bgCnt;
    $("kpiBgRam").textContent = `${fmt(bgRam, 0)} MB مستخدمة`;
    $("kpiManagedCount").textContent = managedCnt;
    $("kpiSysCount").textContent = sysCnt;
  }

  function renderAppsList() {
    const listEl = $("appsList");
    if (!listEl) return;
    const query = ($("appsSearchInput").value || "").trim().toLowerCase();

    const filtered = cachedApps.filter((a) => {
      if (activeAppFilter === "managed" && !a.managed) return false;
      if (activeAppFilter === "open" && a.status !== "open") return false;
      if (activeAppFilter === "background" && a.status !== "background" && a.status !== "closing") return false;
      if (activeAppFilter === "system" && a.status !== "system") return false;
      if (!query) return true;
      return a.label.toLowerCase().includes(query) || a.exe.toLowerCase().includes(query);
    });

    if (filtered.length === 0) {
      listEl.innerHTML = '<div class="empty-cell">لا توجد تطبيقات مطابقة.</div>';
      return;
    }

    listEl.innerHTML = filtered
      .map((a) => {
        const isSys = Boolean(a.protected) || a.status === "system";
        const checked = !isSys && Boolean(a.managed);

        let dotClass = "tl-yellow";
        let stateClass = "app-state-bg";
        let stateLabel = "في الخلفية";

        if (isSys) {
          dotClass = "tl-red";
          stateClass = "app-state-system";
          stateLabel = "نظام محمي";
        } else if (a.status === "open") {
          dotClass = "tl-green";
          stateClass = "app-state-open";
          stateLabel = "شغّال ومفتوح";
        } else if (a.status === "closing") {
          dotClass = "tl-yellow";
          stateClass = "app-state-closing";
          stateLabel = `سيُغلق خلال ${a.countdown_sec ?? 0} ث`;
        } else if (a.status === "stopped") {
          dotClass = "tl-yellow";
          stateClass = "app-state-stopped";
          stateLabel = "مغلق حالياً";
        }

        const metrics = isSys
          ? `<span>${formatProcCount(a.count)}</span><span>·</span><span>عملية نظام</span>`
          : (a.count > 0
              ? `<span>${formatProcCount(a.count)}</span><span>·</span><bdi>${fmt(a.ram_mb, 0)} MB</bdi>${a.cpu_pct > 0 ? `<span>·</span><bdi>${fmt(a.cpu_pct, 1)}% CPU</bdi>` : ""}`
              : "<span>0 عمليات</span>");

        const toggleBtn = isSys
          ? `<button type="button" class="app-toggle is-locked" disabled aria-label="نظام محمي" title="عملية نظام محمية — لا يمكن تحديدها"></button>`
          : `<button type="button" role="switch" aria-checked="${checked}" class="app-toggle ${checked ? "is-on" : ""}" data-exe="${escapeHtml(a.exe)}" data-managed="${checked ? "1" : "0"}" title="${checked ? "مفعّل: سيُغلق بالكامل إذا لم تكن نافذته مفتوحة" : "فعّل للمراقبة والإغلاق التلقائي"}"></button>`;

        const killBtn = isSys
          ? `<button type="button" class="app-kill-btn" disabled title="محمي من النظام">محمي</button>`
          : `<button type="button" class="app-kill-btn" data-exe="${escapeHtml(a.exe)}" ${a.count === 0 ? "disabled" : ""}>إغلاق كامل</button>`;

        return `
          <div class="app-row ${checked ? "is-managed" : ""} ${isSys ? "is-system" : ""}">
            ${toggleBtn}
            <div class="app-info">
              <div class="app-title-line">
                <span class="tl-dot ${dotClass}"></span>
                <span class="app-title">${escapeHtml(a.label)}</span>
              </div>
              <span class="app-exe">${escapeHtml(a.exe)}</span>
            </div>
            <span class="app-state ${stateClass}"><i class="tl-dot ${dotClass}"></i>${stateLabel}</span>
            <span class="app-metrics">${metrics}</span>
            ${killBtn}
          </div>`;
      })
      .join("");
  }

  function renderCleanupLog(log) {
    const wrap = $("cleanupLogWrap");
    const list = $("cleanupLogList");
    if (!wrap || !list) return;
    if (!log || log.length === 0) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    list.innerHTML = log
      .slice(0, 12)
      .map(
        (item) => `
        <div class="cleanup-log-item">
          <span><strong>${escapeHtml(item.label)}</strong> · ${formatProcCount(item.killed)} · تحرير <bdi>${fmt(item.freed_mb, 0)} MB</bdi> (${escapeHtml(item.reason)})</span>
          <span>${escapeHtml(item.time)}</span>
        </div>`
      )
      .join("");
  }

  async function fetchApps() {
    try {
      const res = await fetch("/api/apps", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      cachedApps = data.apps || [];
      if (!appsSettingsInitialized) {
        $("autoKillToggle").checked = data.auto_kill_enabled !== false;
        $("autoKillGraceInput").value = data.auto_kill_grace_sec || 5;
        appsSettingsInitialized = true;
      }
      updateKPIs(cachedApps);
      renderAppsList();
      renderCleanupLog(data.cleanup_log || []);
    } catch (_) {}
  }

  async function saveAppsSettings() {
    const enabled = $("autoKillToggle").checked;
    const grace = Math.max(2, Math.min(60, parseInt($("autoKillGraceInput").value, 10) || 5));
    $("autoKillGraceInput").value = grace;
    await fetch("/api/apps/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto_kill_enabled: enabled, auto_kill_grace_sec: grace }),
    });
    showToast(enabled ? `تم تفعيل الإغلاق التلقائي بعد ${grace} ثوانٍ.` : "تم إيقاف الإغلاق التلقائي مؤقتاً.");
  }

  $("refreshAppsBtn").addEventListener("click", fetchApps);
  $("appsSearchInput").addEventListener("input", renderAppsList);
  $("autoKillToggle").addEventListener("change", saveAppsSettings);
  $("autoKillGraceInput").addEventListener("change", saveAppsSettings);

  const filterBtns = document.querySelectorAll("#appsFilterSeg .chip");
  filterBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      filterBtns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeAppFilter = btn.dataset.filter || "all";
      renderAppsList();
    });
  });

  /* Apple-style Confirmation Alert */
  let pendingKillAction = null;

  function openKillConfirm({ title, desc, confirmLabel = "إغلاق كامل", onConfirm }) {
    $("killConfirmTitle").textContent = title;
    $("killConfirmDesc").textContent = desc;
    $("killConfirmOkBtn").textContent = confirmLabel;
    pendingKillAction = onConfirm;
    $("killConfirmModal").classList.remove("hidden");
    $("killConfirmOkBtn").focus();
  }

  function closeKillConfirm() {
    $("killConfirmModal").classList.add("hidden");
    pendingKillAction = null;
  }

  $("killConfirmCancelBtn").addEventListener("click", closeKillConfirm);
  $("killConfirmModal").addEventListener("click", (e) => {
    if (e.target === $("killConfirmModal")) closeKillConfirm();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("killConfirmModal").classList.contains("hidden")) {
      closeKillConfirm();
    }
  });
  $("killConfirmOkBtn").addEventListener("click", async () => {
    const fn = pendingKillAction;
    closeKillConfirm();
    if (typeof fn === "function") await fn();
  });

  $("appsList").addEventListener("click", async (e) => {
    const toggle = e.target.closest(".app-toggle");
    if (toggle && !toggle.disabled) {
      const exe = toggle.dataset.exe;
      const nextManaged = toggle.dataset.managed !== "1";
      toggle.dataset.managed = nextManaged ? "1" : "0";
      toggle.setAttribute("aria-checked", String(nextManaged));
      toggle.classList.toggle("is-on", nextManaged);
      const row = toggle.closest(".app-row");
      if (row) row.classList.toggle("is-managed", nextManaged);
      const target = cachedApps.find((a) => a.exe === exe);
      if (target) target.managed = nextManaged;
      updateKPIs(cachedApps);

      await fetch("/api/apps/manage", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exe, managed: nextManaged }),
      });
      showToast(
        nextManaged
          ? `تمت إضافة ${exe} للمراقبة التلقائية.`
          : `تمت إزالة ${exe} من المراقبة.`
      );
      setTimeout(fetchApps, 250);
      return;
    }

    const btn = e.target.closest(".app-kill-btn");
    if (!btn || btn.disabled) return;
    const exe = btn.dataset.exe;
    const appInfo = cachedApps.find((a) => a.exe === exe);
    const label = appInfo ? appInfo.label : exe;
    const procText = appInfo ? formatProcCount(appInfo.count) : "جميع عملياته";
    const ramText = appInfo && appInfo.ram_mb > 0 ? ` وتحرير قرابة ${fmt(appInfo.ram_mb, 0)} MB` : "";

    openKillConfirm({
      title: `إغلاق «${label}» بالكامل؟`,
      desc: `سيتم إيقاف ${procText}${ramText} فوراً. قد تفقد أي عمل غير محفوظ داخل التطبيق.`,
      confirmLabel: "إغلاق كامل",
      onConfirm: async () => {
        const res = await fetch("/api/apps/kill", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ exe }),
        });
        if (res.ok) {
          const out = await res.json();
          showToast(
            out.total_killed > 0
              ? `تم إغلاق ${formatProcCount(out.total_killed)} من ${label} وتحرير ${fmt(out.total_freed_mb, 0)} MB.`
              : `لا توجد عمليات نشطة لـ ${label}.`
          );
          fetchApps();
        }
      },
    });
  });

  $("killManagedBtn").addEventListener("click", () => {
    const runningManaged = cachedApps.filter((a) => a.managed && !a.protected && a.count > 0);
    if (runningManaged.length === 0) {
      showToast("لا توجد عمليات شغّالة للتطبيقات المراقَبة حالياً.");
      return;
    }
    const totalProcs = runningManaged.reduce((s, a) => s + (a.count || 0), 0);
    const totalRam = runningManaged.reduce((s, a) => s + (a.ram_mb || 0), 0);

    openKillConfirm({
      title: `إغلاق جميع التطبيقات المحددة؟`,
      desc: `سيتم إيقاف ${runningManaged.length} تطبيق (${formatProcCount(totalProcs)}) وتحرير قرابة ${fmt(totalRam, 0)} MB فوراً. قد تفقد أي عمل غير محفوظ.`,
      confirmLabel: "إغلاق الكل",
      onConfirm: async () => {
        const res = await fetch("/api/apps/kill", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        if (res.ok) {
          const out = await res.json();
          showToast(
            out.total_killed > 0
              ? `تم تنظيف ${formatProcCount(out.total_killed)} وتحرير ${fmt(out.total_freed_mb, 0)} MB.`
              : "لا توجد عمليات شغّالة للتطبيقات المراقَبة حالياً."
          );
          fetchApps();
        }
      },
    });
  });

  // Boot
  fetchLiveHeader();
  fetchApps();
  setInterval(fetchLiveHeader, 2000);
  setInterval(fetchApps, 2500);
})();
