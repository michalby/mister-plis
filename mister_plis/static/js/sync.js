// A client's page about its lab server (templates/sync.html, role = "client"): the sync's state, connecting to the
// server, how much the client keeps, and the person's jobs on the server (/api/client/*, mister_plis/sync/client.py).
(function () {
  const { $, api } = MP;
  if (!$("#sync-status")) return;
  let scope = "mine";

  function line(st) {
    if (!st.paired) return MP.t("Not connected to a lab server yet.");
    const parts = [MP.t("{lab} at {address}, as {person} on {device}.",
      { lab: st.lab_name || MP.t("The lab's server"), address: st.server, person: st.person, device: st.device })];
    if (st.plain_http) parts.push(MP.t("The connection isn't encrypted (http): use the server's https address, or a VPN, outside a network you trust."));
    if (st.to_send) parts.push(MP.tn(st.to_send, "{n} job to send.", "{n} jobs to send."));
    if (st.waiting) parts.push(MP.tn(st.waiting, "{n} job waiting for the server.", "{n} jobs waiting for the server."));
    if (st.labels) parts.push(MP.tn(st.labels, "{n} labels print waiting.", "{n} labels prints waiting."));
    if (st.conflicts) parts.push(MP.tn(st.conflicts, "{n} change needs your choice.", "{n} changes need your choice."));
    if (!st.to_send && !st.waiting && !st.labels && !st.queued && !st.conflicts) parts.push(MP.t("Everything is sent."));
    return parts.join(" ");
  }

  function show(st) {
    $("#sync-line").textContent = line(st);
    // out of the server's reach is expected (away from the lab's network): said calmly, not as an error
    const err = $("#sync-error"), away = $("#sync-offline");
    err.hidden = !!st.offline || !st.last_error;
    err.textContent = !st.offline && st.last_error ? MP.t(st.last_error) : "";
    away.hidden = !st.offline;
    away.replaceChildren(...(st.offline ? [
      MP.t("Not connected to the lab's server right now. That's fine: everything keeps working on this computer, and what waits here is sent at the next sync."),
      " ", MP.el("span", { class: "muted" }, MP.t("(Details: {why})", { why: st.offline_why }))] : []));
    const upd = $("#sync-update");  // the two sync in other ways: one of them must be updated first
    upd.hidden = !st.update_needed;
    upd.textContent = st.update_needed === "app" ? MP.t("Update needed: the lab's server runs a newer MISTER PLIS. The app installs it by itself; restart the app if it doesn't.")
      : st.update_needed === "server" ? MP.t("Update needed: the lab's server runs an older MISTER PLIS. Ask its admin to update it.") : "";
    $("#sync-held").hidden = !(st.held && st.held.from);
    $("#sync-when").textContent = st.last_ok ? MP.t("Last reached {when}", { when: MP.ago(st.last_ok) }) : "";
    $("#sync-pair").hidden = st.paired;
    // signed out by the server (removed, or the lab now has accounts): why, and its address ready for signing in
    const pairErr = $("#pair-error");
    pairErr.hidden = st.paired || !st.last_error;
    pairErr.textContent = st.paired || !st.last_error ? "" : MP.t(st.last_error);
    const address = $("#pair-form").elements.address;
    if (!st.paired && st.server && !address.value) address.value = st.server;
    $("#sync-unpair").hidden = !st.paired;
    $("#sync-now").hidden = !st.paired;
    $("#sync-jobs").hidden = !st.paired;
  }

  async function refresh() {
    const st = await api("/api/client/status");
    show(st);
    return st;
  }

  async function listJobs() {
    const box = $("#sync-job-list");
    try {
      const d = await api(`/api/client/server-jobs?scope=${scope}`);
      if (!d.jobs.length) { box.replaceChildren(MP.el("div", { class: "muted" }, MP.t("No jobs on the server yet."))); return; }
      box.replaceChildren(...d.jobs.slice(0, 200).map((j) => {
        const name = MP.t(j.tool_name) + (j.title ? ` — ${j.title}` : "");
        const right = j.here
          ? MP.el("a", { class: "btn btn-small btn-ghost", href: `/tool/${encodeURIComponent(j.tool_id)}?job=${encodeURIComponent(j.id)}` }, MP.t("Open"))
          : scope === "mine"
            ? MP.el("button", { type: "button", class: "btn btn-small", onclick: async (ev) => {
                ev.target.disabled = true;
                try { await api("/api/client/bring", { json: { id: j.id } }); MP.toast(MP.t("Brought to this computer.")); listJobs(); }
                catch (e) { MP.toast(e.message, 4000); ev.target.disabled = false; }
              } }, MP.t("Bring here"))
            : MP.el("span", { class: "muted" }, j.user || "");
        return MP.el("div", { class: "sync-job" },
          MP.el("span", { class: "sync-job-name" }, name),
          MP.el("span", { class: "muted" }, MP.datetime(j.created)), right);
      }));
    } catch (e) {
      box.replaceChildren(MP.el("div", { class: "muted" }, e.message));
    }
  }

  // what waits for the lab's server (/api/client/queue): jobs to run there, jobs to send, labels, changes
  const KIND = { run: "Run on the server", sync: "Send", label: "Labels", change: "Change", feedback: "Feedback item" };
  function queueState(i) {
    if (i.kind === "run" && i.state === "on_server") return i.message || MP.t("On the lab's server.");
    if (i.state === "held") return MP.t("Kept for a long time: print it now?");
    if (i.state === "failed") return i.kind === "label" ? MP.t("Not printed: {why}", { why: i.message }) : MP.t("Refused: {why}", { why: i.message });
    return MP.t("Waiting");
  }
  function queueName(i) {
    if (i.kind === "label") return MP.tn(i.count || 1, "{n} label", "{n} labels") + (i.title ? ` — ${i.title}` : "");
    if (i.kind === "change" || i.kind === "feedback") return i.title || i.id;
    return MP.t(i.tool_name || i.tool_id) + (i.title ? ` — ${i.title}` : "");
  }
  function showQueue(items) {
    $("#sync-queue").hidden = !items.length;
    $("#queue-count").textContent = items.length ? String(items.length) : "";
    $("#queue-list").replaceChildren(...items.map((i) => {
      const act = (action) => async (ev) => {
        ev.target.disabled = true;
        try { const r = await api("/api/client/queue/label", { json: { id: i.id, action } }); showQueue(r.items); show(r.status); }
        catch (e) { MP.toast(e.message, 4000); ev.target.disabled = false; }
      };
      let right = null;
      if (i.kind === "run" || i.kind === "sync") {
        right = MP.el("a", { class: "btn btn-small btn-ghost", href: `/tool/${encodeURIComponent(i.tool_id)}?job=${encodeURIComponent(i.id)}` }, MP.t("Open"));
      } else if (i.kind === "change" && i.cancel) {
        right = MP.el("button", { type: "button", class: "btn btn-small btn-ghost", onclick: async (ev) => {
          ev.target.disabled = true;
          try { const r = await api("/api/client/queue/change", { json: { module: i.module, id: i.id } }); showQueue(r.items); show(r.status); }
          catch (e) { MP.toast(e.message, 4000); ev.target.disabled = false; }
        } }, MP.t("Remove"));
      } else if (i.kind === "label") {
        right = MP.el("span", { class: "sync-actions" },
          i.state !== "waiting" ? MP.el("button", { type: "button", class: "btn btn-small", onclick: act("print") }, MP.t("Print")) : null,
          MP.el("button", { type: "button", class: "btn btn-small btn-ghost", onclick: act("remove") }, MP.t("Remove")));
      }
      return MP.el("div", { class: "sync-job sync-queued" + (i.state === "failed" || i.state === "held" ? " needs-you" : "") },
        MP.el("span", { class: "sync-job-name" }, MP.el("b", {}, MP.t(KIND[i.kind] || i.kind)), " ", queueName(i)),
        MP.el("span", { class: "muted" }, `${queueState(i)} · ${MP.datetime(i.at)}`), right || MP.el("span"));
    }));
  }
  async function listQueue() {
    try { showQueue((await api("/api/client/queue")).items); } catch (e) { /* not paired, or MISTER PLIS restarting */ }
  }

  function cells(values) {
    return Object.entries(values || {}).map(([k, v]) => `${k}: ${v === null || v === undefined || v === "" ? "—" : v}`).join(" · ");
  }

  async function listConflicts() {
    const box = $("#conflict-list");
    let d;
    try { d = await api("/api/client/conflicts"); } catch (e) { return; }
    $("#sync-conflicts").hidden = !d.conflicts.length;
    box.replaceChildren(...d.conflicts.map((c) => {
      const pick = (keep) => async () => {
        try { await api("/api/client/resolve", { json: { module: c.module, id: c.id, keep } }); listConflicts(); MP.toast(MP.t("Saved")); }
        catch (e) { MP.toast(e.message, 5000); }
      };
      return MP.el("div", { class: "sync-conflict" },
        MP.el("div", {}, MP.el("b", {}, c.title || c.id), c.why ? MP.el("span", { class: "muted" }, ` · ${MP.t(c.why)}`) : null),
        MP.el("div", { class: "muted" }, MP.t("Yours: {what}", { what: cells(c.yours) })),
        MP.el("div", { class: "muted" }, MP.t("On the server: {what}", { what: cells(c.theirs) })),
        MP.el("div", { class: "sync-actions" },
          Object.keys(c.yours || {}).length ? MP.el("button", { type: "button", class: "btn btn-small", onclick: pick("yours") }, MP.t("Keep mine")) : null,
          MP.el("button", { type: "button", class: "btn btn-small btn-ghost", onclick: pick("theirs") }, MP.t("Keep the server's"))));
    }));
  }

  $("#sync-now").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    try {
      const r = await api("/api/client/sync", { json: {} });
      show(r.status);
      if (r.ok) MP.toast(MP.t("Synced."));
      listJobs();
      listConflicts();
      listQueue();
    } catch (e) { MP.toast(e.message, 4000); }
    ev.target.disabled = false;
  });

  $("#sync-unpair").addEventListener("click", async () => {
    let st = {};
    try { st = await api("/api/client/status"); } catch (_) { /* asked anyway */ }
    const waits = (st.to_send || 0) + (st.queued || 0);
    const ask = waits
      ? MP.t("Stop syncing with this server? {n} things still wait to be sent (jobs, labels, changes): they stay on this computer and aren't sent. Your jobs here stay readable.", { n: waits })
      : MP.t("Stop syncing with this server? The jobs on this computer stay, and you can still open them.");
    if (!confirm(ask)) return;
    show(await api("/api/client/unpair", { json: {} }));
  });

  for (const [id, action] of [["#held-send", "send"], ["#held-drop", "drop"]]) {
    $(id).addEventListener("click", async () => {
      try { show(await api("/api/client/held", { json: { action } })); listQueue(); } catch (e) { MP.toast(e.message, 4000); }
    });
  }

  // the lab servers this computer finds on its network (Bonjour, mister_plis/discovery.py): one click fills the address
  let looking = false;
  async function discover() {
    if (looking) return;
    looking = true;
    const box = $("#discover-list");
    box.replaceChildren(MP.el("div", { class: "muted" }, MP.t("Looking for the lab's server on this network…")));
    let d;
    try { d = await api("/api/client/discover"); } catch (e) { d = { servers: [] }; }
    looking = false;
    if (!d.servers.length) {
      box.replaceChildren(MP.el("div", { class: "muted" },
        MP.t("No lab server found on this network. Type its address below (on another network, or over a VPN, it can't be found).")));
      return;
    }
    const form = $("#pair-form");
    box.replaceChildren(MP.el("div", { class: "field-label" }, MP.t("Found on this network")), ...d.servers.map((s) =>
      MP.el("div", { class: "sync-job" },
        MP.el("span", { class: "sync-job-name" }, s.lab_name || MP.t("The lab's server")),
        MP.el("span", { class: "muted" }, s.host || s.address),
        s.set_up === false
          ? MP.el("span", { class: "muted" }, MP.t("Not set up yet: its admin sets it up first."))
          : MP.el("button", { type: "button", class: "btn btn-small", onclick: () => {
            form.elements.address.value = s.address;
            form.elements.name.focus();
          } }, MP.t("Use this one")))));
    const ready = d.servers.filter((s) => s.set_up !== false);
    if (ready.length === 1 && !form.elements.address.value) form.elements.address.value = ready[0].address;
  }
  $("#discover-again").addEventListener("click", discover);

  // The app's window doesn't show the browser's own "fill this in" hint: say which field is missing, and go to it
  ["#pair-form", "#keep-form"].forEach((sel) => $(sel).addEventListener("invalid", (ev) => {
    const label = ev.target.closest("label")?.querySelector(".field-label")?.textContent || "";
    if (ev.target === ev.currentTarget.querySelector(":invalid")) { MP.toast(MP.t("Fill in: {field}", { field: label }), 4000); ev.target.focus(); }
  }, true));

  $("#pair-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    const btn = ev.target.querySelector("button");
    btn.disabled = true;
    try {
      const first = $("#sync-status").hidden;  // the first sign-in: on to the tools
      show(await api("/api/client/pair", { json: Object.fromEntries(f.entries()) }));
      if (first) { location.href = "/"; return; }
      MP.toast(MP.t("Connected."));
      listJobs();
    } catch (e) { MP.toast(e.message, 5000); }
    btn.disabled = false;
  });

  $("#keep-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(ev.target);
    try {
      await api("/api/client/settings", { json: { keep_jobs: f.get("keep_jobs"), keep_gb: f.get("keep_gb") } });
      MP.toast(MP.t("Saved"));
    } catch (e) { MP.toast(e.message, 4000); }
  });

  for (const b of document.querySelectorAll("#sync-scope button")) {
    b.addEventListener("click", () => {
      scope = b.dataset.scope;
      for (const o of document.querySelectorAll("#sync-scope button")) {
        o.classList.toggle("active", o === b);
        o.setAttribute("aria-checked", o === b ? "true" : "false");
      }
      listJobs();
    });
  }

  refresh().then((st) => { if (st.paired) { listJobs(); listConflicts(); listQueue(); } else { discover(); } });
  setInterval(() => refresh().then((st) => { if (st.paired) listQueue(); }), 15000);
})();
