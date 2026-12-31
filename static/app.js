const state = {
  config: {
    location: { name: "San Francisco", timezone: "America/Los_Angeles" },
    workday: { start: "09:00", end: "17:00", weekdays: [1, 2, 3, 4, 5] },
  },
  nodeKillTimer: null,
  nodeKillStartedAt: 0,
  sentryResolveTimer: null,
  sentryResolveStartedAt: 0,
  sentryFeedbackUntil: 0,
  alerts: new Map(),
  annSignature: "",
  quietHours: false,
  quietHoursRange: "",
};

const $ = (id) => document.getElementById(id);

function setText(id, value) {
  const element = $(id);
  if (element) element.textContent = value;
}

function toPercent(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return 0;
  return Math.max(0, Math.min(100, number));
}

function setGauge(selector, value) {
  const gauge = document.querySelector(selector);
  if (gauge) gauge.style.setProperty("--value", toPercent(value).toString());
}

function setTemp(selector, tempC) {
  const bar = document.querySelector(selector);
  if (bar) bar.style.setProperty("--temp", toPercent(tempC).toString());
}

// Sparklines: each usage bar keeps a rolling history and draws a faint smooth
// trend trace across the track (newest sample pinned to the right edge).
const sparkHistory = new Map();
const SPARK_SAMPLES = 80;

function pushSpark(selector, value) {
  const track = document.querySelector(`${selector} .sys-bar-track`);
  if (!track) return;
  const history = sparkHistory.get(selector) ?? [];
  history.push(toPercent(value));
  if (history.length > SPARK_SAMPLES) history.shift();
  sparkHistory.set(selector, history);

  let canvas = track.querySelector(".sys-bar-sparkline");
  if (!canvas) {
    canvas = document.createElement("canvas");
    canvas.className = "sys-bar-sparkline";
    track.appendChild(canvas);
  }
  drawSparkline(canvas, history);
}

