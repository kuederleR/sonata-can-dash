(function () {
  const listEl = document.getElementById("files-list");
  const msgEl = document.getElementById("files-msg");
  const transferBar = document.getElementById("transfer-bar");
  const transferText = document.getElementById("transfer-text");

  const syncHost = document.getElementById("sync-host");
  const syncUser = document.getElementById("sync-user");
  const syncDest = document.getElementById("sync-dest");

  let syncedFilter = "all";
  const selected = new Set();
  let lastData = null;

  function fmtSize(b) {
    if (b == null) return "—";
    if (b < 1e6) return (b / 1024).toFixed(0) + " KB";
    if (b < 1e9) return (b / 1e6).toFixed(1) + " MB";
    return (b / 1e9).toFixed(2) + " GB";
  }

  function fmtDur(s) {
    if (s == null) return "—";
    const m = Math.floor(s / 60);
    const sec = Math.floor(s % 60);
    return m + "m " + sec + "s";
  }

  function showMsg(text, isErr) {
    msgEl.textContent = text;
    msgEl.classList.toggle("rec-error", !!isErr);
    msgEl.classList.toggle("rec-hint", !isErr);
    msgEl.classList.remove("hidden");
  }

  function clearMsg() {
    msgEl.classList.add("hidden");
  }

  function setFilter(synced) {
    syncedFilter = synced;
    document.querySelectorAll(".chip").forEach((c) => {
      c.classList.toggle("active", c.dataset.synced === synced);
    });
    loadList();
  }

  function renderList(data) {
    lastData = data;
    listEl.innerHTML = "";
    if (!data.days || !data.days.length) {
      listEl.innerHTML = '<p class="rec-label">No segments</p>';
      return;
    }
    data.days.forEach((dayBlock) => {
      const h = document.createElement("div");
      h.className = "files-day";
      h.innerHTML = '<div class="files-day-title">' + dayBlock.day + "</div>";
      dayBlock.segments.forEach((seg) => {
        const row = document.createElement("div");
        row.className = "files-row";
        if (seg.recording) row.classList.add("locked");

        const thumb = document.createElement("div");
        thumb.className = "files-thumb";
        if (seg.thumb) {
          const img = document.createElement("img");
          img.src = seg.thumb;
          img.alt = "";
          img.loading = "lazy";
          thumb.appendChild(img);
        } else {
          thumb.textContent = seg.recording ? "⏺" : "—";
        }

        const meta = document.createElement("div");
        meta.className = "files-meta";
        const stamp = seg.id.split("/")[1] || seg.id;
        const badge = seg.synced
          ? '<span class="badge synced">Synced</span>'
          : '<span class="badge unsynced">Not synced</span>';
        const clean = seg.clean === false ? " · interrupted" : "";
        meta.innerHTML =
          '<div class="files-stamp">' +
          stamp +
          badge +
          "</div>" +
          '<div class="files-sub">' +
          fmtSize(seg.size_bytes) +
          " · " +
          fmtDur(seg.duration_s) +
          clean +
          "</div>";

        const chkWrap = document.createElement("div");
        if (!seg.recording) {
          const chk = document.createElement("input");
          chk.type = "checkbox";
          chk.checked = selected.has(seg.id);
          chk.addEventListener("change", () => {
            if (chk.checked) selected.add(seg.id);
            else selected.delete(seg.id);
          });
          chkWrap.appendChild(chk);
        } else {
          chkWrap.textContent = "🔒";
          chkWrap.className = "files-lock";
        }

        row.appendChild(chkWrap);
        row.appendChild(thumb);
        row.appendChild(meta);
        h.appendChild(row);
      });
      listEl.appendChild(h);
    });
  }

  async function loadList() {
    try {
      const r = await fetch("/api/files?synced=" + syncedFilter);
      if (!r.ok) return;
      renderList(await r.json());
    } catch (_) {
      showMsg("Could not load file list", true);
    }
  }

  async function loadSyncConfig() {
    try {
      const r = await fetch("/api/recorder");
      if (!r.ok) return;
      const st = await r.json();
      const c = st.config || {};
      syncHost.value = c.sync_host || "";
      syncUser.value = c.sync_user || "";
      syncDest.value = c.sync_dest || "~/sonata-recordings";
    } catch (_) {}
  }

  function selectedIds() {
    return Array.from(selected);
  }

  async function pollTransfer() {
    try {
      const r = await fetch("/api/files/transfer");
      if (!r.ok) return;
      const st = await r.json();
      if (st.running) {
        transferBar.classList.remove("hidden");
        const pct =
          st.total_bytes > 0
            ? Math.round((100 * st.sent_bytes) / st.total_bytes)
            : 0;
        transferText.textContent =
          "Sending… " + pct + "% · " + (st.current || "");
      } else {
        transferBar.classList.add("hidden");
        if (st.error) showMsg(st.error, true);
        else if (st.segment_ids && st.segment_ids.length && !st.running) {
          loadList();
        }
      }
    } catch (_) {}
  }

  document.querySelectorAll(".chip").forEach((c) => {
    c.addEventListener("click", () => setFilter(c.dataset.synced));
  });

  document.getElementById("btn-clear").addEventListener("click", () => {
    selected.clear();
    if (lastData) renderList(lastData);
  });

  document.getElementById("btn-select-unsynced").addEventListener("click", () => {
    if (!lastData) return;
    lastData.days.forEach((d) => {
      d.segments.forEach((s) => {
        if (!s.recording && !s.synced) selected.add(s.id);
      });
    });
    renderList(lastData);
  });

  document.getElementById("btn-send").addEventListener("click", async () => {
    clearMsg();
    const ids = selectedIds();
    if (!ids.length) {
      showMsg("Select at least one segment", true);
      return;
    }
    const r = await fetch("/api/files/transfer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ segments: ids }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      showMsg(body.detail || "Send failed", true);
      return;
    }
    showMsg("Transfer started", false);
    pollTransfer();
  });

  document.getElementById("btn-download").addEventListener("click", async () => {
    clearMsg();
    const ids = selectedIds();
    if (!ids.length) {
      showMsg("Select at least one segment", true);
      return;
    }
    const r = await fetch("/api/files/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ segments: ids }),
    });
    if (!r.ok) {
      const body = await r.json().catch(() => ({}));
      showMsg(body.detail || "Download failed", true);
      return;
    }
    const blob = await r.blob();
    const dispo = r.headers.get("Content-Disposition") || "";
    const m = /filename="([^"]+)"/.exec(dispo);
    const name = m ? m[1] : ids.length === 1 ? "video.mp4" : "segments.tar";
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  document.getElementById("btn-delete").addEventListener("click", async () => {
    clearMsg();
    const ids = selectedIds();
    if (!ids.length) {
      showMsg("Select at least one segment", true);
      return;
    }
    if (!confirm("Delete " + ids.length + " segment(s)?")) return;
    const r = await fetch("/api/files", {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ segments: ids }),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      showMsg(body.detail || "Delete failed", true);
      return;
    }
    ids.forEach((id) => selected.delete(id));
    showMsg("Deleted " + (body.deleted || ids.length), false);
    loadList();
  });

  document.getElementById("btn-refresh-sync").addEventListener("click", async () => {
    clearMsg();
    const r = await fetch("/api/files/sync-refresh", { method: "POST" });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      showMsg(body.detail || "Refresh failed", true);
      return;
    }
    showMsg("Sync state updated (" + (body.synced_ids || []).length + " synced)", false);
    loadList();
  });

  document.getElementById("btn-cancel-transfer").addEventListener("click", async () => {
    await fetch("/api/files/transfer/cancel", { method: "POST" });
    pollTransfer();
  });

  document.getElementById("sync-test").addEventListener("click", async () => {
    clearMsg();
    const r = await fetch("/api/files/sync-config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sync_host: syncHost.value.trim(),
        sync_user: syncUser.value.trim(),
        sync_dest: syncDest.value.trim() || "~/sonata-recordings",
      }),
    });
    if (!r.ok) {
      const body = await r.json().catch(() => ({}));
      showMsg(body.detail || "Save before test failed", true);
      return;
    }
    const t = await fetch("/api/files/ssh-test", { method: "POST" });
    const body = await t.json().catch(() => ({}));
    if (!t.ok) {
      showMsg(body.detail || "SSH test failed", true);
      return;
    }
    showMsg(body.message || "SSH OK", false);
  });

  document.getElementById("sync-save").addEventListener("click", async () => {
    const r = await fetch("/api/files/sync-config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sync_host: syncHost.value.trim(),
        sync_user: syncUser.value.trim(),
        sync_dest: syncDest.value.trim() || "~/sonata-recordings",
      }),
    });
    if (!r.ok) {
      const body = await r.json().catch(() => ({}));
      showMsg(body.detail || "Save failed", true);
      return;
    }
    showMsg("Sync target saved", false);
  });

  loadSyncConfig();
  loadList();
  setInterval(pollTransfer, 800);
  setInterval(loadList, 4000);
})();