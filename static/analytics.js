(() => {
  const $ = (id) => document.getElementById(id);

  let currentRange = "daily";
  let currentSection = "energy";
  let chartMode = "combo"; // combo | bars | line
  let latestData = null;

  const fmt = (n, d = 1) => {
    const num = Number(n);
    return Number.isFinite(num) ? num.toFixed(d) : "0";
  };

  function getCssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function escapeHtml(str) {
    return String(str || "").replace(/[&<>"']/g, (ch) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]
    ));
  }

  function formatMinutes(mins) {
    const m = Math.max(0, Math.round(mins || 0));
    if (m < 60) return `${m} د`;
    const h = Math.floor(m / 60);
    const rem = m % 60;
    return rem > 0 ? `${h} س ${rem} د` : `${h} س`;
  }

  function formatMb(mb) {
    const val = Number(mb) || 0;
    if (val >= 1024) return `${fmt(val / 1024, 2)} GB`;
    return `${fmt(val, 0)} MB`;
  }

  /* Theme Sync */
  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("power_ui_theme", next);
    $("themeIconSun").classList.toggle("hidden", next === "dark");
    $("themeIconMoon").classList.toggle("hidden", next !== "dark");
    renderCharts();
  }

  applyTheme(localStorage.getItem("power_ui_theme") || "light");
  $("themeToggleBtn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  /* Live Topbar Badge */
  async function fetchLiveHeader() {
    try {
      const res = await fetch("/api/live", { cache: "no-store" });
      if (!res.ok) return;
      const snap = await res.json();
      const batt = (snap.system || {}).battery || {};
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
    } catch (_) {}
  }

  /* Interactive HiDPI Combo Chart Engine (Apple Bars + Smooth Bezier Curve + Hover Tooltip) */
  const chartStates = {};

  function drawComboChart(canvasId, tooltipId, config) {
    const canvas = $(canvasId);
    const tooltip = $(tooltipId);
    if (!canvas || !config || !Array.isArray(config.items)) return;

    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;

    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const w = rect.width;
    const h = rect.height;
    const isNarrow = w < 480;
    const pad = isNarrow
      ? { top: 16, right: chartMode === "bars" ? 10 : 34, bottom: 28, left: 36 }
      : { top: 20, right: 48, bottom: 32, left: 48 };
    const plotW = w - pad.left - pad.right;
    const plotH = h - pad.top - pad.bottom;

    ctx.clearRect(0, 0, w, h);

    const items = config.items;
    const gridCol = getCssVar("--chart-grid") || "rgba(60,60,67,0.1)";
    const labelCol = getCssVar("--chart-label") || "#86868b";

    const maxBar = Math.max(config.minBarMax || 1, ...items.map((x) => x.barVal || 0)) * 1.15;
    const maxLine = Math.max(config.minLineMax || 1, ...items.map((x) => x.lineVal || 0)) * 1.18;

    // Horizontal grid + Left Y axis (Bars) + Right Y axis (Curve)
    const steps = 4;
    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.font = `${isNarrow ? 9.5 : 11}px -apple-system, "SF Pro Text", "Inter", "IBM Plex Sans Arabic", "Cairo", sans-serif`;

    for (let i = 0; i <= steps; i++) {
      const ratio = i / steps;
      const y = Math.round(pad.top + plotH - ratio * plotH) + 0.5;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();

      ctx.fillStyle = config.barColor;
      ctx.textAlign = "right";
      ctx.fillText(config.formatBarAxis(maxBar * ratio), pad.left - 8, y + 4);

      if (chartMode !== "bars") {
        ctx.fillStyle = config.lineColor;
        ctx.textAlign = "left";
        ctx.fillText(config.formatLineAxis(maxLine * ratio), pad.left + plotW + 8, y + 4);
      }
    }

    const n = items.length;
    if (n === 0) return;

    const slotW = plotW / n;
    const barW = Math.max(4, Math.min(28, slotW * 0.56));
    const state = chartStates[canvasId] || { hoverIdx: -1 };
    const hoverIdx = state.hoverIdx;

    // Vertical hover highlight band
    if (hoverIdx >= 0 && hoverIdx < n) {
      ctx.fillStyle = document.documentElement.getAttribute("data-theme") === "dark"
        ? "rgba(255,255,255,0.06)"
        : "rgba(0,0,0,0.045)";
      ctx.beginPath();
      ctx.roundRect(pad.left + hoverIdx * slotW + 1, pad.top, Math.max(4, slotW - 2), plotH, 8);
      ctx.fill();
    }

    // Draw Rounded Apple Bars
    if (chartMode === "combo" || chartMode === "bars") {
      items.forEach((it, i) => {
        const val = Math.max(0, it.barVal || 0);
        if (val <= 0) return;
        const bh = Math.max(3, (val / maxBar) * plotH);
        const x = pad.left + i * slotW + (slotW - barW) / 2;
        const y = pad.top + plotH - bh;
        const rad = Math.min(7, barW / 2, bh / 2);

        const grad = ctx.createLinearGradient(0, y, 0, pad.top + plotH);
        grad.addColorStop(0, it.barColor || config.barColor);
        grad.addColorStop(1, config.barColorSoft);
        ctx.fillStyle = grad;
        ctx.globalAlpha = (hoverIdx === -1 || hoverIdx === i) ? 1 : 0.45;
        ctx.beginPath();
        ctx.roundRect(x, y, barW, bh, [rad, rad, 2, 2]);
        ctx.fill();
        ctx.globalAlpha = 1;
      });
    }

    // Draw Smooth Apple S-Curve passing EXACTLY through every data point (dot never floats!)
    if (chartMode === "combo" || chartMode === "line") {
      const pts = items.map((it, i) => ({
        x: pad.left + i * slotW + slotW / 2,
        y: pad.top + plotH - (Math.max(0, it.lineVal || 0) / maxLine) * plotH,
        val: it.lineVal || 0,
      }));

      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) {
        const prev = pts[i - 1];
        const curr = pts[i];
        const cx = (prev.x + curr.x) / 2;
        ctx.bezierCurveTo(cx, prev.y, cx, curr.y, curr.x, curr.y);
      }

      ctx.strokeStyle = config.lineColor;
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.stroke();

      if (chartMode === "line") {
        ctx.lineTo(pts[pts.length - 1].x, pad.top + plotH);
        ctx.lineTo(pts[0].x, pad.top + plotH);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
        grad.addColorStop(0, config.lineFill);
        grad.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = grad;
        ctx.fill();
      }

      // Draw crisp point dots EXACTLY on curve vertices
      pts.forEach((pt, i) => {
        if (pt.val > 0 || i === hoverIdx) {
          ctx.beginPath();
          ctx.arc(pt.x, pt.y, i === hoverIdx ? 5.5 : 3.5, 0, Math.PI * 2);
          ctx.fillStyle = config.lineColor;
          ctx.fill();
          ctx.lineWidth = 2;
          ctx.strokeStyle = getCssVar("--surface") || "#fff";
          ctx.stroke();
        }
      });
    }

    // X-axis Labels (thin out cleanly on narrow screens / many buckets)
    ctx.fillStyle = labelCol;
    ctx.textAlign = "center";
    const stepX = isNarrow
      ? (n <= 8 ? 2 : (n <= 14 ? 3 : (n <= 24 ? 6 : 7)))
      : (n <= 8 ? 1 : (n <= 14 ? 2 : (n <= 24 ? 3 : 4)));
    items.forEach((it, i) => {
      if (i % stepX === 0 || i === n - 1) {
        ctx.fillText(it.label, pad.left + i * slotW + slotW / 2, h - 10);
      }
    });

    // Save geometry for hover hit-testing
    chartStates[canvasId] = { hoverIdx, pad, slotW, n, items, config };

    // Update tooltip
    if (hoverIdx >= 0 && hoverIdx < n && tooltip) {
      const it = items[hoverIdx];
      tooltip.innerHTML = config.buildTooltip(it);
      tooltip.classList.remove("hidden");
      const anchorX = pad.left + hoverIdx * slotW + slotW / 2;
      const tipW = tooltip.offsetWidth || 170;
      const leftPx = Math.max(8, Math.min(w - tipW - 8, anchorX - tipW / 2));
      tooltip.style.left = `${leftPx}px`;
      tooltip.style.top = `10px`;
    } else if (tooltip) {
      tooltip.classList.add("hidden");
    }
  }

  function bindChartHover(canvasId, tooltipId) {
    const canvas = $(canvasId);
    if (!canvas) return;
    canvas.addEventListener("mousemove", (e) => {
      const st = chartStates[canvasId];
      if (!st || !st.n) return;
      const rect = canvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const idx = Math.floor((x - st.pad.left) / st.slotW);
      const next = (idx >= 0 && idx < st.n) ? idx : -1;
      if (next !== st.hoverIdx) {
        st.hoverIdx = next;
        drawComboChart(canvasId, tooltipId, st.config);
      }
    });
    canvas.addEventListener("mouseleave", () => {
      const st = chartStates[canvasId];
      if (!st) return;
      if (st.hoverIdx !== -1) {
        st.hoverIdx = -1;
        drawComboChart(canvasId, tooltipId, st.config);
      }
    });
  }

  bindChartHover("energyComboChart", "energyTooltip");
  bindChartHover("appsComboChart", "appsTooltip");

  /* Render Energy Section */
  function renderEnergy(data) {
    const en = data.energy;
    const sum = en.summary;
    const cur = data.currency || "₪";

    $("enTotalWh").textContent = `${fmt(sum.total_ac_wh, 2)} Wh`;
    $("enTotalKwh").textContent = `${fmt(sum.total_ac_kwh, 5)} kWh`;
    $("enTotalCost").textContent = `${fmt(sum.total_cost, 3)} ${cur}`;
    $("enChargeWh").textContent = `شحن البطارية: ${fmt(sum.total_charge_wh, 2)} Wh`;
    $("enAvgW").textContent = `${fmt(sum.avg_w, 1)} W`;
    $("enPeakW").textContent = `أعلى ذروة: ${fmt(sum.peak_w, 1)} W`;
    $("enAcTime").textContent = formatMinutes(sum.ac_minutes);
    $("enDcWh").textContent = `طاقة الجهاز DC: ${fmt(sum.total_dc_wh, 2)} Wh`;

    const rangeTitle = currentRange === "daily"
      ? "توزيع الطاقة خلال اليوم (كل ساعة)"
      : currentRange === "weekly"
        ? "استهلاك الطاقة خلال آخر 7 أيام"
        : "استهلاك الطاقة خلال آخر 30 يوماً";
    $("enChartTitle").textContent = rangeTitle;

    // Component share bar
    $("shareCpuSeg").style.width = `${sum.cpu_share_pct}%`;
    $("shareGpuSeg").style.width = `${sum.gpu_share_pct}%`;
    $("shareRestSeg").style.width = `${sum.rest_share_pct}%`;
    $("shareCpuPct").textContent = `${fmt(sum.cpu_share_pct, 1)}%`;
    $("shareGpuPct").textContent = `${fmt(sum.gpu_share_pct, 1)}%`;
    $("shareRestPct").textContent = `${fmt(sum.rest_share_pct, 1)}%`;
    $("shareCpuW").textContent = `متوسط ${fmt(sum.avg_cpu_w, 1)} W`;
    $("shareGpuW").textContent = `متوسط ${fmt(sum.avg_gpu_w, 1)} W`;
    $("shareRestW").textContent = `متوسط ${fmt(sum.avg_rest_w, 1)} W`;

    // Table (show only active buckets, newest first!)
    const tbody = $("energyTableBody");
    const activeRows = en.series.filter((b) => b.has_data).slice().reverse();
    if (activeRows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="9" class="empty-cell">لا توجد بيانات مسجلة لهذه الفترة بعد.</td></tr>';
    } else {
      tbody.innerHTML = activeRows
        .map(
          (b) => `
          <tr>
            <td><strong>${escapeHtml(b.label)}</strong></td>
            <td>${fmt(b.ac_wh, 2)} Wh</td>
            <td>${fmt(b.dc_wh, 2)} Wh</td>
            <td>${fmt(b.avg_cpu_w, 1)} W</td>
            <td>${fmt(b.avg_gpu_w, 1)} W</td>
            <td>${fmt(Math.max(b.avg_wall_w, b.avg_dc_w), 1)} W</td>
            <td>${fmt(b.peak_w, 1)} W</td>
            <td>${formatMinutes(b.ac_minutes)}</td>
            <td><strong>${fmt(b.cost, 4)} ${cur}</strong></td>
          </tr>`
        )
        .join("");
    }
  }

  /* Render Apps Section */
  function renderAppsAnalytics(data) {
    const ap = data.apps;
    const sum = ap.summary;

    $("apFreedMb").textContent = formatMb(sum.total_freed_mb);
    $("apTopApp").textContent = `الأكثر: ${sum.top_app_label} (${formatMb(sum.top_app_mb)})`;
    $("apProcsKilled").textContent = sum.total_procs_killed;
    $("apCleanups").textContent = `${sum.total_cleanups} عملية تنظيف`;
    $("apAvgSavedW").textContent = sum.avg_saved_w !== null
      ? `${sum.avg_saved_w > 0 ? "−" : "+"}${fmt(Math.abs(sum.avg_saved_w), 1)} W`
      : "—";
    $("apTrackedCount").textContent = ap.runtime_breakdown.length;

    $("apChartTitle").textContent = currentRange === "daily"
      ? "الذاكرة المحرّرة والعمليات المغلقة اليوم (كل ساعة)"
      : currentRange === "weekly"
        ? "تحليل تنظيف البرامج خلال آخر 7 أيام"
        : "تحليل تنظيف البرامج خلال آخر 30 يوماً";

    // Top Cleaned Apps
    const topEl = $("topCleanedList");
    if (!ap.top_cleaned || ap.top_cleaned.length === 0) {
      topEl.innerHTML = '<div class="empty-cell">لا توجد بيانات إغلاق في هذه الفترة بعد.</div>';
    } else {
      const maxMb = Math.max(1, ...ap.top_cleaned.map((x) => x.freed_mb));
      topEl.innerHTML = ap.top_cleaned
        .map((x) => {
          const pct = Math.max(4, (x.freed_mb / maxMb) * 100).toFixed(1);
          const wTag = x.avg_saved_w !== null
            ? ` · <span class="${x.avg_saved_w > 0 ? "delta-good" : "delta-neutral"}">${x.avg_saved_w > 0 ? "وفر " + fmt(x.avg_saved_w, 1) + " W" : fmt(Math.abs(x.avg_saved_w), 1) + " W"}</span>`
            : "";
          return `
            <div class="rank-row">
              <div class="rank-top">
                <span class="rank-name">${escapeHtml(x.label)}</span>
                <span class="rank-val"><strong>${formatMb(x.freed_mb)}</strong> · ${x.procs_killed} عملية${wTag}</span>
              </div>
              <div class="track"><div class="fill fill-green" style="width:${pct}%"></div></div>
            </div>`;
        })
        .join("");
    }

    // Runtime Breakdown (Open vs Background)
    const runEl = $("runtimeList");
    if (!ap.runtime_breakdown || ap.runtime_breakdown.length === 0) {
      runEl.innerHTML = '<div class="empty-cell">جاري جمع بيانات زمن التشغيل...</div>';
    } else {
      const maxMin = Math.max(0.5, ...ap.runtime_breakdown.map((x) => x.total_min));
      runEl.innerHTML = ap.runtime_breakdown
        .map((x) => {
          const openW = ((x.open_min / maxMin) * 100).toFixed(1);
          const bgW = ((x.bg_min / maxMin) * 100).toFixed(1);
          return `
            <div class="rank-row">
              <div class="rank-top">
                <span class="rank-name">${escapeHtml(x.label)}</span>
                <span class="rank-val"><span class="dot-txt-green">مفتوح ${fmt(x.open_min, 1)} د</span> · <span class="dot-txt-yellow">خلفية ${fmt(x.bg_min, 1)} د</span> · <bdi>${formatMb(x.peak_mb)}</bdi></span>
              </div>
              <div class="dual-track">
                <div class="dual-open" style="width:${openW}%"></div>
                <div class="dual-bg" style="width:${bgW}%"></div>
              </div>
            </div>`;
        })
        .join("");
    }

    // Before vs After Table
    const tbody = $("impactTableBody");
    if (!ap.impact_events || ap.impact_events.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">لا توجد عمليات إغلاق مسجلة بعد.</td></tr>';
    } else {
      tbody.innerHTML = ap.impact_events
        .map((ev) => {
          const ramDelta = (ev.ram_before_pct !== null && ev.ram_after_pct !== null)
            ? `<bdi>${fmt(ev.ram_before_pct, 1)}% ← ${fmt(ev.ram_after_pct, 1)}%</bdi>`
            : "—";
          const pwrDelta = (ev.power_before_w !== null && ev.power_after_w !== null)
            ? `<bdi>${fmt(ev.power_before_w, 1)} W ← ${fmt(ev.power_after_w, 1)} W</bdi>`
            : "—";
          let diffHtml = "—";
          if (ev.saved_w !== null && ev.saved_w !== undefined) {
            if (ev.saved_w > 0.2) diffHtml = `<span class="delta-badge delta-good">−${fmt(ev.saved_w, 1)} W وفّر</span>`;
            else if (ev.saved_w < -0.2) diffHtml = `<span class="delta-badge delta-neutral">+${fmt(Math.abs(ev.saved_w), 1)} W</span>`;
            else diffHtml = `<span class="delta-badge delta-neutral">مستقر</span>`;
          }
          return `
            <tr>
              <td><bdi>${escapeHtml(ev.time)}</bdi></td>
              <td><strong>${escapeHtml(ev.label)}</strong></td>
              <td>${ev.killed}</td>
              <td><strong>${formatMb(ev.freed_mb)}</strong></td>
              <td>${ramDelta}</td>
              <td>${pwrDelta}</td>
              <td>${diffHtml}</td>
              <td>${escapeHtml(ev.reason || "—")}</td>
            </tr>`;
        })
        .join("");
    }
  }

  function renderCharts() {
    if (!latestData) return;
    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    const blue = getCssVar("--blue") || "#0071e3";
    const green = getCssVar("--green-bright") || "#34c759";
    const orange = getCssVar("--orange") || "#ff9500";
    const indigo = getCssVar("--indigo") || "#5856d6";
    const cur = latestData.currency || "₪";

    if (currentSection === "energy") {
      const items = latestData.energy.series.map((b) => ({
        label: b.label,
        barVal: b.ac_wh > 0 ? b.ac_wh : b.dc_wh,
        lineVal: Math.max(b.avg_wall_w, b.avg_dc_w),
        raw: b,
      }));
      drawComboChart("energyComboChart", "energyTooltip", {
        items,
        barColor: blue,
        barColorSoft: isDark ? "rgba(10,132,255,0.28)" : "rgba(0,113,227,0.24)",
        lineColor: orange,
        lineFill: isDark ? "rgba(255,159,10,0.22)" : "rgba(255,149,0,0.16)",
        minBarMax: 5,
        minLineMax: 20,
        formatBarAxis: (v) => `${Math.round(v)}Wh`,
        formatLineAxis: (v) => `${Math.round(v)}W`,
        buildTooltip: (it) => {
          const b = it.raw;
          return `
            <div class="tt-title">${escapeHtml(b.label)}</div>
            <div class="tt-row"><span>سحب الحائط:</span><strong>${fmt(b.ac_wh, 2)} Wh</strong></div>
            <div class="tt-row"><span>استهلاك الجهاز:</span><strong>${fmt(b.dc_wh, 2)} Wh</strong></div>
            <div class="tt-row"><span>متوسط الواط:</span><strong>${fmt(Math.max(b.avg_wall_w, b.avg_dc_w), 1)} W</strong></div>
            <div class="tt-row"><span>أعلى ذروة:</span><strong>${fmt(b.peak_w, 1)} W</strong></div>
            <div class="tt-row"><span>التكلفة:</span><strong>${fmt(b.cost, 4)} ${cur}</strong></div>`;
        },
      });
    } else {
      const items = latestData.apps.series.map((b) => ({
        label: b.label,
        barVal: b.freed_mb,
        lineVal: b.procs_killed,
        raw: b,
      }));
      drawComboChart("appsComboChart", "appsTooltip", {
        items,
        barColor: green,
        barColorSoft: isDark ? "rgba(48,209,88,0.28)" : "rgba(52,199,89,0.24)",
        lineColor: indigo,
        lineFill: isDark ? "rgba(94,92,230,0.24)" : "rgba(88,86,214,0.16)",
        minBarMax: 100,
        minLineMax: 4,
        formatBarAxis: (v) => v >= 1024 ? `${(v / 1024).toFixed(1)}G` : `${Math.round(v)}M`,
        formatLineAxis: (v) => `${Math.round(v)}`,
        buildTooltip: (it) => {
          const b = it.raw;
          return `
            <div class="tt-title">${escapeHtml(b.label)}</div>
            <div class="tt-row"><span>الذاكرة المحرّرة:</span><strong>${formatMb(b.freed_mb)}</strong></div>
            <div class="tt-row"><span>العمليات المغلقة:</span><strong>${b.procs_killed}</strong></div>
            <div class="tt-row"><span>مرات التنظيف:</span><strong>${b.cleanups}</strong></div>`;
        },
      });
    }
  }

  async function fetchAnalytics() {
    try {
      const res = await fetch(`/api/analytics?range=${encodeURIComponent(currentRange)}`, { cache: "no-store" });
      if (!res.ok) return;
      latestData = await res.json();
      renderEnergy(latestData);
      renderAppsAnalytics(latestData);
      renderCharts();
    } catch (_) {}
  }

  // Controls
  document.querySelectorAll("#rangeSeg .chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#rangeSeg .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentRange = btn.dataset.range || "daily";
      fetchAnalytics();
    });
  });

  document.querySelectorAll("#sectionSeg .chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#sectionSeg .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      currentSection = btn.dataset.section || "energy";
      $("energySection").classList.toggle("hidden", currentSection !== "energy");
      $("appsSectionPane").classList.toggle("hidden", currentSection !== "apps");
      renderCharts();
    });
  });

  document.querySelectorAll("#chartModeSeg .chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#chartModeSeg .chip").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      chartMode = btn.dataset.mode || "combo";
      renderCharts();
    });
  });

  $("refreshAnalyticsBtn").addEventListener("click", fetchAnalytics);
  window.addEventListener("resize", renderCharts);

  // Boot
  fetchLiveHeader();
  fetchAnalytics();
  setInterval(fetchLiveHeader, 2000);
  setInterval(fetchAnalytics, 10000);
})();