function drawSparkline(canvas, history) {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(rect.width * dpr));
  const h = Math.max(1, Math.round(rect.height * dpr));
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, w, h);
  if (history.length < 2) return;

  const pad = 1.5 * dpr;
  const stepX = w / (SPARK_SAMPLES - 1);
  const startX = w - (history.length - 1) * stepX;
  ctx.beginPath();
  history.forEach((v, i) => {
    const x = startX + i * stepX;
    const y = pad + (1 - v / 100) * (h - pad * 2);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = "#f8fafc";
  ctx.lineWidth = Math.max(1, dpr * 0.9);
  ctx.stroke();
}

// Annunciator: every monitored signal owns a fixed cell in the panel. Cells
// stay quiet while healthy and glow amber (attention) or red (fault).
function renderAnnunciator() {
  const grid = $("annunciator-grid");
  if (!grid) return;

  const cells = [...state.alerts.values()].sort(
    (a, b) => (a.order ?? 99) - (b.order ?? 99) || a.label.localeCompare(b.label)
  );
  const signature = JSON.stringify([cells, state.quietHours]);
  if (signature === state.annSignature) return;
  state.annSignature = signature;

  grid.innerHTML = "";
  cells.forEach((cell) => {
    const el = document.createElement("div");
    el.className = `ann-cell ${cell.level === "red" || cell.level === "amber" ? cell.level : "off"}`;
    const label = document.createElement("span");
    label.className = "ann-cell-label";
    label.textContent = cell.label;
    el.appendChild(label);
    const detail = document.createElement("span");
    detail.className = "ann-cell-detail";
    detail.textContent = cell.detail || "";
    el.appendChild(detail);
    grid.appendChild(el);
  });

  const active = cells.filter((c) => c.level === "red" || c.level === "amber").length;
  const status = $("annunciator-status");
  if (status) {
    if (state.quietHours) {
      status.textContent = `Quiet ${state.quietHoursRange}`.trim();
      status.className = "annunciator-status quiet";
    } else if (active === 0) {
      status.textContent = "All Clear";
      status.className = "annunciator-status nominal";
    } else {
      status.textContent = `${active} Alarm${active === 1 ? "" : "s"}`;
      status.className = "annunciator-status alert";
    }
  }
}

function deployCell(name, entries) {
  const bad = entries
    .filter((e) => DEPLOY_BAD.includes(String(e.status || "").toLowerCase()))
    .map((e) => e.name || "unknown");
  const busy = entries.filter((e) => DEPLOY_BUSY.includes(String(e.status || "").toLowerCase())).length;
  let level = "off";
  let detail = "";
  if (bad.length) {
    level = "red";
    detail = bad.slice(0, 2).join(", ") + (bad.length > 2 ? "…" : "") + " down";
  } else if (busy) {
    level = "amber";
    detail = `${busy} deploying`;
  }
  return { label: name, level, detail, order: 10 };
}

// Power heat: the bar's label text warms white -> amber -> red with a soft
// glow as package draw approaches the silicon's power limit.
function setPowerHeat(selector, watts, limitW) {
  const label = document.querySelector(selector);
  if (!label) return;
  const draw = Number(watts);
  const limit = Number(limitW);
  const ratio = Number.isFinite(draw) && Number.isFinite(limit) && limit > 0
    ? Math.max(0, Math.min(1, draw / limit))
    : 0;
  if (ratio < 0.45) {
    label.style.color = "";
    label.style.textShadow = "";
    return;
  }
  const t = (ratio - 0.45) / 0.55;
  const WHITE = [248, 250, 252];
  const AMBER = [251, 191, 36];
  const RED = [244, 63, 94];
  const mix = (c1, c2, f) =>
    `rgb(${c1.map((v, i) => Math.round(v + (c2[i] - v) * f)).join(", ")})`;
  const color = t < 0.55 ? mix(WHITE, AMBER, t / 0.55) : mix(AMBER, RED, (t - 0.55) / 0.45);
  const glowPx = Math.round(t * 12);
  label.style.color = color;
  label.style.textShadow =
    glowPx > 2
      ? `0 0 ${glowPx}px ${color}, 0 0 ${glowPx * 2}px rgba(244, 63, 94, ${(0.45 * t).toFixed(2)})`
      : "";
}

async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${url} returned ${response.status}`);
  return response.json();
}

async function postJson(url, options = {}) {
  const response = await fetch(url, { method: "POST", cache: "no-store", ...options });
  if (!response.ok) throw new Error(`${url} returned ${response.status}`);
  return response.json();
}

function formatTimePart(date, options) {
  return new Intl.DateTimeFormat("en-US", {
    timeZone: state.config.location.timezone,
    ...options,
  }).format(date);
}

function parseClockTime(value) {
  const [hour, minute] = value.split(":").map(Number);
  return { hour, minute };
}

function dateAtClockTime(base, value) {
  const { hour, minute } = parseClockTime(value);
  const date = new Date(base);
  date.setHours(hour, minute, 0, 0);
  return date;
}

function formatDuration(ms, includeDays = false) {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const days = Math.floor(totalSeconds / 86400);
  const hours = Math.floor((totalSeconds % 86400) / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const pad = (value) => String(value).padStart(2, "0");

  if (includeDays && days > 0) return `${days}d ${pad(hours)}:${pad(minutes)}`;
  return `${pad(hours + days * 24)}:${pad(minutes)}:${pad(seconds)}`;
}

function nextWorkStart(now, workday) {
  for (let offset = 0; offset < 10; offset += 1) {
    const candidate = new Date(now);
    candidate.setDate(now.getDate() + offset);
    const day = candidate.getDay();
    if (!workday.weekdays.includes(day)) continue;
    const start = dateAtClockTime(candidate, workday.start);
    if (start > now) return start;
  }
  return dateAtClockTime(now, workday.start);
}

function updateClock() {
  const now = new Date();
  const hourMinute = formatTimePart(now, { hour: "numeric", minute: "2-digit", hour12: true });
  const [time, period] = hourMinute.split(" ");

  setText("clock-main", time);
  setText("clock-seconds", formatTimePart(now, { second: "2-digit" }).padStart(2, "0"));
  setText("clock-period", period || "");

  setText("clock-weekday", formatTimePart(now, { weekday: "long" }));
  setText("clock-date", formatTimePart(now, { month: "short", day: "numeric" }));

  updateCountdown(now);
}

function updateCountdown(now) {
  const workday = state.config.workday;
  const today = now.getDay();
  const start = dateAtClockTime(now, workday.start);
  const end = dateAtClockTime(now, workday.end);
  const isWorkday = workday.weekdays.includes(today);
  const isDuringWorkday = isWorkday && now >= start && now <= end;
  const countTime = $("count-time");

  if (isDuringWorkday) {
    setText("count-time", formatDuration(end - now));
    if (countTime) countTime.classList.remove("done");
  } else {
    const nextStart = nextWorkStart(now, workday);
    setText("count-time", formatDuration(nextStart - now, true));
    if (countTime) countTime.classList.add("done");
  }
}

async function updateWeather() {
  try {
    const weather = await fetchJson("/api/weather");
    setText("clock-temp", weather.temperatureF ?? "--");
    const aqiEl = $("clock-aqi");
    if (aqiEl) {
      const aqi = weather.usAqi;
      if (aqi == null) {
        aqiEl.textContent = "AQI --";
        aqiEl.className = "clock-aqi";
      } else {
        const [band, label] =
          aqi <= 50 ? ["good", "Good"]
            : aqi <= 100 ? ["moderate", "Moderate"]
              : aqi <= 150 ? ["usg", "Sensitive"]
                : ["unhealthy", "Unhealthy"];
        aqiEl.textContent = `AQI ${aqi} · ${label}`;
        aqiEl.className = `clock-aqi ${band}`;
      }
    }
  } catch {
    setText("clock-temp", "--");
  }
}

function formatMbps(value) {
  if (value == null || !Number.isFinite(Number(value))) return "--";
  const v = Number(value);
  if (v >= 100) return String(Math.round(v));
  if (v >= 10) return v.toFixed(0);
  return v.toFixed(1);
}

async function updateSystem() {
  try {
    const system = await fetchJson("/api/system");
    const cpu = Math.round(toPercent(system.cpuPercent));
    const gpu = system.gpuPercent != null && Number.isFinite(Number(system.gpuPercent))
      ? Math.round(toPercent(system.gpuPercent))
      : null;
    const vram = system.gpuMemoryPercent != null && Number.isFinite(Number(system.gpuMemoryPercent))
      ? Math.round(toPercent(system.gpuMemoryPercent))
      : null;
    const ram = Math.round(toPercent(system.taskManagerPercent ?? system.memoryPercent));

    setGauge(".system-tile .sys-bar.cpu", cpu);
    setGauge(".system-tile .sys-bar.gpu", gpu ?? 0);
    setGauge(".system-tile .sys-bar.vram", vram ?? 0);
    setGauge(".system-tile .sys-bar.ram", ram);

    pushSpark(".system-tile .sys-bar.cpu", cpu);
    pushSpark(".system-tile .sys-bar.gpu", gpu ?? 0);
    pushSpark(".system-tile .sys-bar.vram", vram ?? 0);
    pushSpark(".system-tile .sys-bar.ram", ram);

    setTemp(".system-tile .sys-bar.cpu", system.cpuTempC);
    setTemp(".system-tile .sys-bar.gpu", system.gpuTempC);

    setPowerHeat(".system-tile .sys-bar.cpu .sys-bar-label", system.cpuPowerW, system.cpuPowerLimitW);
    setPowerHeat(".system-tile .sys-bar.gpu .sys-bar-label", system.gpuPowerW, system.gpuPowerLimitW);

    setText("cpu-value", cpu);
    setText("gpu-value", gpu ?? "--");
    setText("vram-value", vram ?? "--");
    setText("ram-value", ram);

    const netDetail = $("net-detail");
    if (netDetail) {
      const netText =
        system.netDownMbps == null
          ? "↓-- ↑-- Mbps"
          : `↓${formatMbps(system.netDownMbps)} ↑${formatMbps(system.netUpMbps)} Mbps`;
      netDetail.innerHTML = `<span class="sys-readout-key">NET</span> ${netText}`;
    }

    const nvmeDetail = $("nvme-detail");
    if (nvmeDetail) {
      const nvme = system.nvmeTempC == null ? null : Math.round(system.nvmeTempC);
      nvmeDetail.innerHTML = `<span class="sys-readout-key">NVME</span> ${nvme == null ? "--" : nvme} °C`;
      nvmeDetail.classList.toggle("crit", nvme != null && nvme >= 80);
      nvmeDetail.classList.toggle("warn", nvme != null && nvme >= 70 && nvme < 80);
    }

    setText("cpu-detail", system.cpuTempC == null ? "-- °C" : `${Math.round(system.cpuTempC)} °C`);
    setText(
      "clock-temp-indoor",
      system.ambientTempC == null ? "--" : Math.round((system.ambientTempC * 9) / 5 + 32)
    );

    // Blackwell (RTX 5090) core throttles at 90 C and GDDR7 junction at ~100 C.
    const gpuCoreC = system.gpuTempC ?? 0;
    const gpuMemC = system.gpuMemJunctionC ?? 0;
    const gpuCrit = gpuCoreC >= 88 || gpuMemC >= 100;
    const gpuWarn = gpuCoreC >= 84 || gpuMemC >= 95;
    const worstGpuC = Math.max(gpuCoreC, gpuMemC);
    const gpuDetail = $("gpu-detail");
    if (gpuDetail) {
      const fmt = (v) => (v == null ? "--" : Math.round(v));
      const hasAny = system.gpuTempC != null || system.gpuMemJunctionC != null;
      gpuDetail.textContent = hasAny
        ? `${fmt(system.gpuTempC)} / ${fmt(system.gpuMemJunctionC)} °C`
        : "No GPU feed";
      gpuDetail.classList.toggle("crit", gpuCrit);
      gpuDetail.classList.toggle("warn", gpuWarn && !gpuCrit);
    }

    state.alerts.set("gputemp", {
      label: "GPU Temp",
      level: gpuCrit ? "red" : gpuWarn ? "amber" : "off",
      detail: gpuWarn ? `peak ${Math.round(worstGpuC)}°` : "",
      order: 30,
    });
    state.alerts.set("sensors", {
      label: "Sensors",
      level: system.cpuTempC == null ? "amber" : "off",
      detail: system.cpuTempC == null ? "no temp feed" : "",
      order: 31,
    });
    renderAnnunciator();

    setText(
      "vram-detail",
      system.gpuMemoryUsedMb == null || system.gpuMemoryTotalMb == null
        ? "-- GB"
        : `${(system.gpuMemoryUsedMb / 1024).toFixed(1)} / ${(system.gpuMemoryTotalMb / 1024).toFixed(1)} GB`
    );
    setText("ram-detail", `${system.usedGb ?? "--"} GB`);

    const totalNodeCount = system.nodeProcesses ?? 0;
    const totalNodeMemory = system.nodeMemoryGb ?? 0;
    const killableNodeCount = system.killableNodeProcesses ?? totalNodeCount;
    const devText = killableNodeCount !== totalNodeCount ? ` · Dev ${killableNodeCount}` : "";
    setText("node-detail", `Node: ${totalNodeCount} procs · ${totalNodeMemory} GB${devText}`);
    const devButton = $("kill-dev-button");
    if (devButton && !devButton.classList.contains("busy")) {
      devButton.disabled = killableNodeCount === 0;
    }
  } catch {
    setText("cpu-detail", "Offline");
  }
}

// ==================== DGX SPARK RING ====================
// Progressive disclosure: nodes stay quiet when idle and glow + reveal
// dominant load, bar, thermals, and power when active, hot, or faulted.
const SPARK_TEMP_AMBER = 85;
const SPARK_TEMP_RED = 95;
const SPARK_ACTIVE_GPU = 35;
const SPARK_ACTIVE_CPU = 65;
const SPARK_ACTIVE_PWR_W = 40;

function sparkLabel(host) {
  return host.charAt(0).toUpperCase() + host.slice(1);
}

function sparkHostCard(host) {
  const container = $("spark-hosts");
  if (!container) return null;
  let card = container.querySelector(`.spark-host[data-host="${CSS.escape(host)}"]`);
  if (card) return card;

  card = document.createElement("article");
  card.className = "spark-host";
  card.dataset.host = host;
  card.innerHTML = `
    <div class="spark-host-header">
      <span class="spark-host-name"></span>
      <span class="spark-dot" aria-hidden="true"></span>
    </div>
    <div class="spark-calm-body">
      <span class="spark-calm-temp">-- °C</span>
      <span class="spark-calm-vram">-- VRAM</span>
    </div>
    <div class="spark-active-body">
      <div class="spark-big"><span class="spark-big-val">--</span><small class="spark-big-unit">% GPU</small></div>
      <div class="spark-mini-bar"><div class="spark-mini-fill"></div></div>
      <div class="spark-active-meta">
        <span class="spark-meta-left">-- °C</span>
        <span class="spark-meta-right">-- W</span>
      </div>
    </div>`;
  card.querySelector(".spark-host-name").textContent = sparkLabel(host);
  container.appendChild(card);
  return card;
}

function setSparkText(card, selector, value) {
  const el = card.querySelector(selector);
  if (el) el.textContent = value;
}

function setSparkHostOffline(card, host) {
  card.classList.remove("is-pinned", "is-hot", "is-crit");
  card.classList.add("offline");
  setSparkText(card, ".spark-calm-temp", "Offline");
  setSparkText(card, ".spark-calm-vram", "--");
  state.alerts.set(`spark:${host}`, {
    label: sparkLabel(host),
    level: "amber",
    detail: "offline",
    order: 32,
  });
}

function updateSparkSummary(summary) {
  const pill = $("spark-summary-pill");
  const text = $("spark-summary-text");
  const ring = $("spark-ring");
  const vramPool = $("spark-vram-pool");
  const peakTemp = $("spark-peak-temp");

  if (summary.total === 0) {
    if (pill) pill.className = "pill";
    if (text) text.textContent = "Unconfigured";
    if (ring) ring.dataset.ringState = "idle";
    if (vramPool) vramPool.textContent = "--";
    if (peakTemp) {
      peakTemp.textContent = "-- °C";
      peakTemp.className = "";
    }
    return;
  }

  const wattsText = summary.online > 0 ? ` · ${Math.round(summary.totalWatts)}W` : "";
  if (summary.critCount > 0) {
    if (pill) pill.className = "pill crit";
    if (text) text.textContent = `${summary.critCount} Crit${wattsText}`;
    if (ring) ring.dataset.ringState = "crit";
  } else if (summary.hotCount > 0) {
    if (pill) pill.className = "pill warn";
    if (text) text.textContent = `${summary.hotCount} Hot${wattsText}`;
    if (ring) ring.dataset.ringState = "hot";
  } else if (summary.offlineCount > 0) {
    if (pill) pill.className = "pill crit";
    if (text) text.textContent = `${summary.online}/${summary.total} Online`;
    if (ring) ring.dataset.ringState = "crit";
  } else if (summary.activeCount > 0) {
    if (pill) pill.className = "pill glow";
    if (text) text.textContent = `${summary.activeCount}/${summary.total} Active${wattsText}`;
    if (ring) ring.dataset.ringState = "active";
  } else {
    if (pill) pill.className = "pill ok";
    if (text) text.textContent = `${summary.online}/${summary.total} Idle${wattsText}`;
    if (ring) ring.dataset.ringState = "idle";
  }

  if (vramPool) {
    vramPool.textContent = summary.totalMemGb > 0
      ? `${Math.round(summary.usedMemGb)} / ${Math.round(summary.totalMemGb)} GB`
      : "--";
  }
  if (peakTemp) {
    if (summary.peakTempC == null) {
      peakTemp.textContent = "-- °C";
      peakTemp.className = "";
    } else {
      const peak = Math.round(summary.peakTempC);
      peakTemp.textContent = `${peak} °C`;
      peakTemp.className = peak >= SPARK_TEMP_RED ? "crit" : peak >= SPARK_TEMP_AMBER ? "warn" : "";
    }
  }
}

async function updateSpark() {
  const container = $("spark-hosts");
  const ring = $("spark-ring");
  const empty = $("spark-empty");
  if (!container) return;

  try {
    const data = await fetchJson("/api/spark");
    state.alerts.delete("spark");
    const hosts = data.hosts || [];

    if (ring) ring.dataset.count = String(hosts.length);
    if (empty) empty.hidden = hosts.length > 0;
    setText("spark-title", hosts.length === 4 ? "DGX Spark Ring" : "DGX Sparks");

    const summary = {
      total: hosts.length,
      online: 0,
      offlineCount: 0,
      activeCount: 0,
      hotCount: 0,
      critCount: 0,
      totalWatts: 0,
      usedMemGb: 0,
      totalMemGb: 0,
      peakTempC: null,
    };

    hosts.forEach((spark) => {
      const host = spark.host || "spark";
      const card = sparkHostCard(host);
      if (!card) return;
      if (!spark.ok) {
        summary.offlineCount += 1;
        setSparkHostOffline(card, host);
        return;
      }

      summary.online += 1;
      card.classList.remove("offline", "is-pinned", "is-hot", "is-crit");

      const cpu = spark.cpuPercent == null ? 0 : Math.round(toPercent(spark.cpuPercent));
      const gpu = Math.round(toPercent(spark.gpuPercent));
      const mem = Math.round(toPercent(spark.memPercent));
      const cpuTempC = spark.cpuTempC ?? null;
      const gpuTempC = spark.gpuTempC ?? null;
      const worstTempC = Math.max(cpuTempC ?? 0, gpuTempC ?? 0);
      const hasTemp = cpuTempC != null || gpuTempC != null;
      const pwrW = spark.gpuPowerW == null ? null : Number(spark.gpuPowerW);

      if (pwrW != null && Number.isFinite(pwrW)) summary.totalWatts += pwrW;
      if (spark.memUsedGb != null && spark.memTotalGb != null) {
        summary.usedMemGb += Number(spark.memUsedGb);
        summary.totalMemGb += Number(spark.memTotalGb);
      }
      if (hasTemp && (summary.peakTempC == null || worstTempC > summary.peakTempC)) {
        summary.peakTempC = worstTempC;
      }

      const isCrit = hasTemp && worstTempC >= SPARK_TEMP_RED;
      const isHot = !isCrit && hasTemp && worstTempC >= SPARK_TEMP_AMBER;
      const isPinned =
        !isCrit && !isHot && (
          gpu >= SPARK_ACTIVE_GPU
          || cpu >= SPARK_ACTIVE_CPU
          || (pwrW != null && pwrW >= SPARK_ACTIVE_PWR_W)
          || Boolean(spark.stale)
        );

      const tempLevel = isCrit ? "red" : isHot ? "amber" : "off";
      state.alerts.set(`spark:${host}`, {
        label: sparkLabel(host),
        level: tempLevel,
        detail:
          tempLevel === "off"
            ? ""
            : `${(cpuTempC ?? 0) >= (gpuTempC ?? 0) ? "cpu" : "gpu"} ${Math.round(worstTempC)}°`,
        order: 32,
      });

      // Calm state text (always kept fresh so transitions stay seamless)
      const displayTemp = gpuTempC ?? cpuTempC;
      setSparkText(card, ".spark-calm-temp", displayTemp == null ? "-- °C" : `${Math.round(displayTemp)} °C`);
      setSparkText(card, ".spark-calm-vram", spark.memPercent == null ? "-- VRAM" : `${mem}% VRAM`);

      const fill = card.querySelector(".spark-mini-fill");
      const wattsStr = pwrW == null ? "-- W" : `${Math.round(pwrW)} W`;

      if (isCrit || isHot) {
        if (isCrit) {
          summary.critCount += 1;
          card.classList.add("is-crit");
        } else {
          summary.hotCount += 1;
          card.classList.add("is-hot");
        }
        setSparkText(card, ".spark-big-val", String(Math.round(worstTempC)));
        setSparkText(card, ".spark-big-unit", isCrit ? "°C CRIT" : "°C HOT");
        if (fill) fill.style.width = `${toPercent(worstTempC)}%`;
        setSparkText(card, ".spark-meta-left", `${gpu}% GPU`);
        setSparkText(card, ".spark-meta-right", wattsStr);
      } else if (isPinned) {
        summary.activeCount += 1;
        card.classList.add("is-pinned");
        const cpuDominant = gpu < SPARK_ACTIVE_GPU && cpu >= SPARK_ACTIVE_CPU;
        const mainVal = cpuDominant ? cpu : gpu;
        setSparkText(card, ".spark-big-val", spark.stale && mainVal === 0 ? "BUSY" : String(mainVal));
        setSparkText(card, ".spark-big-unit", spark.stale && mainVal === 0 ? "" : cpuDominant ? "% CPU" : "% GPU");
        if (fill) fill.style.width = `${toPercent(spark.stale && mainVal === 0 ? 100 : mainVal)}%`;
        setSparkText(card, ".spark-meta-left", displayTemp == null ? "-- °C" : `${Math.round(displayTemp)} °C`);
        setSparkText(card, ".spark-meta-right", wattsStr);
      }
    });

    // Prune retired hosts
    const liveHosts = new Set(hosts.map((spark) => spark.host || "spark"));
    [...state.alerts.keys()]
      .filter((key) => key.startsWith("spark:") && !liveHosts.has(key.slice("spark:".length)))
      .forEach((key) => state.alerts.delete(key));
    container.querySelectorAll(".spark-host").forEach((card) => {
      if (!liveHosts.has(card.dataset.host)) card.remove();
    });

    updateSparkSummary(summary);
    renderAnnunciator();
  } catch {
    const cards = container.querySelectorAll(".spark-host");
    if (cards.length) {
      cards.forEach((card) => setSparkHostOffline(card, card.dataset.host));
      updateSparkSummary({
        total: cards.length, online: 0, offlineCount: cards.length,
        activeCount: 0, hotCount: 0, critCount: 0, totalWatts: 0, usedMemGb: 0, totalMemGb: 0, peakTempC: null,
      });
    } else {
      state.alerts.set("spark", { label: "DGX Spark", level: "amber", detail: "no feed", order: 32 });
      updateSparkSummary({
        total: 0, online: 0, offlineCount: 0, activeCount: 0, hotCount: 0, critCount: 0,
        totalWatts: 0, usedMemGb: 0, totalMemGb: 0, peakTempC: null,
      });
    }
    renderAnnunciator();
  }
}

// ==================== HEAD NODE ====================
function clearHeadnode(status, detail) {
  $("headnode-section").classList.add("offline");
  const pill = $("headnode-pill");
  if (pill) pill.className = status === "NOT CONFIGURED" ? "pill" : "pill warn";
  setText("headnode-status", status);
  setText("headnode-hardware", "");
  setText("headnode-uptime", "--");
  setText("headnode-net", "↓-- ↑-- Mbps");
  setText("headnode-updated", detail);
  for (const metric of ["cpu", "ram", "disk"]) {
    setText(`headnode-${metric}-value`, "--");
    setGauge(`.headnode-${metric}`, 0);
    sparkHistory.delete(`.headnode-${metric}`);
    document.querySelector(`.headnode-${metric} .sys-bar-sparkline`)?.remove();
  }
  setTemp(".headnode-cpu", 0);
  setText("headnode-cpu-detail", "-- °C");
  setText("headnode-ram-detail", "-- GiB");
  setText("headnode-disk-detail", "-- GiB free");
}

async function updateHeadnode() {
  try {
    const data = await fetchJson("/api/headnode");
    const label = data.host || "Head node";
    setText("headnode-name", label);
    if (!data.configured) {
      clearHeadnode("NOT CONFIGURED", "Set headnode.host in config.json");
      state.alerts.delete("headnode");
    } else if (!data.ok || !data.updatedAt || Date.now() - Date.parse(data.updatedAt) > (data.staleAfterSeconds ?? 60) * 1000) {
      const starting = data.error === "Starting up";
      clearHeadnode(starting ? "CONNECTING" : "OFFLINE", starting ? "Waiting for sample" : "SSH unavailable · retrying");
      state.alerts.set("headnode", { label, level: "amber", detail: starting ? "connecting" : "offline", order: 33 });
    } else {
      $("headnode-section").classList.remove("offline");
      const pill = $("headnode-pill");
      const hot = data.cpuTempC >= 90;
      const full = data.diskPercent >= 90 || data.memPercent >= 90;
      const crit = data.cpuTempC >= 100 || data.diskPercent >= 97 || data.memPercent >= 97;
      if (pill) pill.className = crit ? "pill crit" : hot || full ? "pill warn" : "pill ok";
      setText("headnode-status", "ONLINE");
      setText("headnode-hardware", data.cpuThreads ? ` · ${data.cpuThreads}t` : "");
      const hours = Math.floor(data.uptimeSeconds / 3600);
      setText("headnode-uptime", `${Math.floor(hours / 24)}d ${hours % 24}h`);

      for (const [metric, value] of [["cpu", data.cpuPercent], ["ram", data.memPercent], ["disk", data.diskPercent]]) {
        setText(`headnode-${metric}-value`, value == null ? "--" : Math.round(value));
        setGauge(`.headnode-${metric}`, value ?? 0);
        if (value != null) pushSpark(`.headnode-${metric}`, value);
      }

      setTemp(".headnode-cpu", data.cpuTempC);
      setText("headnode-cpu-detail", data.cpuTempC == null ? "-- °C" : `${Math.round(data.cpuTempC)} °C`);
      setText("headnode-ram-detail", `${data.memUsedGb} / ${data.memTotalGb} GiB`);
      setText("headnode-disk-detail", `${data.diskAvailableGb} GiB free`);
      setText("headnode-net", `↓${data.netDownMbps ?? "--"} ↑${data.netUpMbps ?? "--"} Mbps`);
      setText("headnode-updated", `Updated ${new Date(data.updatedAt).toLocaleTimeString([], { hour12: false })}`);

      state.alerts.set("headnode", {
        label,
        order: 33,
        level: crit ? "red" : hot || full ? "amber" : "off",
        detail: hot ? `CPU ${Math.round(data.cpuTempC)} °C` : data.diskPercent >= 90 ? "disk nearly full" : full ? "RAM nearly full" : "",
      });
    }
  } catch {
    clearHeadnode("OFFLINE", "Monitor unavailable · retrying");
    state.alerts.set("headnode", { label: $("headnode-name").textContent, level: "amber", detail: "no feed", order: 33 });
  }
  renderAnnunciator();
}

// ==================== HOLD-TO-CONFIRM ACTIONS ====================
function clearNodeKill(button) {
  if (state.nodeKillTimer) {
    clearTimeout(state.nodeKillTimer);
    state.nodeKillTimer = null;
  }
  button.classList.remove("arming");
  state.nodeKillStartedAt = 0;
}

async function killNodeProcesses(button) {
  clearNodeKill(button);
  button.classList.add("busy");
  button.disabled = true;
  const mode = button.dataset.killMode || "dev";
  setText("node-status", "Killing");

  try {
    const result = await postJson("/api/node/kill", {
      headers: { "Content-Type": "application/json", "X-Xeneon-Action": "kill-node" },
      body: JSON.stringify({ mode }),
    });
    const killed = result.killedProcesses ?? 0;
    setText("node-status", killed === 0 ? "None running" : `Killed ${killed}`);
    await updateSystem();
  } catch {
    setText("node-status", "Failed");
  } finally {
    setTimeout(() => {
      button.disabled = false;
      button.classList.remove("busy");
      setText("node-status", "");
    }, 2200);
  }
}

function initNodeKillButton() {
  const button = $("kill-dev-button");
  if (!button) return;

  const arm = () => {
    if (button.disabled || state.nodeKillTimer) return;
    const holdMs = Number(button.dataset.holdMs || 1250);
    button.style.setProperty("--hold-ms", `${holdMs}ms`);
    state.nodeKillStartedAt = performance.now();
    button.classList.add("arming");
    setText("node-status", "Hold");
    state.nodeKillTimer = setTimeout(() => killNodeProcesses(button), holdMs);
  };

  const disarm = () => {
    if (!state.nodeKillTimer) return;
    const elapsed = performance.now() - state.nodeKillStartedAt;
    clearNodeKill(button);
    setText("node-status", elapsed > 180 ? "Cancelled" : "");
    if (elapsed > 180) {
      setTimeout(() => setText("node-status", ""), 900);
    }
  };

  button.style.setProperty("--hold-ms", `${button.dataset.holdMs || 1250}ms`);
  button.addEventListener("pointerdown", arm);
  button.addEventListener("pointerup", disarm);
  button.addEventListener("pointerleave", disarm);
  button.addEventListener("pointercancel", disarm);
}

function clearSentryResolve(button) {
  if (state.sentryResolveTimer) {
    clearTimeout(state.sentryResolveTimer);
    state.sentryResolveTimer = null;
  }
  button.classList.remove("arming");
  state.sentryResolveStartedAt = 0;
}

async function resolveSentryIssues(button) {
  clearSentryResolve(button);
  button.classList.add("busy");
  button.disabled = true;
  const badge = $("sentry-badge");

  try {
    const result = await postJson("/api/sentry/resolve", {
      headers: { "Content-Type": "application/json", "X-Xeneon-Action": "resolve-sentry" },
      body: "{}",
    });
    if (badge) {
      state.sentryFeedbackUntil = Date.now() + 4500;
      badge.hidden = false;
      if (result.ok) {
        badge.textContent = `resolved ${result.resolved}`;
        badge.className = "dev-badge clean";
      } else {
        badge.textContent = "failed";
        badge.className = "dev-badge alert";
      }
    }
  } catch {
    if (badge) {
      state.sentryFeedbackUntil = Date.now() + 4500;
      badge.hidden = false;
      badge.textContent = "failed";
      badge.className = "dev-badge alert";
    }
  } finally {
    setTimeout(() => {
      button.classList.remove("busy");
      updateDevCorner();
    }, 2500);
  }
}

function initSentryResolveButton() {
  const button = $("sentry-resolve-button");
  if (!button) return;

  const arm = () => {
    if (button.disabled || state.sentryResolveTimer) return;
    const holdMs = Number(button.dataset.holdMs || 1250);
    button.style.setProperty("--hold-ms", `${holdMs}ms`);
    state.sentryResolveStartedAt = performance.now();
    button.classList.add("arming");
    state.sentryResolveTimer = setTimeout(() => resolveSentryIssues(button), holdMs);
  };

  const disarm = () => {
    if (!state.sentryResolveTimer) return;
    clearSentryResolve(button);
  };

  button.style.setProperty("--hold-ms", `${button.dataset.holdMs || 1250}ms`);
  button.addEventListener("pointerdown", arm);
  button.addEventListener("pointerup", disarm);
  button.addEventListener("pointerleave", disarm);
  button.addEventListener("pointercancel", disarm);
}

// ==================== DEV FEEDS & ANNUNCIATOR ====================
const DEPLOY_BAD = ["failed", "crashed", "error", "canceled"];
const DEPLOY_BUSY = ["building", "deploying", "initializing", "redeploying", "queued"];

async function updateDevCorner() {
  try {
    const data = await fetchJson("/api/dev");
    state.quietHours = Boolean(data.quietHours);
    state.quietHoursRange = data.quietHoursRange || "";

    const github = data.github || {};
    const githubCount = $("github-commits-count");
    if (githubCount) {
      if (data.quietHours) {
        githubCount.textContent = "Sleeping";
      } else if (github.ok) {
        githubCount.textContent = `${github.commits}`;
      } else {
        githubCount.textContent = github.error ? "Offline" : "--";
      }
    }

    const sentry = data.sentry || {};
    const sentryBadge = $("sentry-badge");
    if (sentryBadge && Date.now() >= state.sentryFeedbackUntil) {
      if (data.quietHours) {
        sentryBadge.hidden = true;
      } else if (sentry.ok) {
        // Count is shown directly inside the Sentry annunciator cell; keep header clean.
        sentryBadge.hidden = true;
      } else {
        sentryBadge.hidden = false;
        sentryBadge.textContent = "sentry err";
        sentryBadge.className = "dev-badge alert";
      }
    }

    const resolveButton = $("sentry-resolve-button");
    if (resolveButton && !resolveButton.classList.contains("busy")) {
      resolveButton.disabled = !(sentry.ok && (sentry.count ?? 0) > 0 && !data.quietHours);
    }

    [...state.alerts.keys()]
      .filter((key) => key.startsWith("deploy:"))
      .forEach((key) => state.alerts.delete(key));

    const railway = data.railway || {};
    if (railway.ok && railway.services?.length) {
      const byProject = new Map();
      railway.services.forEach((service) => {
        const key = service.project || "railway";
        if (!byProject.has(key)) byProject.set(key, []);
        byProject.get(key).push(service);
      });
      byProject.forEach((services, project) => {
        state.alerts.set(`deploy:${project}`, deployCell(project, services));
      });
    } else if (!data.quietHours && railway.error && !String(railway.error).includes("credentials missing")) {
      state.alerts.set("deploy:railway", { label: "Railway", level: "amber", detail: "feed error", order: 10 });
    }

    const vercel = data.vercel || {};
    if (vercel.ok && vercel.projects?.length) {
      state.alerts.set("deploy:vercel", deployCell("vercel", vercel.projects));
    } else if (!data.quietHours && vercel.error && !String(vercel.error).includes("credentials missing")) {
      state.alerts.set("deploy:vercel", { label: "Vercel", level: "amber", detail: "feed error", order: 10 });
    }

    if (sentry.ok) {
      const count = sentry.count ?? 0;
      state.alerts.set("sentry", {
        label: "Sentry",
        level: count > 0 ? "red" : "off",
        detail: count > 0 ? `${count} open` : "",
        order: 20,
      });
    } else {
      state.alerts.set("sentry", {
        label: "Sentry",
        level: data.quietHours ? "off" : "amber",
        detail: data.quietHours ? "" : "feed error",
        order: 20,
      });
    }

    renderAnnunciator();
  } catch {
    const githubCount = $("github-commits-count");
    if (githubCount) githubCount.textContent = "Offline";
    const sentryBadge = $("sentry-badge");
    if (sentryBadge) {
      sentryBadge.hidden = false;
      sentryBadge.textContent = "offline";
      sentryBadge.className = "dev-badge alert";
    }
  }
}

async function init() {
  try {
    state.config = await fetchJson("/api/config");
  } catch {
    // Defaults keep the screen usable if config loading fails.
  }

  updateClock();
  updateWeather();
  updateSystem();
  initNodeKillButton();
  initSentryResolveButton();
  updateDevCorner();
  updateSpark();
  updateHeadnode();

  setInterval(updateClock, 1000);
  setInterval(updateSystem, 1500);
  setInterval(updateSpark, 5000);
  setInterval(updateWeather, 10 * 60 * 1000);
  setInterval(updateDevCorner, 30 * 1000);
  setInterval(updateHeadnode, 5000);
}

init();
