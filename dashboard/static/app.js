(() => {
  const $ = (id) => document.getElementById(id);

  const els = {
    speed: $("speed"),
    gear: $("gear"),
    gearSrc: $("gear-src"),
    rpm: $("rpm"),
    throttle: $("throttle"),
    turnL: $("turn-l"),
    turnR: $("turn-r"),
    brake: $("brake"),
    brakeSrc: $("brake-src"),
    steerAngle: $("steer-angle"),
    steerWheel: $("steer-wheel"),
    steerRate: $("steer-rate"),
    wfl: $("wfl"),
    wfr: $("wfr"),
    wrl: $("wrl"),
    wrr: $("wrr"),
    iface: $("iface"),
    fps: $("fps"),
    age: $("age"),
    chk: $("chk"),
    conn: $("conn"),
    msgAges: $("msg-ages"),
    simOffer: $("sim-offer"),
    btnStartSim: $("btn-start-sim"),
  };

  const WATCH = [
    "WHL_SPD", "SAS", "TCS13", "TCS11", "ABS11",
    "EMS11", "EMS12", "EMS16", "EMS_DCT12", "EMS19",
    "TCU11", "TCU12", "TCU13", "LVR11", "LVR12", "CGW1",
  ];

  function fmt(n, digits = 0) {
    if (n === null || n === undefined || Number.isNaN(n)) return "—";
    return Number(n).toFixed(digits);
  }

  function setOn(el, on) {
    el.classList.toggle("on", !!on);
    el.classList.toggle("off", !on);
  }

  function update(payload) {
    const v = payload.vehicle || {};
    const h = payload.health || {};

    els.speed.textContent = fmt(v.speed_kmh, 0);
    els.gear.textContent = v.gear ?? (v.gear_raw != null ? `RAW:${v.gear_raw}` : "—");
    els.gearSrc.textContent = v.gear_source ? `(${v.gear_source})` : "";
    els.rpm.textContent = v.rpm == null ? "—" : fmt(v.rpm, 0);
    els.throttle.textContent =
      v.throttle_pct == null ? "—" : `${fmt(v.throttle_pct, 0)}%`;

    setOn(els.turnL, v.turn_left);
    setOn(els.turnR, v.turn_right);
    setOn(els.brake, v.driver_braking);
    const raw =
      v.brake_act_raw == null ? "" : ` raw=${v.brake_act_raw}`;
    els.brakeSrc.textContent = v.brake_source
      ? `(${v.brake_source}${raw})`
      : raw
        ? `(no pedal src; EMS12${raw})`
        : "(no pedal src)";

    const angle = v.steering_angle_deg;
    els.steerAngle.textContent = fmt(angle, 1);
    els.steerRate.textContent = fmt(v.steering_rate_deg_s, 0);

    // SAS: left = +, right = −. CSS rotate(+) is clockwise, so negate:
    // right (negative CAN) → clockwise wheel, left → counter-clockwise.
    const visual = -(angle ?? 0);
    els.steerWheel.style.transform = `rotate(${visual}deg)`;

    els.wfl.textContent = fmt(v.wheel_fl_kmh, 1);
    els.wfr.textContent = fmt(v.wheel_fr_kmh, 1);
    els.wrl.textContent = fmt(v.wheel_rl_kmh, 1);
    els.wrr.textContent = fmt(v.wheel_rr_kmh, 1);

    els.iface.textContent = h.interface || "—";
    els.fps.textContent = fmt(h.frames_per_sec, 0);
    els.age.textContent =
      h.last_frame_age_s == null ? "—" : `${fmt(h.last_frame_age_s, 2)}s`;
    els.chk.textContent = String(h.checksum_errors ?? 0);

    const reader = payload.reader || {};
    const simulating = !!reader.simulating || h.interface === "simulator";
    const online = !simulating && !!h.connected && (h.last_frame_age_s == null || h.last_frame_age_s < 2);
    els.conn.textContent = simulating ? "SIM" : online ? "LIVE" : "OFFLINE";
    els.conn.classList.toggle("online", online || simulating);
    els.conn.classList.toggle("offline", !(online || simulating));

    if (els.simOffer && els.btnStartSim) {
      const show = !!reader.can_offer_simulate;
      els.simOffer.classList.toggle("hidden", !show);
    }

    const ages = h.msg_age_s || {};
    els.msgAges.innerHTML = WATCH.map((name) => {
      const a = ages[name];
      const miss = a === null || a === undefined || a > 2;
      const label = miss ? "miss" : `${Number(a).toFixed(1)}s`;
      return `<span class="${miss ? "miss" : "ok"}">${name} ${label}</span>`;
    }).join("");
  }

  function connect() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws`);

    ws.onmessage = (ev) => {
      try {
        update(JSON.parse(ev.data));
      } catch (_) {
        /* ignore bad frames */
      }
    };

    ws.onclose = () => {
      els.conn.textContent = "OFFLINE";
      els.conn.classList.add("offline");
      els.conn.classList.remove("online");
      setTimeout(connect, 1000);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  if (els.btnStartSim) {
    els.btnStartSim.addEventListener("click", async () => {
      els.btnStartSim.disabled = true;
      try {
        const r = await fetch("/api/reader/simulate", { method: "POST" });
        const body = await r.json().catch(() => ({}));
        if (!r.ok) {
          alert(body.detail || "Could not start simulator");
        }
      } finally {
        els.btnStartSim.disabled = false;
      }
    });
  }

  connect();
})();
