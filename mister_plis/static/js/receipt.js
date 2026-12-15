// The protocol on the lab's thermal receipt printer: a short strip to take to the balance instead of an A4 sheet.
// Each result shows where its reagent is kept (number and storage place from the lab's inventory, when it has one);
// the number can be typed in when it isn't found. Also drives the "Receipt printer" panel on Settings → Exports &
// printing.
(function () {
  const { el, icon } = MP;

  async function postPng(url, body) {
    const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-MP": "1" }, body: JSON.stringify(body) });
    if (!res.ok) {
      let msg = `${res.status} ${res.statusText}`;
      try { const d = await res.json(); msg = d.error || d.detail || msg; } catch (_) { /* not json */ }
      throw new Error(msg);
    }
    return res.blob();
  }

  const printerText = (p) => p.configured
    ? (p.connection === "usb" ? MP.t("Receipt printer: USB ({port})", { port: p.usb_port }) : MP.t("Receipt printer: {address}", { address: p.address }))
    : MP.t("No receipt printer set up yet — add it in Settings → Exports & printing. You can still download the PNG.");

  // A result has a receipt when its tool marked a table for one (outputs.Table(receipt=...)): e.g. each sample's
  // volumes to pipette.
  MP.hasReceipt = (job) => job.status === "done" && (job.outputs || []).some((o) => o.kind === "table" && o.receipt);
  const RESULT_KEY = "mp:receipt";

  // job: one result's receipt (its own page); without: the protocol's
  MP.receipt = async function (job) {
    let d;
    if (job) {
      let saved = {};
      try { saved = JSON.parse(localStorage.getItem(RESULT_KEY) || "{}"); } catch (_) { /* none */ }
      const title = job.title || MP.t(job.tool_name || "");
      d = { title, receipt: { everything: false, ...saved }, items: [{ tool_id: job.tool_id, params: job.params || {}, heading: title, outputs: job.outputs || [] }] };
    } else {
      d = MP.protocol.load();
    }
    if (!d.items.length) return;
    const opts = { person: MP.prefs.name || "", fetch: true, everything: false, ...(d.receipt || {}) };
    opts.date = MP.date(new Date());  // always today
    let printer, found;
    try {
      [printer, found] = await Promise.all([MP.api("/api/receipt/printer"), job ? { items: [{ places: [], query: "" }], inventory: false } :
        MP.api("/api/receipt/reagents", { json: { items: d.items.map((it) => ({ tool_id: it.tool_id, params: it.params, reagent: it.reagent || "" })) } })]);
    } catch (e) { MP.toast(e.message, 4000); return; }
    d.items.forEach((it, i) => { it.places = found.items[i].places; it.query = found.items[i].query; });

    const store = () => {
      if (job) { try { localStorage.setItem(RESULT_KEY, JSON.stringify({ person: opts.person, everything: opts.everything })); } catch (_) { /* full */ } return; }
      const x = MP.protocol.load(); x.receipt = { person: opts.person, fetch: opts.fetch, everything: opts.everything };
      x.items.forEach((it, i) => { if (d.items[i]) it.reagent = d.items[i].reagent || ""; }); MP.protocol.save(x);
    };
    const body = () => ({ title: d.title, person: opts.person, date: opts.date, fetch: opts.fetch, everything: opts.everything,
      single: !!job, decimal: MP.prefs.decimal,
      items: d.items.map((it) => ({ tool_id: it.tool_id, params: it.params, heading: it.heading, outputs: it.outputs, places: it.places || [] })) });

    const img = el("img", { alt: MP.t("Preview of the receipt") });
    const err = el("div", { class: "label-error", hidden: true });
    const size = el("div", { class: "muted label-size" });
    let url = null, blob = null, timer = null, seq = 0;
    // the preview has 2 pixels per printer dot (203 per inch) and a 12-pixel border
    img.addEventListener("load", () => { size.textContent = MP.t("≈ {cm} cm of paper", { cm: MP.num(Number(((img.naturalHeight - 24) / 2 / 203 * 2.54).toFixed(1))) }); });
    const printBtn = el("button", { type: "button", class: "btn btn-primary", disabled: true }, icon("receipt", 14), MP.t("Print"));
    const refresh = async () => {
      const mine = ++seq;
      try {
        const b = await postPng("/api/receipt/preview.png", body());
        if (mine !== seq) return;
        blob = b;
        if (url) URL.revokeObjectURL(url);
        url = URL.createObjectURL(b);
        img.src = url; img.hidden = false; err.hidden = true;
      } catch (e) {
        if (mine !== seq) return;
        blob = null; img.hidden = true; err.hidden = false; err.textContent = e.message; size.textContent = "";
      }
      printBtn.disabled = !printer.configured || !blob;
    };
    const changed = () => { store(); clearTimeout(timer); timer = setTimeout(refresh, 250); };

    const where = (it) => (it.places || []).length
      ? it.places.map((p) => [p.no ? `#${p.no}` : "", p.name, [p.category, p.place].filter(Boolean).join(" · ")].filter(Boolean).join("  ")).join("; ")
      : (it.query ? MP.t("Not found in the inventory") : MP.t("No reagent"));
    const rows = el("div", { class: "label-rows" });
    d.items.forEach((it, i) => {
      const note = el("div", { class: "muted receipt-where" }, where(it));
      const input = el("input", { type: "text", value: it.reagent || "", maxlength: 60, spellcheck: "false",
        placeholder: it.query && !(it.reagent) ? it.query : MP.t("Number or name"), "aria-label": MP.t("Reagent in the inventory") });
      let lookTimer = null;
      input.addEventListener("input", () => {
        it.reagent = input.value.trim();
        clearTimeout(lookTimer);
        lookTimer = setTimeout(async () => {
          try {
            const r = await MP.api("/api/receipt/reagents", { json: { items: [{ tool_id: it.tool_id, params: it.params, reagent: it.reagent }] } });
            it.places = r.items[0].places; it.query = r.items[0].query;
          } catch (_) { it.places = []; }
          note.textContent = where(it);
          changed();
        }, 350);
      });
      rows.append(el("div", { class: "label-row" },
        el("div", { class: "label-row-main" },
          el("div", { class: "label-row-from" }, `${i + 1}. ${it.heading || MP.t(it.tool_name)}`),
          found.inventory ? el("div", { class: "receipt-reagent" }, el("div", { class: "control" }, input), note) : null)));
    });

    const seg = (choices, current, pick) => {
      const box = el("div", { class: "seg seg-small", role: "radiogroup" });
      const draw = (v) => box.querySelectorAll("button").forEach((b, k) => { const on = choices[k][0] === v; b.classList.toggle("active", on); b.setAttribute("aria-checked", on ? "true" : "false"); });
      choices.forEach(([v, t]) => box.append(el("button", { type: "button", role: "radio", onclick: () => { draw(v); pick(v); } }, t)));
      draw(current);
      return box;
    };
    const person = el("input", { type: "text", value: opts.person, maxlength: 60, "aria-label": MP.t("Person") });
    person.addEventListener("input", () => { opts.person = person.value; changed(); });

    const download = el("button", { type: "button", class: "btn" }, icon("download", 14), "PNG");
    download.addEventListener("click", () => {
      if (!blob) return;
      const a = el("a", { href: url, download: `receipt_${(d.title || "protocol").replace(/[^\p{L}\p{N}.-]+/gu, "-")}.png` });
      document.body.append(a); a.click(); a.remove();
    });
    printBtn.addEventListener("click", async () => {
      printBtn.disabled = true;
      try { const r = await MP.api("/api/receipt/print", { json: body() }); MP.toast(r.message, 3500); }
      catch (e) { MP.toast(e.message, 5000); }
      finally { printBtn.disabled = !printer.configured || !blob; }
    });

    const dlg = el("dialog", { class: "dialog label-dialog receipt-dialog" },
      el("form", { method: "dialog" },
        el("h3", {}, MP.t("Receipt")),
        el("div", { class: "receipt-body" },
          el("div", { class: "receipt-preview" }, img, err, size),
          el("div", { class: "receipt-side" },
            el("label", { class: "label-field" }, el("span", { class: "field-label" }, MP.t("Person")), el("div", { class: "control" }, person)),
            job ? null : el("div", { class: "label-option" }, el("span", { class: "field-label" }, MP.t("Reagents to fetch")),
              seg([[true, MP.t("List at the top")], [false, MP.t("Only next to each result")]], opts.fetch, (v) => { opts.fetch = v; changed(); })),
            el("div", { class: "label-option" }, el("span", { class: "field-label" }, MP.t("Numbers")),
              seg([[false, MP.t("The main ones")], [true, MP.t("Everything")]], opts.everything, (v) => { opts.everything = v; changed(); })),
            found.inventory ? el("p", { class: "muted" }, MP.t("Where each reagent is, from the lab's inventory. Type its number if it isn't found or another container is meant.")) : null,
            job ? null : rows)),
        el("p", { class: "muted label-printer" }, printerText(printer)),
        el("div", { class: "dialog-actions" },
          el("button", { type: "submit", class: "btn", value: "cancel" }, MP.t("Close")), download, printBtn)));
    dlg.addEventListener("close", () => { clearTimeout(timer); if (url) URL.revokeObjectURL(url); dlg.remove(); });
    document.body.append(dlg);
    dlg.showModal();
    refresh();
  };

  // --- Settings → Exports & printing → Receipt printer ------------------------------------------------------------
  const panel = MP.$("#receipt-panel");
  if (!panel) return;
  let info = JSON.parse(MP.$("#receipt-info").textContent);
  const status = MP.$("#receipt-status");
  const address = MP.$("#receipt-address");
  const port = MP.$("#receipt-port");
  const showSeg = (box, value) => box.querySelectorAll("button").forEach((b) => {
    const on = b.dataset.value === String(value);
    b.classList.toggle("active", on); b.setAttribute("aria-checked", on ? "true" : "false");
  });
  const show = () => {
    MP.$$(".receipt-seg").forEach((box) => showSeg(box, info[box.dataset.key]));
    address.value = info.address;
    if (![...port.options].some((o) => o.value === info.usb_port)) port.append(el("option", { value: info.usb_port }, info.usb_port));
    port.value = info.usb_port;
    MP.$$(".receipt-network").forEach((n) => { n.hidden = info.connection !== "network"; });
    MP.$$(".receipt-usb").forEach((n) => { n.hidden = info.connection !== "usb"; });
    MP.$$(".receipt-on").forEach((n) => { n.hidden = !info.connection; });
    MP.$("#receipt-darkness").value = info.darkness;
    MP.$("#receipt-darkness-out").textContent = (info.darkness > 0 ? "+" : "") + info.darkness;
    MP.$("#receipt-check").disabled = !info.configured;
  };
  const save = async (changes) => {
    try { info = await MP.api("/api/receipt/printer", { json: changes }); MP.toast(MP.t("Saved for the whole lab")); }
    catch (e) { MP.toast(e.message, 4000); }
    show();
  };
  MP.$$(".receipt-seg").forEach((box) => box.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => {
    const v = b.dataset.value;
    save({ [box.dataset.key]: /^-?\d+$/.test(v) ? Number(v) : v });
  })));
  MP.$("#receipt-address-save").addEventListener("click", () => save({ address: address.value.trim() }));
  address.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save({ address: address.value.trim() }); } });
  port.addEventListener("change", () => save({ usb_port: port.value }));
  MP.$("#receipt-ports").addEventListener("click", async () => {
    try {
      const r = await MP.api("/api/receipt/printer/ports", { method: "POST" });
      port.replaceChildren(el("option", { value: "auto" }, MP.t("Find it by itself")), ...r.ports.map((p) => el("option", { value: p }, p)));
      if (!r.ports.length) MP.toast(MP.t("No USB serial port found — is the printer plugged in?"), 4000);
      show();
    } catch (e) { MP.toast(e.message, 4000); }
  });
  const dark = MP.$("#receipt-darkness");
  dark.addEventListener("input", () => { MP.$("#receipt-darkness-out").textContent = (dark.value > 0 ? "+" : "") + dark.value; });
  dark.addEventListener("change", () => save({ darkness: Number(dark.value) }));
  MP.$("#receipt-check").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true; status.textContent = MP.t("Checking…");
    try { status.textContent = (await MP.api("/api/receipt/printer/check", { method: "POST" })).message; }
    catch (err) { status.textContent = err.message; }
    finally { btn.disabled = !info.configured; }
  });
  show();
})();
