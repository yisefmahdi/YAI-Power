(() => {
  const $ = (id) => document.getElementById(id);

  let currentSettings = {
    price_per_kwh: 0.65,
    currency: "₪",
    currency_name: "شيكل",
    charger_efficiency: 0.86,
    auto_calibrate: true,
    manual_base_w: 10.5,
    count_only_ac: true,
    auto_open_on_charge: true,
  };
  let lastSnapshot = null;
  let historyPoints = [];
  let settingsInitialized = false;

  const fmt = (n, d = 2) => {
    const num = Number(n);
    return Number.isFinite(num) ? num.toFixed(d) : "0";
  };

  function getCssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  /* Theme (Apple Light / True Dark) */
  function applyTheme(theme) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("power_ui_theme", next);
    $("themeIconSun").classList.toggle("hidden", next === "dark");
    $("themeIconMoon").classList.toggle("hidden", next !== "dark");
    drawChart();
  }

  applyTheme(localStorage.getItem("power_ui_theme") || "light");

  $("themeToggleBtn").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "dark" ? "light" : "dark");
  });

  function formatDuration(totalSec) {
    const s = Math.max(0, Math.floor(totalSec || 0));
    const h = String(Math.floor(s / 3600)).padStart(2, "0");
    const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
    const sec = String(s % 60).padStart(2, "0");
    return `${h}:${m}:${sec}`;
  }

  function formatShortDuration(totalSec) {
    const s = Math.max(0, Math.floor(totalSec || 0));
    if (s < 60) return `${s} ث`;
    const mins = Math.floor(s / 60);
    if (mins < 60) return `${mins} د`;
    const h = Math.floor(mins / 60);
    const m = mins % 60;
    return `${h} س ${m} د`;
  }

  function formatDateTime(iso) {
    if (!iso) return "-";
    return iso.replace("T", " ").slice(0, 16);
  }

  function updateCalculator() {
    const w = Math.max(0, parseFloat($("calcWatts").value) || 0);
    const h = Math.max(0, parseFloat($("calcHours").value) || 0);
    const d = Math.max(0, parseFloat($("calcDays").value) || 0);
    const price = Math.max(0, Number(currentSettings.price_per_kwh) || 0);
    const cur = currentSettings.currency || "₪";

    const perHour = (w / 1000) * price;
    const perDay = perHour * h;
    const perMonth = perDay * d;
    const perYear = perDay * 365;

    $("calcPerHour").textContent = `${fmt(perHour, 4)} ${cur}`;
    $("calcPerDay").textContent = `${fmt(perDay, 3)} ${cur}`;
    $("calcPerMonth").textContent = `${fmt(perMonth, 2)} ${cur}`;
    $("calcPerYear").textContent = `${fmt(perYear, 2)} ${cur}`;
  }

  function initSettingsForm(s) {
    $("priceInput").value = s.price_per_kwh;
    $("efficiencyInput").value = Math.round((s.charger_efficiency || 0.86) * 100);
    $("manualBaseInput").value = s.manual_base_w;
    $("autoCalToggle").checked = Boolean(s.auto_calibrate);
    $("countOnlyAcToggle").checked = Boolean(s.count_only_ac);
    $("autoOpenToggle").checked = s.auto_open_on_charge !== false;

    const sel = $("currencySelect");
    let matched = false;
    for (const opt of sel.options) {
      const [sym] = opt.value.split("|");
      if (sym === s.currency) {
        sel.value = opt.value;
        matched = true;
        break;
      }
    }
    if (!matched) {
      sel.value = "custom|مخصص";
      $("customCurrencyRow").classList.remove("hidden");
      $("customCurrencyInput").value = s.currency || "";
    } else {
      $("customCurrencyRow").classList.add("hidden");
    }
  }

  function renderSnapshot(snap) {
    if (!snap || !snap.power) return;
    lastSnapshot = snap;
    currentSettings = snap.settings || currentSettings;
    if (!settingsInitialized) {
      initSettingsForm(currentSettings);
      settingsInitialized = true;
    }

    const p = snap.power;
    const c = snap.cost;
    const sess = snap.session;
    const tot = snap.totals;
    const sys = snap.system;
    const batt = sys.battery || {};
    const cur = c.currency || "₪";

    // Keep subtitle clean ("إدارة الطاقة"); expose specs on hover tooltip
    const specs = sys.specs || {};
    const gpuLabel = p.gpu_name ? ` · ${p.gpu_name.replace("Laptop GPU", "").trim()}` : "";
    $("deviceSpecs").textContent = "إدارة الطاقة";
    $("deviceSpecs").title = `${specs.cpu_name || "Windows Laptop"}${gpuLabel}`;

    // Status pill
    const pill = $("powerStatusPill");
    const statusText = $("powerStatusText");
    pill.className = "status-pill";
    if (snap.power_mode === "charging") {
      pill.classList.add("status-charging");
      statusText.textContent = "يشحن الآن";
      $("modeExplanation").textContent =
        "يتم حساب السحب الفعلي من الحائط: (المعالج + كرت الشاشة + الشاشة واللوحة + شحن البطارية) ÷ كفاءة الشاحن.";
    } else if (snap.power_mode === "ac_full") {
      pill.classList.add("status-ac");
      statusText.textContent = "على الشاحن · ممتلئ";
      $("modeExplanation").textContent =
        "اللابتوب يعمل مباشرة من الشاحن بدون طاقة شحن إضافية للبطارية.";
    } else if (snap.power_mode === "battery") {
      pill.classList.add("status-battery");
      statusText.textContent = "على البطارية";
      $("modeExplanation").textContent = currentSettings.count_only_ac
        ? "سحب كهرباء الحائط الآن 0 واط. عند توصيل الشاحن سيُقاس استهلاك إعادة الشحن بدقة بدون تكرار."
        : "وضع احتساب البطارية مفعّل لتقدير تكلفة تعويض هذا الاستهلاك عند الشحن.";
    } else {
      statusText.textContent = "غير محدد";
      $("modeExplanation").textContent = "تعذر قراءة حالة الشاحن بدقة.";
    }

    // Battery Icon Fill
    const pctNum = batt.percent !== null && batt.percent !== undefined ? Math.max(0, Math.min(100, batt.percent)) : null;
    $("batteryPercent").textContent = pctNum !== null ? `${fmt(pctNum, 0)}%` : "--%";
    const bFill = $("batteryFill");
    bFill.style.width = `${pctNum !== null ? Math.max(6, pctNum) : 0}%`;
    bFill.className = "battery-fill";
    if (snap.power_mode === "charging") bFill.classList.add("is-charging");
    else if (pctNum !== null && pctNum <= 20) bFill.classList.add("is-low");

    // Hero live power (show actual live DC draw on battery instead of a blank 0.0!)
    const effFrac = (p.efficiency_pct || 86) / 100;
    const equivAcW = p.system_dc_w / effFrac;
    const equivHourly = (equivAcW / 1000) * (c.price_per_kwh || 0);
    if (snap.power_mode === "battery") {
      $("wallHeroLabel").textContent = "استهلاك الجهاز الحالي (على البطارية)";
      $("wallAcW").textContent = fmt(p.system_dc_w, 1);
      $("wallSourceBadge").textContent = "سحب الحائط: 0 W";
      $("sub1Label").textContent = "سحب الحائط";
      $("systemDcW").textContent = "0.0 W";
      $("sub2Label").textContent = "المستهلك من البطارية";
      $("chargeW").textContent = `${fmt(sess.dc_wh || 0, 2)} Wh`;
      $("sub3Label").textContent = "لو على الشاحن/ساعة";
      $("hourlyNow").textContent = `${fmt(equivHourly, 3)} ${cur}`;
    } else {
      $("wallHeroLabel").textContent = "السحب المباشر من الحائط";
      $("wallAcW").textContent = fmt(p.wall_ac_w, 1);
      $("wallSourceBadge").textContent = snap.ac_online ? `كفاءة ${fmt(p.efficiency_pct, 0)}%` : "على البطارية";
      $("sub1Label").textContent = "استهلاك الجهاز";
      $("systemDcW").textContent = `${fmt(p.system_dc_w, 1)} W`;
      $("sub2Label").textContent = "شحن البطارية";
      $("chargeW").textContent = `${fmt(p.charge_w, 1)} W`;
      $("sub3Label").textContent = "تكلفة الساعة";
      $("hourlyNow").textContent = `${fmt(c.hourly_now, 4)} ${cur}`;
    }

    // Session card
    $("sessionCost").textContent = fmt(sess.cost, 4);
    $("sessionCurrency").textContent = cur;
    $("sessionKwh").textContent = `${fmt(sess.ac_kwh, 5)} kWh`;
    $("sessionDuration").textContent = formatDuration(sess.ac_seconds);
    $("sessionAvgW").textContent = `${fmt(sess.avg_ac_w, 1)} W`;

    $("chargingSummaryNote").innerHTML =
      `شحن البطارية الفعلي: <strong>${fmt(sess.charge_wh || 0, 2)} Wh</strong> · مدة الشحن: <strong>${formatShortDuration(sess.charging_seconds || 0)}</strong> · ممتلئ على الشاحن: <strong>${formatShortDuration(sess.ac_full_seconds || 0)}</strong>`;

    const tb = $("trackingStateBadge");
    const toggleBtn = $("toggleTrackingBtn");
    if (snap.tracking_paused) {
      tb.textContent = "متوقف مؤقتاً";
      tb.className = "badge badge-paused";
      toggleBtn.textContent = "استئناف الحساب";
    } else {
      tb.textContent = "قيد الحساب";
      tb.className = "badge badge-green";
      toggleBtn.textContent = "إيقاف مؤقت";
    }

    // Totals strip
    $("todayCost").textContent = `${fmt(tot.today_cost, 3)} ${cur}`;
    $("todayKwh").textContent = `${fmt(tot.today_kwh, 4)} kWh · ${formatShortDuration(tot.today_seconds)}`;
    $("allTimeCost").textContent = `${fmt(tot.all_time_cost, 3)} ${cur}`;
    $("allTimeKwh").textContent = `${fmt(tot.all_time_kwh, 4)} kWh · ${formatShortDuration(tot.all_time_seconds)}`;
    $("dailyEst").textContent = `${fmt(c.daily_8h_est, 3)} ${cur}`;
    $("monthlyEst").textContent = `${fmt(c.monthly_8h_est, 2)} ${cur}`;
    $("peakWText").textContent = `أعلى سحب: ${fmt(sess.peak_ac_w, 1)} W`;

    // Breakdown meters
    const barMax = Math.max(40, p.wall_ac_w * 1.15, p.system_dc_w * 1.25);
    const pct = (w) => `${Math.min(100, Math.max(0, (w / barMax) * 100)).toFixed(1)}%`;

    $("cpuW").textContent = `${fmt(p.cpu_w, 1)} W`;
    $("cpuPct").textContent = `(${fmt(sys.cpu_pct, 0)}%)`;
    $("cpuSrcTag").textContent = p.cpu_source === "RAPL" ? "RAPL" : "تقديري";
    $("cpuBar").style.width = pct(p.cpu_w);

    $("gpuW").textContent = `${fmt(p.gpu_w, 1)} W`;
    if (p.gpu_source === "sleeping") {
      $("gpuPct").textContent = "(نائم)";
      $("gpuSrcTag").textContent = "نائم · 0 W";
    } else if (p.gpu_source === "nvidia-smi") {
      $("gpuPct").textContent = `(${fmt(p.gpu_util_pct, 0)}%)`;
      $("gpuSrcTag").textContent = "nvidia-smi";
    } else {
      $("gpuPct").textContent = "(مدمج)";
      $("gpuSrcTag").textContent = "غير متاح";
    }
    $("gpuBar").style.width = pct(p.gpu_w);

    $("restW").textContent = `${fmt(p.rest_w, 1)} W`;
    $("baseSrcTag").textContent = snap.ac_online
      ? snap.calibration.sample_count >= 3 && snap.calibration.auto_calibrate
        ? "معاير"
        : "افتراضي"
      : "مقاس";
    $("restBar").style.width = pct(p.rest_w);

    $("chargeBarW").textContent = `${fmt(p.charge_w, 1)} W`;
    $("chargeBar").style.width = pct(p.charge_w);

    $("lossW").textContent = `${fmt(p.adapter_loss_w, 1)} W`;
    $("effTag").textContent = `${fmt(p.efficiency_pct, 0)}%`;
    $("lossBar").style.width = pct(p.adapter_loss_w);

    // Calibration summary
    const cal = snap.calibration;
    if (!cal.auto_calibrate) {
      $("calibrationInfo").textContent = `معطّلة — يُستخدم ${fmt(cal.manual_base_w, 1)} W يدوياً`;
    } else if (cal.sample_count >= 3) {
      $("calibrationInfo").textContent = `تم تعلم استهلاك الشاشة واللوحة = ${fmt(cal.learned_base_w, 1)} W (${cal.sample_count} عينة)`;
    } else {
      $("calibrationInfo").textContent = `جمع عينات البطارية (${cal.sample_count}/3)`;
    }

    updateCalculator();
  }

  /* Smooth Apple-style Canvas Line Chart */
  function drawChart() {
    const canvas = $("powerChart");
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;

    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const w = rect.width;
    const h = rect.height;
    const pad = { top: 14, right: 12, bottom: 26, left: 46 };
    const plotW = w - pad.left - pad.right;
    const plotH = h - pad.top - pad.bottom;

    ctx.clearRect(0, 0, w, h);

    const gridCol = getCssVar("--chart-grid") || "rgba(60,60,67,0.1)";
    const labelCol = getCssVar("--chart-label") || "#86868b";
    const blueCol = getCssVar("--blue") || "#0071e3";
    const greenCol = getCssVar("--green-bright") || "#34c759";
    const orangeCol = getCssVar("--orange") || "#ff9500";

    if (historyPoints.length < 2) {
      ctx.fillStyle = labelCol;
      ctx.font = '13px -apple-system, "SF Pro Text", "Inter", "IBM Plex Sans Arabic", "Cairo", sans-serif';
      ctx.textAlign = "center";
      ctx.fillText("جاري تجميع قراءات الحساسات...", w / 2, h / 2);
      return;
    }

    let maxVal = 30;
    for (const pt of historyPoints) {
      maxVal = Math.max(maxVal, pt.wall_w || 0, pt.dc_w || 0, pt.charge_w || 0);
    }
    maxVal = Math.ceil(maxVal / 10) * 10;

    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.fillStyle = labelCol;
    ctx.font = '11px -apple-system, "SF Pro Text", "Inter", "IBM Plex Sans Arabic", "Cairo", sans-serif';
    ctx.textAlign = "right";

    const steps = 4;
    for (let i = 0; i <= steps; i++) {
      const val = (maxVal / steps) * i;
      const y = Math.round(pad.top + plotH - (val / maxVal) * plotH) + 0.5;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
      ctx.fillText(`${Math.round(val)}W`, pad.left - 8, y + 4);
    }

    const xOf = (idx) => pad.left + (idx / (historyPoints.length - 1)) * plotW;
    const yOf = (val) => pad.top + plotH - (Math.max(0, val) / maxVal) * plotH;

    function drawSeries(key, color, fillTopAlpha) {
      const pts = historyPoints.map((pt, i) => ({ x: xOf(i), y: yOf(pt[key] || 0) }));
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) {
        const prev = pts[i - 1];
        const curr = pts[i];
        const midX = (prev.x + curr.x) / 2;
        ctx.quadraticCurveTo(prev.x, prev.y, midX, (prev.y + curr.y) / 2);
      }
      const last = pts[pts.length - 1];
      ctx.lineTo(last.x, last.y);

      ctx.strokeStyle = color;
      ctx.lineWidth = 2.4;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.stroke();

      if (fillTopAlpha) {
        ctx.lineTo(last.x, pad.top + plotH);
        ctx.lineTo(pts[0].x, pad.top + plotH);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + plotH);
        grad.addColorStop(0, fillTopAlpha);
        grad.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = grad;
        ctx.fill();
      }
    }

    const isDark = document.documentElement.getAttribute("data-theme") === "dark";
    drawSeries("charge_w", orangeCol, null);
    drawSeries("dc_w", greenCol, isDark ? "rgba(48,209,88,0.16)" : "rgba(52,199,89,0.14)");
    drawSeries("wall_w", blueCol, isDark ? "rgba(10,132,255,0.22)" : "rgba(0,113,227,0.16)");

    ctx.fillStyle = labelCol;
    ctx.textAlign = "left";
    ctx.fillText(historyPoints[0].t, pad.left, h - 6);
    ctx.textAlign = "center";
    ctx.fillText(historyPoints[Math.floor(historyPoints.length / 2)].t, pad.left + plotW / 2, h - 6);
    ctx.textAlign = "right";
    ctx.fillText(historyPoints[historyPoints.length - 1].t, pad.left + plotW, h - 6);
  }

  function renderDaily(days) {
    const tbody = $("dailyBody");
    if (!tbody) return;
    if (!days || days.length === 0) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">سيظهر سجل كل يوم تلقائياً عند التوصيل بالشاحن.</td></tr>';
      return;
    }
    const maxWh = Math.max(0.01, ...days.map((d) => Number(d.wh) || 0));
    const now = new Date();
    const todayStr = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
    tbody.innerHTML = days
      .map((d) => {
        const pct = Math.min(100, Math.max(3, ((Number(d.wh) || 0) / maxWh) * 100)).toFixed(1);
        const label = d.date === todayStr ? `${d.date} · اليوم` : d.date;
        return `
        <tr>
          <td><strong>${label}</strong></td>
          <td>${formatShortDuration(d.seconds)}</td>
          <td>${fmt(d.charge_wh || 0, 2)} Wh</td>
          <td>${fmt(d.kwh, 5)} kWh</td>
          <td><strong>${fmt(d.cost, 4)} ${d.currency || "₪"}</strong></td>
          <td><div class="mini-track"><div class="fill" style="width:${pct}%"></div></div></td>
        </tr>`;
      })
      .join("");
  }

  async function fetchDaily() {
    try {
      const res = await fetch("/api/daily", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      renderDaily(data.days || []);
    } catch (_) {}
  }

  function renderSessions(sessions) {
    const tbody = $("sessionsBody");
    if (!sessions || sessions.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">لا توجد جلسات محفوظة بعد.</td></tr>';
      return;
    }
    tbody.innerHTML = sessions
      .map(
        (s) => `
        <tr>
          <td>${formatDateTime(s.started_at)}</td>
          <td>${formatShortDuration(s.ac_seconds)}</td>
          <td>${fmt(s.avg_ac_w, 1)} W</td>
          <td>${fmt(s.peak_ac_w, 1)} W</td>
          <td>${fmt(s.ac_kwh, 5)} kWh</td>
          <td><strong>${fmt(s.cost, 4)} ${s.currency || "₪"}</strong></td>
          <td>${(s.note || "—").replace(/[<>]/g, "")}</td>
          <td><button class="del-btn" data-id="${s.id}" title="حذف">✕</button></td>
        </tr>`
      )
      .join("");
  }

  async function fetchLive(withHistory = false) {
    try {
      const res = await fetch(withHistory ? "/api/live?history=1" : "/api/live", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (withHistory && Array.isArray(data.history)) {
        historyPoints = data.history;
      } else if (data.timestamp && data.power) {
        const prev = historyPoints[historyPoints.length - 1];
        if (!prev || prev.t !== data.timestamp) {
          historyPoints.push({
            t: data.timestamp,
            wall_w: data.power.wall_ac_w,
            dc_w: data.power.system_dc_w,
            charge_w: data.power.charge_w,
          });
          if (historyPoints.length > 180) historyPoints.shift();
        }
      }
      renderSnapshot(data);
      drawChart();
    } catch (_) {
      $("powerStatusText").textContent = "انقطع الاتصال";
    }
  }

  async function fetchSessions() {
    try {
      const res = await fetch("/api/sessions", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      renderSessions(data.sessions || []);
    } catch (_) {}
  }

  // Events
  $("currencySelect").addEventListener("change", () => {
    const val = $("currencySelect").value;
    $("customCurrencyRow").classList.toggle("hidden", !val.startsWith("custom|"));
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const selVal = $("currencySelect").value;
    let currency = "₪";
    let currency_name = "شيكل";
    if (selVal.startsWith("custom|")) {
      currency = ($("customCurrencyInput").value || "₪").trim();
      currency_name = currency;
    } else {
      [currency, currency_name] = selVal.split("|");
    }

    const payload = {
      price_per_kwh: parseFloat($("priceInput").value) || 0,
      currency,
      currency_name,
      charger_efficiency: parseFloat($("efficiencyInput").value) || 86,
      manual_base_w: parseFloat($("manualBaseInput").value) || 10.5,
      auto_calibrate: $("autoCalToggle").checked,
      count_only_ac: $("countOnlyAcToggle").checked,
      auto_open_on_charge: $("autoOpenToggle").checked,
    };

    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const out = await res.json();
      currentSettings = out.settings;
      const toast = $("settingsSavedMsg");
      toast.classList.add("show");
      setTimeout(() => toast.classList.remove("show"), 2200);
      fetchLive(false);
      fetchDaily();
    }
  });

  $("toggleTrackingBtn").addEventListener("click", async () => {
    await fetch("/api/tracking/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    fetchLive(false);
  });

  $("saveSessionBtn").addEventListener("click", () => {
    $("sessionNoteInput").value = "";
    $("saveModal").classList.remove("hidden");
  });

  $("cancelSaveBtn").addEventListener("click", () => {
    $("saveModal").classList.add("hidden");
  });

  $("confirmSaveBtn").addEventListener("click", async () => {
    const note = $("sessionNoteInput").value.trim();
    await fetch("/api/sessions/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ save: true, note }),
    });
    $("saveModal").classList.add("hidden");
    fetchLive(false);
    fetchSessions();
  });

  $("resetOnlyBtn").addEventListener("click", async () => {
    await fetch("/api/sessions/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ save: false }),
    });
    $("saveModal").classList.add("hidden");
    fetchLive(false);
  });

  $("resetCalBtn").addEventListener("click", async () => {
    await fetch("/api/calibration/reset", { method: "POST" });
    fetchLive(false);
  });

  $("sessionsBody").addEventListener("click", async (e) => {
    const btn = e.target.closest(".del-btn");
    if (!btn) return;
    const id = btn.dataset.id;
    await fetch(`/api/sessions/${id}`, { method: "DELETE" });
    fetchSessions();
  });

  // Segmented Calculator Presets
  const presetBtns = document.querySelectorAll(".preset-chips .chip");
  presetBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      presetBtns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      if (btn.dataset.w) {
        $("calcWatts").value = btn.dataset.w;
        updateCalculator();
      } else if (lastSnapshot && lastSnapshot.power) {
        const w = lastSnapshot.ac_online
          ? lastSnapshot.power.wall_ac_w
          : lastSnapshot.power.system_dc_w / ((lastSnapshot.power.efficiency_pct || 86) / 100);
        $("calcWatts").value = Math.max(1, Math.round(w));
        updateCalculator();
      }
    });
  });

  ["calcWatts", "calcHours", "calcDays"].forEach((id) => {
    $(id).addEventListener("input", updateCalculator);
  });

  window.addEventListener("resize", drawChart);

  // Boot
  fetchLive(true);
  fetchSessions();
  fetchDaily();
  setInterval(() => fetchLive(false), 1200);
  setInterval(() => fetchDaily(), 5000);
})();
