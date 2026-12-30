const state = {
  config: {
    location: { name: "San Francisco", timezone: "America/Los_Angeles" },
    workday: { start: "09:00", end: "17:00", weekdays: [1, 2, 3, 4, 5] },
  },
  nodeKillTimer: null,
  nodeKillStartedAt: 0,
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

// Sparklines: each usage bar keeps a rolling history and draws it as a faint
// strip-chart trace over the track (newest sample pinned to the right edge).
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
  ctx.strokeStyle = "#e9eef3";
  ctx.lineWidth = dpr;
  ctx.stroke();
}

// Annunciator: every monitored signal owns a fixed cell in the panel. Cells
// stay dark while healthy and backlight amber (attention) or red (fault).
// Each poller writes its signals into state.alerts, then re-renders; the
// signature check skips DOM rebuilds (and animation restarts) when nothing
// actually changed.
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
      status.textContent = `QUIET HOURS ${state.quietHoursRange}`.trim();
      status.className = "annunciator-status quiet";
    } else if (active === 0) {
      status.textContent = "ALL SYSTEMS NOMINAL";
      status.className = "annunciator-status nominal";
    } else {
      status.textContent = `${active} ACTIVE ALARM${active === 1 ? "" : "S"}`;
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

// Power heat: the bar's label text warms white → amber → red with a growing
// glow as package draw approaches the silicon's power limit.
function setPowerHeat(selector, watts, limitW) {
  const label = document.querySelector(selector);
  if (!label) return;
  const draw = Number(watts);
  const limit = Number(limitW);
  const ratio = Number.isFinite(draw) && Number.isFinite(limit) && limit > 0
    ? Math.max(0, Math.min(1, draw / limit))
    : 0;
  if (ratio < 0.25) {
    label.style.color = "";
    label.style.textShadow = "";
    return;
  }
  const t = (ratio - 0.25) / 0.75;
  const WHITE = [232, 238, 243];
  const AMBER = [255, 176, 31];
  const RED = [255, 69, 69];
  const mix = (c1, c2, f) =>
    `rgb(${c1.map((v, i) => Math.round(v + (c2[i] - v) * f)).join(", ")})`;
  const color = t < 0.55 ? mix(WHITE, AMBER, t / 0.55) : mix(AMBER, RED, (t - 0.55) / 0.45);
  const glowPx = Math.round(t * 14);
  label.style.color = color;
  label.style.textShadow =
    glowPx > 2
      ? `0 0 ${glowPx}px ${color}, 0 0 ${glowPx * 2}px rgba(255, 96, 40, ${(0.5 * t).toFixed(2)})`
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
  const hourMinute = formatTimePart(now, { hour: "2-digit", minute: "2-digit", hour12: true });
  const [time, period] = hourMinute.split(" ");

  setText("clock-main", time);
  setText("clock-seconds", formatTimePart(now, { second: "2-digit" }).padStart(2, "0"));
  setText("clock-period", period || "");

  setText("clock-weekday", formatTimePart(now, { weekday: "short" }));
  setText("clock-date", formatTimePart(now, { month: "short", day: "numeric" }));

  // UTC update
  const utcFormatted = now.toLocaleString("en-US", { timeZone: "UTC", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) + " UTC";
  setText("clock-utc", utcFormatted);

  updateCountdown(now);
}

function updateCountdown(now) {
  const workday = state.config.workday;
  const today = now.getDay();
  const start = dateAtClockTime(now, workday.start);
  const end = dateAtClockTime(now, workday.end);
  const isWorkday = workday.weekdays.includes(today);
  const isDuringWorkday = isWorkday && now >= start && now <= end;
  const remaining = isDuringWorkday ? ((end - now) / (end - start)) * 100 : now > end ? 0 : 100;
  const countTime = $("count-time");

  document.querySelectorAll("#week-strip span").forEach((span, index) => {
    span.classList.toggle("active", index + 1 === today);
  });

  const progress = $("work-progress");
  if (progress) {
    progress.style.width = `${Math.max(0, Math.min(100, remaining))}%`;
  }

  if (isDuringWorkday) {
    setText("count-label", "End of day");
    setText("count-time", formatDuration(end - now));
    if (countTime) countTime.classList.remove("done");
  } else {
    const nextStart = nextWorkStart(now, workday);
    setText("count-label", "Next work block");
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
      aqiEl.textContent = aqi == null ? "AQI --" : `AQI ${aqi}`;
      const band =
        aqi == null ? "" : aqi <= 50 ? "good" : aqi <= 100 ? "moderate" : aqi <= 150 ? "usg" : "unhealthy";
      aqiEl.className = `clock-aqi ${band}`.trim();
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

    setGauge(".sys-bar.cpu", cpu);
    setGauge(".sys-bar.gpu", gpu ?? 0);
    setGauge(".sys-bar.vram", vram ?? 0);
    setGauge(".sys-bar.ram", ram);

    pushSpark(".sys-bar.cpu", cpu);
    pushSpark(".sys-bar.gpu", gpu ?? 0);
    pushSpark(".sys-bar.vram", vram ?? 0);
    pushSpark(".sys-bar.ram", ram);

    setTemp(".sys-bar.cpu", system.cpuTempC);
    setTemp(".sys-bar.gpu", system.gpuTempC);

    setPowerHeat(".sys-bar.cpu .sys-bar-label", system.cpuPowerW, system.cpuPowerLimitW);
    setPowerHeat(".sys-bar.gpu .sys-bar-label", system.gpuPowerW, system.gpuPowerLimitW);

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
      const nvme = system.nvmeTempC == null ? "--" : Math.round(system.nvmeTempC);
      nvmeDetail.innerHTML = `<span class="sys-readout-key">NVME</span> ${nvme} °C`;
    }
    setText("cpu-detail", system.cpuTempC == null ? "-- °C" : `${Math.round(system.cpuTempC)} °C`);
    // Indoor temp rides the system poll: the board's "CPU Socket" thermistor
    // actually reads case-ambient air, i.e. the room.
    setText(
      "clock-temp-indoor",
      system.ambientTempC == null ? "--" : Math.round((system.ambientTempC * 9) / 5 + 32)
    );
    // Blackwell (RTX 5090) dropped the hot spot sensor. The core throttles at
    // 90 °C (nvidia-smi reports it as T.Limit headroom reaching 0°) and the
    // GDDR7 memory junction tolerates roughly 100 °C, so each sensor gets its
    // own thresholds instead of the old shared GA102 hot-spot ones.
    const gpuCoreC = system.gpuTempC ?? 0;
    const gpuMemC = system.gpuMemJunctionC ?? 0;
    const gpuCrit = gpuCoreC >= 88 || gpuMemC >= 100;
    const gpuWarn = gpuCoreC >= 84 || gpuMemC >= 95;
    const worstGpuC = Math.max(gpuCoreC, gpuMemC);
    const gpuDetail = $("gpu-detail");
    if (gpuDetail) {
      // Fixed core / mem junction layout so the line never changes shape,
      // only digits.
      const fmt = (v) => (v == null ? "--" : Math.round(v));
      const hasAny = system.gpuTempC != null || system.gpuMemJunctionC != null;
      gpuDetail.textContent = hasAny
        ? `${fmt(system.gpuTempC)} / ${fmt(system.gpuMemJunctionC)}`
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
    const devText = killableNodeCount !== totalNodeCount ? ` | Dev ${killableNodeCount}` : "";
    setText("node-detail", `Node: ${totalNodeCount} procs / ${totalNodeMemory} GB${devText}`);
    const devButton = $("kill-dev-button");
    if (devButton && !devButton.classList.contains("busy")) {
      devButton.disabled = killableNodeCount === 0;
    }
  } catch {
    setText("cpu-detail", "Offline");
  }
}

// DGX Sparks: the tile builds one section per host from the /api/spark
// payload, so adding another Spark is a config.json edit, not an HTML one.
// Selector strings stay per-host because pushSpark keys its history on them.
const sparkSel = (host, bar) => `.spark-host[data-host="${CSS.escape(host)}"] .sys-bar.${bar}`;

// The GB10's ACPI critical trip (hard shutdown) is 104 °C and the GPU reports
// no slowdown limit of its own, so alarm with ~10° of headroom: amber is
// "look at this", red is "it's about to throttle or trip".
const SPARK_TEMP_AMBER = 85;
const SPARK_TEMP_RED = 95;

// nvidia-smi on the GB10 reports the GPU rail only (no limit, no module or
// system power — those sensors don't exist on this SoC). Under real load the
// rail tops out right around 100 W, so that's the bar's full-scale mark.
// For reference: the whole GB10 SoC is a 140 W TDP part, and 240 W is the
// wall-power spec for the entire box — neither is measurable from the OS.
const SPARK_GPU_POWER_MAX_W = 100;

function sparkLabel(host) {
  return host.charAt(0).toUpperCase() + host.slice(1);
}

function sparkHostSection(host) {
  const container = $("spark-hosts");
  if (!container) return null;
  let section = container.querySelector(`.spark-host[data-host="${CSS.escape(host)}"]`);
  if (section) return section;

  section = document.createElement("section");
  section.className = "spark-host";
  section.dataset.host = host;
  section.innerHTML = `
    <div class="spark-host-header">
      <span class="spark-host-name"></span>
      <span class="spark-host-status">--</span>
    </div>
    <div class="sys-bars">
      <article class="sys-bar spark-cpu" style="--value: 0; --temp: 0">
        <div class="sys-bar-label">CPU</div>
        <div class="sys-bar-tracks">
          <div class="sys-bar-track"><div class="sys-bar-fill"></div></div>
          <div class="sys-bar-temp-track"></div>
        </div>
        <div class="sys-bar-value"><span class="spark-cpu-value">--</span><small>%</small></div>
        <div class="sys-bar-detail spark-cpu-detail">-- °C</div>
      </article>
      <article class="sys-bar spark-gpu" style="--value: 0; --temp: 0">
        <div class="sys-bar-label">GPU</div>
        <div class="sys-bar-tracks">
          <div class="sys-bar-track"><div class="sys-bar-fill"></div></div>
          <div class="sys-bar-temp-track"></div>
        </div>
        <div class="sys-bar-value"><span class="spark-gpu-value">--</span><small>%</small></div>
        <div class="sys-bar-detail spark-gpu-detail">-- °C</div>
      </article>
      <article class="sys-bar spark-mem" style="--value: 0">
        <div class="sys-bar-label">VRAM</div>
        <div class="sys-bar-track"><div class="sys-bar-fill"></div></div>
        <div class="sys-bar-value"><span class="spark-mem-value">--</span><small>%</small></div>
        <div class="sys-bar-detail spark-mem-detail">-- GB</div>
      </article>
      <article class="sys-bar spark-pwr" style="--value: 0">
        <div class="sys-bar-label">PWR</div>
        <div class="sys-bar-track"><div class="sys-bar-fill"></div></div>
        <div class="sys-bar-value"><span class="spark-pwr-value">--</span><small>W</small></div>
        <div class="sys-bar-detail spark-pwr-detail">/ ${SPARK_GPU_POWER_MAX_W} W</div>
      </article>
    </div>`;
  section.querySelector(".spark-host-name").textContent = host.toUpperCase();
  container.appendChild(section);
  return section;
}

function setSparkText(section, selector, value) {
  const el = section.querySelector(selector);
  if (el) el.textContent = value;
}

function setSparkHostOffline(section, host) {
  section.classList.add("offline");
  const status = section.querySelector(".spark-host-status");
  if (status) {
    status.textContent = "OFFLINE";
    status.classList.remove("busy");
  }
  state.alerts.set(`spark:${host}`, {
    label: sparkLabel(host),
    level: "amber",
    detail: "offline",
    order: 32,
  });
  setSparkText(section, ".spark-cpu-value", "--");
  setSparkText(section, ".spark-gpu-value", "--");
  setSparkText(section, ".spark-mem-value", "--");
  setSparkText(section, ".spark-pwr-value", "--");
  setSparkText(section, ".spark-cpu-detail", "-- °C");
  setSparkText(section, ".spark-gpu-detail", "-- °C");
  setSparkText(section, ".spark-mem-detail", "-- GB");
  section.querySelectorAll(".spark-cpu-detail, .spark-gpu-detail").forEach((el) => {
    el.classList.remove("warn", "crit");
  });
  setGauge(sparkSel(host, "spark-cpu"), 0);
  setTemp(sparkSel(host, "spark-cpu"), 0);
  setGauge(sparkSel(host, "spark-gpu"), 0);
  setTemp(sparkSel(host, "spark-gpu"), 0);
  setGauge(sparkSel(host, "spark-mem"), 0);
  setGauge(sparkSel(host, "spark-pwr"), 0);
}

async function updateSpark() {
  const container = $("spark-hosts");
  if (!container) return;
  try {
    const data = await fetchJson("/api/spark");
    state.alerts.delete("spark");
    const hosts = data.hosts || [];
    hosts.forEach((spark) => {
      const host = spark.host || "spark";
      const section = sparkHostSection(host);
      if (!section) return;
      if (!spark.ok) {
        setSparkHostOffline(section, host);
        return;
      }

      section.classList.remove("offline");
      const status = section.querySelector(".spark-host-status");
      if (status) {
        status.textContent = spark.stale ? "BUSY" : "ONLINE";
        status.classList.toggle("busy", Boolean(spark.stale));
      }
      const cpuTempC = spark.cpuTempC ?? 0;
      const gpuTempC = spark.gpuTempC ?? 0;
      const worstTempC = Math.max(cpuTempC, gpuTempC);
      const tempLevel =
        worstTempC >= SPARK_TEMP_RED ? "red" : worstTempC >= SPARK_TEMP_AMBER ? "amber" : "off";
      state.alerts.set(`spark:${host}`, {
        label: sparkLabel(host),
        level: tempLevel,
        detail:
          tempLevel === "off"
            ? ""
            : `${cpuTempC >= gpuTempC ? "cpu" : "gpu"} ${Math.round(worstTempC)}°`,
        order: 32,
      });

      const cpu = spark.cpuPercent == null ? null : Math.round(toPercent(spark.cpuPercent));
      const gpu = Math.round(toPercent(spark.gpuPercent));
      const mem = Math.round(toPercent(spark.memPercent));
      setGauge(sparkSel(host, "spark-cpu"), cpu ?? 0);
      setTemp(sparkSel(host, "spark-cpu"), spark.cpuTempC);
      setGauge(sparkSel(host, "spark-gpu"), gpu);
      setTemp(sparkSel(host, "spark-gpu"), spark.gpuTempC);
      setGauge(sparkSel(host, "spark-mem"), mem);
      const pwrW = spark.gpuPowerW;
      const pwrPct =
        pwrW == null ? 0 : Math.round(toPercent((pwrW / SPARK_GPU_POWER_MAX_W) * 100));
      setGauge(sparkSel(host, "spark-pwr"), pwrPct);
      pushSpark(sparkSel(host, "spark-cpu"), cpu ?? 0);
      pushSpark(sparkSel(host, "spark-gpu"), gpu);
      pushSpark(sparkSel(host, "spark-mem"), mem);
      pushSpark(sparkSel(host, "spark-pwr"), pwrPct);
      setSparkText(section, ".spark-cpu-value", cpu ?? "--");
      setSparkText(section, ".spark-gpu-value", gpu);
      setSparkText(section, ".spark-mem-value", mem);
      setSparkText(section, ".spark-pwr-value", pwrW == null ? "--" : Math.round(pwrW));
      setSparkText(
        section,
        ".spark-cpu-detail",
        spark.cpuTempC == null ? "-- °C" : `${Math.round(spark.cpuTempC)} °C`
      );
      setSparkText(
        section,
        ".spark-gpu-detail",
        spark.gpuTempC == null ? "-- °C" : `${Math.round(spark.gpuTempC)} °C`
      );
      [
        [".spark-cpu-detail", cpuTempC],
        [".spark-gpu-detail", gpuTempC],
      ].forEach(([selector, tempC]) => {
        const el = section.querySelector(selector);
        if (!el) return;
        el.classList.toggle("crit", tempC >= SPARK_TEMP_RED);
        el.classList.toggle("warn", tempC >= SPARK_TEMP_AMBER && tempC < SPARK_TEMP_RED);
      });
      setSparkText(
        section,
        ".spark-mem-detail",
        `${spark.memUsedGb ?? "--"} / ${spark.memTotalGb ?? "--"} GB`
      );
    });
    // Prune hosts that left the payload (config change + server restart on a
    // long-lived window) so retired Sparks don't linger as frozen sections or
    // stuck annunciator alarms — mirrors the deploy:* pruning in the dev feed.
    const liveHosts = new Set(hosts.map((spark) => spark.host || "spark"));
    [...state.alerts.keys()]
      .filter((key) => key.startsWith("spark:") && !liveHosts.has(key.slice("spark:".length)))
      .forEach((key) => state.alerts.delete(key));
    container.querySelectorAll(".spark-host").forEach((section) => {
      if (!liveHosts.has(section.dataset.host)) section.remove();
    });
    renderAnnunciator();
  } catch {
    // Server feed dead: flag every section already built, or a generic cell
    // when the very first fetch fails and the tile is still empty.
    const sections = container.querySelectorAll(".spark-host");
    if (sections.length) {
      sections.forEach((section) => setSparkHostOffline(section, section.dataset.host));
    } else {
      state.alerts.set("spark", { label: "DGX Spark", level: "amber", detail: "no feed", order: 32 });
    }
    renderAnnunciator();
  }
}

function clearHeadnode(status, detail) {
  $("headnode-section").classList.add("offline");
  setText("headnode-status", status);
  setText("headnode-hardware", "Homelab head node");
  setText("headnode-uptime", "UP --");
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
      setText("headnode-status", "ONLINE");
      setText("headnode-hardware", `Head node · ${data.cpuThreads} threads`);
      const hours = Math.floor(data.uptimeSeconds / 3600);
      setText("headnode-uptime", `UP ${Math.floor(hours / 24)}d ${hours % 24}h`);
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
      const hot = data.cpuTempC >= 90;
      const full = data.diskPercent >= 90 || data.memPercent >= 90;
      state.alerts.set("headnode", {
        label, order: 33,
        level: data.cpuTempC >= 100 || data.diskPercent >= 97 || data.memPercent >= 97 ? "red" : hot || full ? "amber" : "off",
        detail: hot ? `CPU ${Math.round(data.cpuTempC)} °C` : data.diskPercent >= 90 ? "disk nearly full" : full ? "RAM nearly full" : "",
      });
    }
  } catch {
    clearHeadnode("OFFLINE", "Monitor unavailable · retrying");
    state.alerts.set("headnode", { label: $("headnode-name").textContent, level: "amber", detail: "no feed", order: 33 });
  }
  renderAnnunciator();
}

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
  const buttons = [$("kill-dev-button")].filter(Boolean);
  if (!buttons.length) return;

  const arm = (button) => {
    if (button.disabled || state.nodeKillTimer) return;
    const holdMs = Number(button.dataset.holdMs || 1250);
    button.style.setProperty("--hold-ms", `${holdMs}ms`);
    state.nodeKillStartedAt = performance.now();
    button.classList.add("arming");
    setText("node-status", "Hold");
    state.nodeKillTimer = setTimeout(() => killNodeProcesses(button), holdMs);
  };

  const disarm = (button) => {
    if (!state.nodeKillTimer) return;
    const elapsed = performance.now() - state.nodeKillStartedAt;
    clearNodeKill(button);
    setText("node-status", elapsed > 180 ? "Cancelled" : "");
    if (elapsed > 180) {
      setTimeout(() => setText("node-status", ""), 900);
    }
  };

  buttons.forEach((button) => {
    button.style.setProperty("--hold-ms", `${button.dataset.holdMs || 1250}ms`);
    button.addEventListener("pointerdown", () => arm(button));
    button.addEventListener("pointerup", () => disarm(button));
    button.addEventListener("pointerleave", () => disarm(button));
    button.addEventListener("pointercancel", () => disarm(button));
  });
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
      badge.textContent = "failed";
      badge.className = "dev-badge alert";
    }
  } finally {
    // Give Sentry's search index a beat to catch up before re-polling,
    // otherwise the badge can flash the old unresolved count right back.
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

const DEPLOY_BAD = ["failed", "crashed", "error", "canceled"];
const DEPLOY_BUSY = ["building", "deploying", "initializing", "redeploying", "queued"];


async function updateDevCorner() {
  try {
    const data = await fetchJson("/api/dev");
    state.quietHours = Boolean(data.quietHours);
    state.quietHoursRange = data.quietHoursRange || "";

    // GitHub KPI on the clock tile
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

    // Sentry badge + resolve button in the annunciator header
    const sentry = data.sentry || {};
    const sentryBadge = $("sentry-badge");
    if (sentryBadge) {
      if (data.quietHours) {
        sentryBadge.textContent = "sleeping";
        sentryBadge.className = "dev-badge sleeping";
      } else if (sentry.ok) {
        const count = sentry.count ?? 0;
        sentryBadge.textContent = `${count} unresolved`;
        sentryBadge.className = "dev-badge " + (count > 0 ? "alert" : "clean");
      } else {
        sentryBadge.textContent = "error";
        sentryBadge.className = "dev-badge alert";
      }
    }

    const resolveButton = $("sentry-resolve-button");
    if (resolveButton && !resolveButton.classList.contains("busy")) {
      resolveButton.disabled = !(sentry.ok && (sentry.count ?? 0) > 0 && !data.quietHours);
    }

    // Deploy cells: one fixed window per Railway project, one for Vercel.
    // A dead feed gets an amber cell instead of vanishing; missing
    // credentials just mean that platform isn't monitored.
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

    // Sentry cell
    if (sentry.ok) {
      const count = sentry.count ?? 0;
      state.alerts.set("sentry", {
        label: "Sentry",
        level: count > 0 ? "red" : "off",
        detail: count > 0 ? `${count} unresolved` : "",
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
      sentryBadge.textContent = "offline";
      sentryBadge.className = "dev-badge alert";
    }
  }
}


async function init() {
  try {
    state.config = await fetchJson("/api/config");
  } catch {
    // Defaults above keep the screen usable if config loading fails.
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
