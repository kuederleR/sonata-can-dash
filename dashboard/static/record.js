(function () {
  const badge = document.getElementById("rec-badge");
  const speedEl = document.getElementById("rec-speed");
  const segEl = document.getElementById("rec-segment");
  const elapsedEl = document.getElementById("rec-elapsed");
  const diskEl = document.getElementById("rec-disk");
  const cameraEl = document.getElementById("rec-camera");
  const errEl = document.getElementById("rec-error");
  const gateEl = document.getElementById("rec-gate");
  const outEl = document.getElementById("rec-out");

  const startInput = document.getElementById("cfg-start");
  const stopInput = document.getElementById("cfg-stop");
  const cameraInput = document.getElementById("cfg-camera");
  const bitrateInput = document.getElementById("cfg-bitrate");
  const saveBtn = document.getElementById("cfg-save");
  const cfgMsg = document.getElementById("cfg-msg");

  let configSynced = false;

  function fmtElapsed(s) {
    if (s == null) return "—";
    const m = Math.floor(s / 60);
    const sec = Math.floor(s % 60);
    return m + "m " + sec + "s";
  }

  function shortPath(p) {
    if (!p) return "—";
    const parts = p.split("/");
    return parts.slice(-2).join("/");
  }

  function setModeActive(mode) {
    document.querySelectorAll(".btn[data-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === mode);
    });
  }

  function applyStatus(st) {
    const recording = st.segment_path != null;
    badge.textContent = recording ? "REC" : st.gate_recording ? "ARMED" : "IDLE";
    badge.classList.toggle("online", recording);
    badge.classList.toggle("offline", !recording);

    const mph = st.speed_mph != null ? st.speed_mph.toFixed(0) : "—";
    speedEl.textContent = mph + " mph";

    segEl.textContent = recording ? shortPath(st.segment_path) : "—";
    elapsedEl.textContent = fmtElapsed(st.segment_elapsed_s);
    diskEl.textContent =
      st.disk_free_gb != null ? st.disk_free_gb.toFixed(1) + " GB" : "—";
    cameraEl.textContent = st.camera_active ? "encoding" : "off";
    gateEl.textContent = st.gate_reason || "—";
    outEl.textContent = st.output_dir ? shortPath(st.output_dir) : "—";
    setModeActive(st.mode);

    const err = st.last_error || st.config_load_error;
    if (err) {
      errEl.textContent = err;
      errEl.classList.remove("hidden");
    } else {
      errEl.classList.add("hidden");
    }

    if (st.config && !configSynced) {
      startInput.value = st.config.start_mph;
      stopInput.value = st.config.stop_mph;
      cameraInput.value = st.config.camera_device || "/dev/video0";
      bitrateInput.value = Math.round((st.config.video_bitrate_bps || 0) / 1e6);
      configSynced = true;
    }
  }

  async function fetchStatus() {
    try {
      const r = await fetch("/api/recorder");
      if (!r.ok) return;
      applyStatus(await r.json());
    } catch (_) {
      badge.textContent = "ERR";
      badge.classList.add("offline");
    }
  }

  document.querySelectorAll(".btn[data-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const mode = btn.dataset.mode;
      await fetch("/api/recorder/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      await fetchStatus();
    });
  });

  saveBtn.addEventListener("click", async () => {
    cfgMsg.classList.add("hidden");
    const body = {
      start_mph: Number(startInput.value),
      stop_mph: Number(stopInput.value),
      camera_device: cameraInput.value.trim(),
      video_bitrate_bps: Math.round(Number(bitrateInput.value) * 1e6),
    };
    const r = await fetch("/api/recorder/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) {
      const detail = await r.json().catch(() => ({}));
      cfgMsg.textContent = detail.detail || "Save failed";
      cfgMsg.classList.remove("hidden");
      return;
    }
    configSynced = true;
    cfgMsg.textContent = "Saved";
    cfgMsg.classList.remove("hidden");
    await fetchStatus();
  });

  fetchStatus();
  setInterval(fetchStatus, 500);
})();