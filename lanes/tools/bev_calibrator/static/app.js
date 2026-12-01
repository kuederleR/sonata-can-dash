(() => {
  const canvas = document.getElementById("perspCanvas");
  const ctx = canvas.getContext("2d");
  const bevImg = document.getElementById("bevImg");
  const statusEl = document.getElementById("status");
  const frameFrac = document.getElementById("frameFrac");
  const laneWidth = document.getElementById("laneWidth");
  const camHeight = document.getElementById("camHeight");

  let calib = null;
  let frameJpeg = null;
  let image = new Image();
  let dragIndex = -1;
  let previewTimer = null;

  const labels = ["TL", "TR", "BR", "BL"];

  function setStatus(msg, ok = true) {
    statusEl.textContent = msg;
    statusEl.style.color = ok ? "#2ecc71" : "#e74c3c";
  }

  function payload() {
    return {
      image_size: calib.image_size,
      src_pts: calib.src_pts,
      dst_pts: calib.dst_pts,
      bev_size: calib.bev_size,
      bev_metric_bounds: calib.bev_metric_bounds,
      camera_height_m: Number(camHeight.value),
      standard_lane_width_prior_m: Number(laneWidth.value),
      vanishing_point: calib.vanishing_point || null,
      horizon_y: calib.horizon_y ?? null,
      position_frac: Number(frameFrac.value) / 100,
    };
  }

  function canvasToImage(x, y) {
    const scaleX = canvas.width / canvas.clientWidth;
    const scaleY = canvas.height / canvas.clientHeight;
    return [x * scaleX, y * scaleY];
  }

  function draw() {
    if (!frameJpeg) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);

    const pts = calib.src_pts;
    ctx.strokeStyle = "#ffcc33";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < 4; i++) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.closePath();
    ctx.stroke();

    for (let i = 0; i < 4; i++) {
      const [x, y] = pts[i];
      ctx.fillStyle = "#ff8c1a";
      ctx.beginPath();
      ctx.arc(x, y, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#fff";
      ctx.font = "12px sans-serif";
      ctx.fillText(labels[i], x + 8, y - 8);
    }
  }

  function schedulePreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(refreshPreview, 120);
  }

  async function loadCalib() {
    const res = await fetch("/api/calib");
    if (!res.ok) throw new Error("Failed to load calibration");
    calib = await res.json();
    canvas.width = calib.image_size[0];
    canvas.height = calib.image_size[1];
    if (calib.standard_lane_width_prior_m != null) {
      laneWidth.value = calib.standard_lane_width_prior_m;
    }
    if (calib.camera_height_m != null) {
      camHeight.value = calib.camera_height_m;
    }
  }

  async function loadFrame() {
    const frac = Number(frameFrac.value) / 100;
    const res = await fetch("/api/frame", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ position_frac: frac }),
    });
    if (!res.ok) throw new Error("Failed to load frame");
    const data = await res.json();
    frameJpeg = "data:image/jpeg;base64," + data.image_jpeg_b64;
    await new Promise((resolve, reject) => {
      image.onload = resolve;
      image.onerror = reject;
      image.src = frameJpeg;
    });
    draw();
  }

  async function refreshPreview() {
    if (!calib) return;
    const res = await fetch("/api/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload()),
    });
    if (!res.ok) {
      setStatus("Preview failed", false);
      return;
    }
    const data = await res.json();
    bevImg.src = "data:image/jpeg;base64," + data.bev_jpeg_b64;
    draw();
    setStatus(`Preview ok (frame ${data.frame_index}/${data.total_frames})`);
  }

  async function saveCalib() {
    const res = await fetch("/api/calib", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload()),
    });
    if (!res.ok) {
      setStatus("Save failed", false);
      return;
    }
    const data = await res.json();
    calib = data.calib;
    setStatus(`Saved → ${data.path}`);
  }

  function hitTest(x, y) {
    let best = -1;
    let bestD = 14;
    for (let i = 0; i < 4; i++) {
      const dx = calib.src_pts[i][0] - x;
      const dy = calib.src_pts[i][1] - y;
      const d = Math.hypot(dx, dy);
      if (d < bestD) {
        bestD = d;
        best = i;
      }
    }
    return best;
  }

  canvas.addEventListener("pointerdown", (e) => {
    const rect = canvas.getBoundingClientRect();
    const [x, y] = canvasToImage(e.clientX - rect.left, e.clientY - rect.top);
    dragIndex = hitTest(x, y);
    if (dragIndex >= 0) canvas.setPointerCapture(e.pointerId);
  });

  canvas.addEventListener("pointermove", (e) => {
    if (dragIndex < 0) return;
    const rect = canvas.getBoundingClientRect();
    let [x, y] = canvasToImage(e.clientX - rect.left, e.clientY - rect.top);
    x = Math.max(0, Math.min(canvas.width - 1, x));
    y = Math.max(0, Math.min(canvas.height - 1, y));
    calib.src_pts[dragIndex] = [x, y];
    draw();
    schedulePreview();
  });

  canvas.addEventListener("pointerup", () => {
    dragIndex = -1;
  });

  document.getElementById("btnPreview").addEventListener("click", async () => {
    await loadFrame();
    await refreshPreview();
  });
  document.getElementById("btnSave").addEventListener("click", saveCalib);
  frameFrac.addEventListener("change", async () => {
    await loadFrame();
    await refreshPreview();
  });
  laneWidth.addEventListener("change", schedulePreview);
  camHeight.addEventListener("change", schedulePreview);

  (async () => {
    try {
      await loadCalib();
      await loadFrame();
      await refreshPreview();
      setStatus("Ready — drag corners, then Save");
    } catch (err) {
      console.error(err);
      setStatus(String(err), false);
    }
  })();
})();
