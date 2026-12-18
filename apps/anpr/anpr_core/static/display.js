(function () {
  "use strict";

  const params = new URLSearchParams(window.location.search);
  const token = params.get("token") || "";
  const demoMode = params.get("demo") || "";
  const themeOverride = params.get("theme") || "";
  const motionOverride = params.get("motion") || "";
  let sceneHandle = null;

  let langStrings = null;
  let langKey = "en";
  let gateLabel = "MAIN GATE";

  function renderInsignia(slotEl, asset, alt, cls, placeholder) {
    if (!slotEl) return;
    if (asset && asset.url) {
      const devTag = asset.official ? "" : `<span class="dev-asset-tag">DEV ASSET</span>`;
      slotEl.innerHTML = `<div class="insignia-tile"><img class="insignia-img ${cls}" src="${asset.url}" alt="${alt}" />${devTag}</div>`;
    } else {
      slotEl.innerHTML = `<span class="logo-placeholder">${placeholder}</span>`;
    }
  }

  function applyBranding(b) {
    const activeTheme = themeOverride || b.theme || "default";
    document.documentElement.setAttribute("data-theme", activeTheme);
    document.documentElement.setAttribute("data-motion", b.motion || "full");
    langKey = b.bilingual_hi ? "hi" : "en";
    if (activeTheme === "iaf") {
      document.getElementById("brand-station").textContent = b.station_name || "AIR FORCE STATION SULUR";
      gateLabel = b.gate_name || "MAIN GATE";
      document.getElementById("brand-gate").textContent = gateLabel;
      const assets = b.assets || {};
      const crest = assets.iaf_crest || (b.logos && b.logos.iaf_crest ? { url: b.logos.iaf_crest, official: false, contains_motto: true } : null);
      const stCrest = assets.station_crest || (b.logos && b.logos.station_crest ? { url: b.logos.station_crest, official: false } : null);
      renderInsignia(document.getElementById("logo-left"), crest, "IAF Crest", "insignia-crest", "IAF CREST");
      renderInsignia(document.getElementById("logo-right"), stCrest, "Station Crest", "insignia-crest", "AFS SULUR CREST");

      const mottoEl = document.getElementById("brand-motto");
      const crestHasMotto = Boolean(crest && crest.url && crest.contains_motto);
      if (b.motto_enabled && b.motto_text && !crestHasMotto) {
        mottoEl.textContent = b.motto_text;
        mottoEl.classList.remove("hidden");
      } else {
        mottoEl.classList.add("hidden");
      }
      if (b.banner_text) {
        const ban = document.getElementById("custom-banner");
        ban.textContent = b.banner_text;
        ban.classList.remove("hidden");
      }
      if (b.idle_animation === "on") {
        document.getElementById("radar-sweep").classList.remove("hidden");
      }
      const chosenMotion = motionOverride || b.ui_motion || b.motion || "cinematic";
      if (chosenMotion !== "off" && chosenMotion !== "minimal") {
        const s = document.createElement("script");
        s.src = "/static/scene3d.js";
        s.async = true;
        s.onload = () => {
          if (window.AnprScene3D && !sceneHandle) {
            sceneHandle = window.AnprScene3D.mount({
              container: document.getElementById("idle-3d-layer"),
              mode: "idle",
              profile: chosenMotion,
              maxFps: b.max_3d_fps || 30,
              maxDpr: b.max_dpr || 1.5,
              fpsThreshold: b.fps_downgrade_threshold || 24,
            });
          }
        };
        document.head.appendChild(s);
      }
    }
  }

  fetch("/api/v1/branding").then(r => r.json()).then(applyBranding).catch(() => {});
  fetch("/static/strings.json").then(r => r.json()).then(s => { langStrings = s; }).catch(() => {});

  const liveLayout = document.getElementById("live-layout");
  const infoPane = document.getElementById("info-pane");
  const singleBox = document.getElementById("single-box");
  const multiBox = document.getElementById("multi-box");
  const idleOverlay = document.getElementById("idle-overlay");
  const liveVideo = document.getElementById("live-video");
  const dualVideoGrid = document.getElementById("dual-video-grid");
  const degradedBanner = document.getElementById("degraded-banner");
  const camPill = document.getElementById("cam-pill");
  const connPill = document.getElementById("conn-pill");
  const alertBanner = document.getElementById("alert-banner");
  const historyStrip = document.getElementById("history-strip");

  let holdTimer = null;
  let holdMs = 90000;
  let activeEvents = [];
  const pendingQueue = [];
  const history = [];
  let lastSeqId = "";
  let liveCameraMeta = [];

  function buildAuthQuery(extra) {
    const p = new URLSearchParams();
    if (token) p.set("token", token);
    if (extra) {
      for (const [k, v] of Object.entries(extra)) {
        if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
      }
    }
    const s = p.toString();
    return s ? `?${s}` : "";
  }

  // Always attach the 24/7 live MJPEG video stream (or multi-camera dual grid when 2+ cameras active)
  const authQ = buildAuthQuery();
  liveVideo.src = demoMode ? `/api/v1/video/snapshot.jpg${authQ}` : `/api/v1/video/stream${authQ}`;

  function renderCameraTiles(cams) {
    if (!dualVideoGrid || !Array.isArray(cams) || cams.length <= 1) {
      if (dualVideoGrid) dualVideoGrid.classList.add("hidden");
      if (liveVideo) liveVideo.classList.remove("hidden");
      return;
    }
    liveCameraMeta = cams;
    liveVideo.classList.add("hidden");
    dualVideoGrid.classList.remove("hidden");
    dualVideoGrid.innerHTML = "";
    const capEl = document.getElementById("video-caption");
    if (capEl) capEl.classList.add("hidden");

    for (const c of cams.slice(0, 4)) {
      const tile = document.createElement("div");
      tile.className = "cam-tile";
      const dir = String(c.direction || "AUTO").toUpperCase();
      const dirCls = dir === "IN" ? "dir-badge-in" : (dir === "OUT" ? "dir-badge-out" : "");
      const dirTxt = dir === "IN" ? "ENTRY (IN)" : (dir === "OUT" ? "EXIT (OUT)" : "AUTO");
      const srcUrl = demoMode ? `${c.snapshot_url}${authQ}` : `${c.stream_url}${authQ}`;
      const stateTxt = c.adaptive_state ? `${c.adaptive_state} (${Number(c.motion_pct || 0).toFixed(1)}%)` : "LIVE";
      tile.innerHTML = `
        <img class="cam-tile-img" src="${srcUrl}" alt="${c.label || c.camera_id}" />
        <div class="cam-tile-hdr">
          <span class="cam-tag ${dirCls}">${c.label || c.camera_id} &bull; ${dirTxt}</span>
          <span class="cam-tag" data-cam-state="${c.camera_id}">${stateTxt}</span>
        </div>
      `;
      dualVideoGrid.appendChild(tile);
    }
  }

  fetch(`/api/v1/cameras/live${authQ}`)
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (d && Array.isArray(d.cameras) && d.cameras.length > 1) {
        renderCameraTiles(d.cameras);
      }
    })
    .catch(() => {});

  function updateClocks() {
    const nowDate = new Date();
    const istTime = nowDate.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false });
    const istDate = nowDate.toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" }).toUpperCase();
    document.getElementById("clock").textContent = istTime;
    document.getElementById("idle-clock").textContent = istTime;
    const dEl = document.getElementById("date-ist");
    if (dEl) dEl.textContent = `${istDate} | IST`;
    const capEl = document.getElementById("video-caption");
    if (capEl) capEl.textContent = `CAM-01 | ${gateLabel} | ${istTime} IST`;
  }
  setInterval(updateClocks, 500);
  updateClocks();

  // Burn-in protection: subtle pixel shift every 60s
  let shiftIdx = 0;
  setInterval(() => {
    shiftIdx = (shiftIdx + 1) % 4;
    const offsets = [[0, 0], [3, 2], [-3, 2], [2, -3]];
    const [dx, dy] = offsets[shiftIdx];
    document.getElementById("burnin-root").style.transform = `translate(${dx}px, ${dy}px)`;
  }, 60000);

  function statusClass(status) {
    if (status === "allowed") return "badge-allowed";
    if (status === "warning") return "badge-warning";
    if (status === "blocked") return "badge-blocked";
    return "badge-unknown";
  }

  function statusLabel(ev) {
    if (ev.label) return ev.label;
    if (ev.list_status === "allowed") return "ALLOWED";
    if (ev.list_status === "warning") return "EXPIRING SOON";
    if (ev.list_status === "blocked") return "BLOCKED";
    if (ev.low_confidence) return "LOW CONFIDENCE";
    return "UNKNOWN / VISITOR";
  }

  function playAlertBeep() {
    try {
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const osc = ctx.createOscillator();
      osc.type = "square";
      osc.frequency.value = 880;
      osc.connect(ctx.destination);
      osc.start();
      setTimeout(() => { osc.stop(); ctx.close(); }, 180);
    } catch (_) {}
  }

  function renderHistory() {
    historyStrip.innerHTML = "";
    for (const item of history.slice(0, 10)) {
      const chip = document.createElement("div");
      chip.className = `hist-chip ${item.list_status || "unknown"}`;
      chip.textContent = `${item.display_plate || item.plate} (${item.ts_short})`;
      historyStrip.appendChild(chip);
    }
  }

  function showIdle() {
    holdTimer = null;
    if (pendingQueue.length > 0) {
      const nextEv = pendingQueue.shift();
      displayNow(nextEv);
      return;
    }
    activeEvents = [];
    liveLayout.className = "live-layout layout-idle";
    infoPane.classList.add("hidden");
    singleBox.classList.add("hidden");
    multiBox.classList.add("hidden");
    idleOverlay.classList.remove("hidden");
    const l3d = document.getElementById("idle-3d-layer");
    if (l3d) l3d.classList.remove("hidden");
    if (sceneHandle) sceneHandle.resume();
  }

  function renderSingle(ev) {
    if (sceneHandle) sceneHandle.pause();
    const l3d = document.getElementById("idle-3d-layer");
    if (l3d) l3d.classList.add("hidden");
    liveLayout.className = "live-layout layout-active";
    infoPane.classList.remove("hidden");
    multiBox.classList.add("hidden");
    singleBox.classList.remove("hidden");
    idleOverlay.classList.add("hidden");

    const badge = document.getElementById("single-status-badge");
    badge.className = `status-badge ${statusClass(ev.list_status)}`;
    badge.textContent = statusLabel(ev);

    if (ev.list_status === "blocked") {
      alertBanner.classList.remove("hidden");
      if (ev.beep_on_blocked !== false && !ev.presence_refresh) playAlertBeep();
    } else {
      alertBanner.classList.add("hidden");
    }

    document.getElementById("single-plate").textContent = ev.display_plate || ev.plate || "---";
    document.getElementById("single-time").textContent = ev.ts_short || "";
    const dirUpper = String(ev.direction || "ENTRY").toUpperCase();
    const dirLabel = dirUpper === "IN" ? "ENTRY (IN)" : (dirUpper === "OUT" ? "EXIT (OUT)" : dirUpper);
    document.getElementById("single-dir").textContent = `DIR: ${dirLabel}`;
    document.getElementById("single-lane").textContent = `CAM: ${ev.lane || ev.camera_id || "gate-01"}`;
    const txEl = document.getElementById("single-tx");
    if (txEl) {
      const md = ev.movement_decision || (ev.persisted === false ? "NOT SAVED (INVALID)" : "RECORDED");
      txEl.textContent = ev.presence_refresh || ev.backend_from_cache ? `TX: ${md} (CACHED)` : `TX: ${md}`;
    }
    document.getElementById("single-conf").textContent = `Conf: ${Math.round((ev.confidence || 0) * 100)}%`;
    document.getElementById("single-type").textContent = `Type: ${(ev.plate_type || "standard").toUpperCase()}`;

    const vdBox = document.getElementById("single-vehicle-details");
    const vdPermit = document.getElementById("vd-permit");
    const vi = ev.vehicle_info;
    if (vi && vi.found) {
      vdBox.classList.remove("hidden");
      const ownerLine = [vi.owner, vi.service_no ? `(${vi.service_no})` : "", vi.vehicle_pass_code].filter(Boolean).join(" ");
      const vehLine = [
        vi.vehicle_desc,
        vi.vehicle_category ? `[${vi.vehicle_category}]` : "",
        vi.station_permit_no ? `Permit: ${vi.station_permit_no}` : "",
        vi.permit_valid_until ? `Valid: ${vi.permit_valid_until}` : "",
      ].filter(Boolean).join(" • ");
      document.getElementById("vd-owner").textContent = ownerLine || "REGISTERED OWNER";
      document.getElementById("vd-vehicle").textContent = vehLine;
      if (vdPermit) {
        const extraParts = [
          vi.presence_state ? `Presence: ${vi.presence_state}` : "",
          vi.rc_number ? `RC: ${vi.rc_number}` : "",
          vi.insurance_provider || vi.insurance_policy_no
            ? `Ins: ${[vi.insurance_provider, vi.insurance_policy_no].filter(Boolean).join(" ")}`
            : "",
        ].filter(Boolean);
        vdPermit.textContent = extraParts.join(" • ");
      }
      const certsEl = document.getElementById("vd-certs");
      certsEl.innerHTML = (vi.certificates || []).map((c) => {
        const t = String(c.tier || "GREEN").toUpperCase();
        const cls = t === "RED" ? "cert-red" : ((t === "AMBER" || t === "YELLOW") ? "cert-yellow" : "cert-green");
        const days = c.days_remaining !== null && c.days_remaining !== undefined ? ` (${c.days_remaining}d)` : "";
        const docNo = c.document_number ? `${c.document_number} · ` : "";
        const exp = c.expiry_date ? `Exp: ${c.expiry_date}` : (c.is_exempt ? "EXEMPT (BA)" : "MISSING");
        return `<div class="cert-chip ${cls}"><span>${c.doc_kind}${days}</span><span class="cert-sub">${docNo}${exp}</span></div>`;
      }).join("");
    } else if (vi && vi.found === false) {
      vdBox.classList.remove("hidden");
      document.getElementById("vd-owner").textContent = vi.api_unavailable
        ? "SERVER UNREACHABLE — VERIFY MANUALLY AT GATE"
        : "UNREGISTERED / INVALID VEHICLE (Not saved in station DB)";
      document.getElementById("vd-vehicle").textContent = vi.primary_reason || "No active station vehicle permit found";
      if (vdPermit) vdPermit.textContent = "";
      document.getElementById("vd-certs").innerHTML = "";
    } else {
      vdBox.classList.add("hidden");
    }

    const cropEl = document.getElementById("single-crop");
    if (ev.crop_url) {
      cropEl.src = `${ev.crop_url}${authQ}`;
      cropEl.classList.remove("hidden");
    } else {
      cropEl.classList.add("hidden");
    }
  }

  function renderMulti(events) {
    if (sceneHandle) sceneHandle.pause();
    const l3d = document.getElementById("idle-3d-layer");
    if (l3d) l3d.classList.add("hidden");
    liveLayout.className = "live-layout layout-active";
    infoPane.classList.remove("hidden");
    singleBox.classList.add("hidden");
    multiBox.classList.remove("hidden");
    idleOverlay.classList.add("hidden");
    alertBanner.classList.add("hidden");

    const grid = document.getElementById("multi-grid");
    grid.innerHTML = "";
    for (const ev of events.slice(0, 4)) {
      const card = document.createElement("div");
      card.className = "multi-card";
      const vi = ev.vehicle_info;
      const subLine = (vi && vi.found)
        ? `<div class="meta-row"><span>${vi.owner || ""}</span><span>${vi.vehicle_desc || ""}</span><span>${vi.alert_tier || ""}</span></div>`
        : "";
      card.innerHTML = `
        <div class="status-badge ${statusClass(ev.list_status)}">${statusLabel(ev)}</div>
        <div class="multi-plate">${ev.display_plate || ev.plate || "---"}</div>
        ${subLine}
        <div class="meta-row">
          <span>${ev.direction || "ENTRY"}</span>
          <span>${ev.ts_short || ""}</span>
          <span>${Math.round((ev.confidence || 0) * 100)}%</span>
        </div>
      `;
      grid.appendChild(card);
    }
  }

  function displayNow(ev) {
    const now = Date.now();
    const evKey = `${ev.camera_id || ""}:${ev.direction || ""}:${ev.display_plate || ev.plate || ""}`;
    activeEvents = activeEvents.filter((item) => {
      const ik = `${item.camera_id || ""}:${item.direction || ""}:${item.display_plate || item.plate || ""}`;
      return ik !== evKey && (now - item._seenAt) < 4000;
    });
    ev._seenAt = now;
    activeEvents.push(ev);

    if (activeEvents.length > 1) {
      renderMulti(activeEvents);
    } else {
      renderSingle(ev);
    }

    if (holdTimer) clearTimeout(holdTimer);
    holdTimer = setTimeout(showIdle, holdMs);
  }

  function handleVehicleEvent(ev) {
    if (!ev || ev.hidden) return;
    ev.ts_short = new Date(ev.ts_utc || Date.now()).toLocaleTimeString([], { hour12: false });
    if (ev.hold_sec) holdMs = Math.max(1000, ev.hold_sec * 1000);

    const top = history[0];
    const isSameRecent = top && top.plate === ev.plate && (top.direction || "") === (ev.direction || "");
    if (ev.presence_refresh && isSameRecent) {
      history[0] = ev;
    } else if (!ev.presence_refresh) {
      history.unshift(ev);
      if (history.length > 10) history.pop();
    }
    renderHistory();

    document.getElementById("idle-last-plate").textContent = ev.display_plate || ev.plate;
    document.getElementById("idle-last").classList.remove("hidden");

    if (ev.queue_policy === "queue" && holdTimer !== null && !ev.presence_refresh) {
      if (pendingQueue.length < 20) pendingQueue.push(ev);
      return;
    }
    displayNow(ev);
  }

  function handleHealth(h) {
    const degraded = !h || h.status === "unhealthy" || h.camera_online === false;
    if (degraded) {
      degradedBanner.classList.remove("hidden");
      camPill.className = "pill pill-err";
      camPill.textContent = "CAMERA / ENGINE DEGRADED";
      pendingQueue.length = 0;
      showIdle();
    } else {
      degradedBanner.classList.add("hidden");
      camPill.className = "pill pill-ok";
      camPill.textContent = Array.isArray(h.cameras) && h.cameras.length > 1
        ? `${h.cameras.length} CAMERAS ONLINE`
        : "CAMERA ONLINE";
    }
    if (h && Array.isArray(h.cameras)) {
      if (liveCameraMeta.length === 0 && h.cameras.length > 1) {
        renderCameraTiles(h.cameras);
      }
      for (const c of h.cameras) {
        const el = document.querySelector(`[data-cam-state="${c.camera_id}"]`);
        if (el) {
          el.textContent = `${c.adaptive_state || "LIVE"} (${Number(c.motion_pct || 0).toFixed(1)}%)`;
        }
      }
    }
  }

  function connectSSE() {
    const q = buildAuthQuery(lastSeqId ? { lastEventId: lastSeqId } : null);
    const es = new EventSource(`/api/v1/events/stream${q}`);
    es.onopen = () => {
      connPill.className = "pill pill-ok";
      connPill.textContent = "LIVE SSE";
    };
    es.onerror = () => {
      connPill.className = "pill pill-err";
      connPill.textContent = "RECONNECTING";
    };
    es.addEventListener("vehicle", (msg) => {
      if (msg.lastEventId) lastSeqId = msg.lastEventId;
      try { handleVehicleEvent(JSON.parse(msg.data)); } catch (_) {}
    });
    es.addEventListener("health", (msg) => {
      try { handleHealth(JSON.parse(msg.data)); } catch (_) {}
    });
  }

  if (demoMode) {
    if (demoMode === "detected") {
      handleVehicleEvent({ plate: "MH12AB1234", list_status: "allowed", label: "ALLOWED", confidence: 0.99, plate_type: "standard", direction: "ENTRY", lane: "gate-01" });
    } else if (demoMode === "blocked") {
      handleVehicleEvent({ plate: "DL9CAB9999", list_status: "blocked", label: "BLOCKED", confidence: 0.97, plate_type: "standard", direction: "ENTRY", lane: "gate-01", beep_on_blocked: false });
    } else if (demoMode === "multi") {
      handleVehicleEvent({ plate: "MH12AB1234", list_status: "allowed", label: "ALLOWED", confidence: 0.99 });
      handleVehicleEvent({ plate: "DL9CAB9999", list_status: "blocked", label: "BLOCKED", confidence: 0.96, beep_on_blocked: false });
      handleVehicleEvent({ plate: "22BH6517AA", list_status: "unknown", label: "UNKNOWN / VISITOR", confidence: 0.94 });
    } else if (demoMode === "degraded") {
      handleHealth({ status: "unhealthy", camera_online: false });
    }
  } else {
    connectSSE();
  }
})();
