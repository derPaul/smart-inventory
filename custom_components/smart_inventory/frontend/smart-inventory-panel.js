// Smart Inventory sidebar panel – plain web component, no build step needed.

const DOMAIN = "smart_inventory";

const STATUS_LABELS = {
  active: "Aktiv",
  pending: "Zu prüfen",
  disposed: "Ausgemustert",
};

const FIELDS = [
  { key: "name", label: "Bezeichnung *", type: "text", required: true, wide: true },
  { key: "manufacturer", label: "Hersteller", type: "text" },
  { key: "model", label: "Modell", type: "text" },
  { key: "manufacturer_url", label: "Herstellerlink", type: "url", wide: true },
  { key: "category", label: "Kategorie", type: "text", list: "si-categories" },
  { key: "serial_number", label: "Seriennummer", type: "text" },
  { key: "area_id", label: "Raum", type: "area" },
  { key: "location", label: "Ort im Raum (Schrank, Regal …)", type: "text" },
  { key: "quantity", label: "Menge", type: "int" },
  { key: "purchase_date", label: "Kaufdatum", type: "date" },
  { key: "shop", label: "Händler", type: "text" },
  { key: "order_number", label: "Bestellnummer", type: "text" },
  { key: "purchase_price", label: "Kaufwert (pro Stück)", type: "number" },
  { key: "current_value", label: "Zeitwert (leer = automatisch)", type: "number" },
  { key: "depreciation_years", label: "Nutzungsdauer in Jahren (leer = Standard)", type: "number" },
  { key: "status", label: "Status", type: "status" },
  { key: "warranty_until", label: "Garantie bis", type: "date" },
  { key: "notes", label: "Notizen", type: "textarea", wide: true },
];

const MAIL_RESULTS = {
  jsonld: "Artikel erkannt (strukturierte Daten)",
  heuristic: "Artikel erkannt",
  llm: "Artikel erkannt (Ollama)",
  placeholder: "Platzhalter angelegt",
  none: "Keine Artikel gefunden",
  below_min_price: "Nur Artikel unter dem Mindestpreis",
  subject: "Artikel aus dem Betreff übernommen",
};

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);

const safeUrl = (url) => (/^https?:\/\//i.test(url || "") ? url : null);

class SmartInventoryPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._items = [];
    this._categories = [];
    this._stats = { count: 0, purchase_total: 0, current_total: 0, pending: 0 };
    this._currency = "EUR";
    this._filters = { search: "", category: "", area_id: "", status: "" };
    this._detail = null;
    this._loaded = false;
    this._selected = new Set();
    this._lastPicked = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._renderShell();
      this._load();
      this._subscribe();
    }
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.hass = hass;
  }

  set narrow(narrow) {
    this._narrow = narrow;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.narrow = narrow;
  }

  disconnectedCallback() {
    if (this._unsub) {
      this._unsub();
      this._unsub = null;
    }
  }

  async _subscribe() {
    try {
      this._unsub = await this._hass.connection.subscribeEvents(
        () => this._load(),
        `${DOMAIN}_changed`
      );
    } catch (err) {
      // Non-admin users may not subscribe to custom events – that's fine.
    }
  }

  // ---------------------------------------------------------------- data
  async _load() {
    const msg = { type: `${DOMAIN}/list` };
    for (const [key, value] of Object.entries(this._filters)) {
      if (value) msg[key] = value;
    }
    const seq = (this._loadSeq = (this._loadSeq || 0) + 1);
    try {
      const res = await this._hass.callWS(msg);
      // an older, slower answer must not overwrite a newer search
      if (seq !== this._loadSeq) return;
      this._items = res.items;
      const visible = new Set(this._items.map((i) => i.id));
      for (const id of [...this._selected]) if (!visible.has(id)) this._selected.delete(id);
      this._categories = res.categories;
      this._stats = res.stats;
      this._currency = res.currency || "EUR";
      this._mailAccounts = res.mail_accounts || 0;
      this._loaded = true;
      this._renderList();
      if (this._detail) await this._openDetail(this._detail.id, true);
    } catch (err) {
      this._toast(`Fehler beim Laden: ${err.message || err}`);
    }
  }

  _money(value) {
    if (value === null || value === undefined || value === "") return "–";
    try {
      return new Intl.NumberFormat(this._hass.locale?.language || "de", {
        style: "currency",
        currency: this._currency,
      }).format(value);
    } catch (e) {
      return `${Number(value).toFixed(2)} ${this._currency}`;
    }
  }

  _date(value) {
    if (!value) return "–";
    const d = new Date(value);
    return isNaN(d) ? value : d.toLocaleDateString(this._hass.locale?.language || "de");
  }

  _areas() {
    const areas = Object.values(this._hass.areas || {});
    return areas.sort((a, b) => a.name.localeCompare(b.name));
  }

  // -------------------------------------------------------------- render
  _renderShell() {
    this.shadowRoot.innerHTML = `
      <style>${STYLE}</style>
      <div class="toolbar">
        <ha-menu-button></ha-menu-button>
        <div class="title">Inventar</div>
        <button class="primary hidden" id="scan" title="Postfächer nach Einkäufen durchsuchen">✉ E-Mails prüfen</button>
        <button class="primary hidden" id="log" title="Import-Protokoll">Protokoll</button>
        <button class="primary" id="add">+ Artikel</button>
      </div>
      <div class="content">
        <div class="stats" id="stats"></div>
        <div class="filters">
          <input id="search" type="search" placeholder="Suchen (Name, Hersteller, Händler, Seriennr., Ort …)">
          <select id="f-category"></select>
          <select id="f-area"></select>
          <select id="f-status">
            <option value="">Alle Status</option>
            ${Object.entries(STATUS_LABELS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}
          </select>
          <label class="check" title="Gleiche Bestellnummer und gleicher Preis – meist derselbe Artikel aus mehreren Mails">
            <input id="f-dup" type="checkbox"> Nur Doubletten
          </label>
        </div>
        <div id="bulk" class="bulk hidden"></div>
        <div id="list" class="list"></div>
      </div>
      <dialog id="edit"></dialog>
      <dialog id="detail"></dialog>
      <dialog id="maillog"></dialog>
      <datalist id="si-categories"></datalist>
      <div id="toast" class="toast"></div>
    `;
    const root = this.shadowRoot;
    const menu = root.querySelector("ha-menu-button");
    menu.hass = this._hass;
    menu.narrow = this._narrow;
    root.getElementById("add").addEventListener("click", () => this._openEdit(null));
    root.getElementById("scan").addEventListener("click", () => this._scanMail());
    root.getElementById("log").addEventListener("click", () => this._openMailLog());
    let timer;
    const search = root.getElementById("search");
    search.addEventListener("input", () => {
      // read the field itself: in a shadow root ev.target is retargeted to
      // the panel once the event is over, so it has no value in the timeout
      clearTimeout(timer);
      timer = setTimeout(() => {
        this._filters.search = search.value.trim();
        this._load();
      }, 250);
    });
    const bindFilter = (id, key) =>
      root.getElementById(id).addEventListener("change", (ev) => {
        this._filters[key] = ev.target.value;
        this._load();
      });
    bindFilter("f-category", "category");
    bindFilter("f-area", "area_id");
    bindFilter("f-status", "status");
    root.getElementById("f-dup").addEventListener("change", (ev) => {
      this._filters.duplicates = ev.target.checked;
      this._load();
    });
  }

  _renderFilters() {
    const root = this.shadowRoot;
    const cat = root.getElementById("f-category");
    cat.innerHTML =
      `<option value="">Alle Kategorien</option>` +
      this._categories
        .map((c) => `<option value="${esc(c)}" ${c === this._filters.category ? "selected" : ""}>${esc(c)}</option>`)
        .join("");
    const area = root.getElementById("f-area");
    area.innerHTML =
      `<option value="">Alle Räume</option>` +
      this._areas()
        .map((a) => `<option value="${esc(a.area_id)}" ${a.area_id === this._filters.area_id ? "selected" : ""}>${esc(a.name)}</option>`)
        .join("");
    root.getElementById("si-categories").innerHTML = this._categories
      .map((c) => `<option value="${esc(c)}"></option>`)
      .join("");
  }

  _renderList() {
    const root = this.shadowRoot;
    const s = this._stats;
    root.getElementById("scan").classList.toggle("hidden", !this._mailAccounts);
    root.getElementById("log").classList.toggle("hidden", !this._mailAccounts);
    root.getElementById("stats").innerHTML = `
      <div class="stat"><span>${s.count}</span>Artikel</div>
      <div class="stat"><span>${this._money(s.purchase_total)}</span>Kaufwert</div>
      <div class="stat"><span>${this._money(s.current_total)}</span>Zeitwert</div>
      <div class="stat ${s.pending ? "warn" : ""}" id="pending-stat"><span>${s.pending}</span>Zu prüfen</div>
    `;
    root.getElementById("pending-stat").addEventListener("click", () => {
      this._filters.status = this._filters.status === "pending" ? "" : "pending";
      root.getElementById("f-status").value = this._filters.status;
      this._load();
    });
    this._renderFilters();
    this._renderBulk();

    const list = root.getElementById("list");
    if (!this._items.length) {
      list.innerHTML = `<div class="empty">${
        this._loaded ? "Keine Artikel gefunden. Lege mit „+ Artikel“ den ersten an." : "Lade …"
      }</div>`;
      return;
    }
    list.innerHTML = `
      <table>
        <thead><tr>
          <th class="sel"><input type="checkbox" id="sel-all" title="Alle angezeigten auswählen"></th>
          <th>Artikel</th><th>Kategorie</th><th>Ort</th>
          <th class="num">Kaufwert</th><th class="num">Zeitwert</th><th></th>
        </tr></thead>
        <tbody>
        ${this._items
          .map(
            (i, index) => {
              const prev = this._items[index - 1];
              const next = this._items[index + 1];
              const group = i.duplicate_group;
              const classes = [
                i.status !== "active" ? "status-" + i.status : "",
                group ? "dup" : "",
                group && prev?.duplicate_group !== group ? "dup-first" : "",
                group && next?.duplicate_group !== group ? "dup-last" : "",
              ].filter(Boolean).join(" ");
              return `
          <tr data-id="${esc(i.id)}" class="${esc(classes)}${this._selected.has(i.id) ? " selected" : ""}">
            <td class="sel"><input type="checkbox" data-sel="${index}" ${this._selected.has(i.id) ? "checked" : ""}></td>
            <td>
              <div class="name">${i.quantity > 1 ? `${i.quantity} × ` : ""}${esc(i.name)}
                ${i.status !== "active" ? `<span class="badge">${esc(STATUS_LABELS[i.status] || i.status)}</span>` : ""}
                ${group ? `<span class="badge dup-badge" title="Gleiche Bestellnummer und gleicher Preis">Doublette ×${i.duplicate_count}</span>` : ""}
              </div>
              <div class="sub">${esc(
                [i.manufacturer, i.model, i.shop, i.order_number ? `Best.-Nr. ${i.order_number}` : ""]
                  .filter(Boolean)
                  .join(" · ")
              )}</div>
            </td>
            <td>${esc(i.category || "–")}</td>
            <td>${esc([i.area_name, i.location].filter(Boolean).join(" · ") || "–")}</td>
            <td class="num">${this._money(i.purchase_price)}</td>
            <td class="num">${this._money(i.computed_value)}${i.current_value !== null ? " ✎" : ""}</td>
            <td class="icons">${i.manual_count ? `📄 ${i.manual_count}` : ""}</td>
          </tr>`;
            }
          )
          .join("")}
        </tbody>
      </table>`;
    list.querySelectorAll("tr[data-id]").forEach((row) =>
      row.addEventListener("click", () => this._openDetail(row.dataset.id))
    );
    list.querySelectorAll("td.sel").forEach((cell) =>
      cell.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const box = cell.querySelector("input");
        if (ev.target !== box) box.checked = !box.checked;
        this._pick(Number(box.dataset.sel), box.checked, ev.shiftKey);
      })
    );
    const all = root.getElementById("sel-all");
    all.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (all.checked) this._items.forEach((i) => this._selected.add(i.id));
      else this._selected.clear();
      this._lastPicked = null;
      this._syncSelection();
    });
    this._syncSelection();
  }

  _pick(index, checked, range) {
    // shift-click selects or clears everything between the last pick and this one
    const from = range && this._lastPicked !== null ? Math.min(this._lastPicked, index) : index;
    const to = range && this._lastPicked !== null ? Math.max(this._lastPicked, index) : index;
    for (let k = from; k <= to; k++) {
      const id = this._items[k].id;
      if (checked) this._selected.add(id);
      else this._selected.delete(id);
    }
    this._lastPicked = index;
    this._syncSelection();
  }

  _syncSelection() {
    const root = this.shadowRoot;
    root.querySelectorAll("tr[data-id]").forEach((row) => {
      const on = this._selected.has(row.dataset.id);
      row.classList.toggle("selected", on);
      const box = row.querySelector("input[data-sel]");
      if (box) box.checked = on;
    });
    const all = root.getElementById("sel-all");
    if (all) {
      const n = this._selected.size;
      all.checked = n > 0 && n === this._items.length;
      all.indeterminate = n > 0 && n < this._items.length;
    }
    this._renderBulk();
  }

  _renderBulk() {
    const bar = this.shadowRoot.getElementById("bulk");
    const groups = new Set(this._items.map((i) => i.duplicate_group).filter(Boolean));
    const picked = this._items.filter((i) => this._selected.has(i.id));
    if (picked.length) {
      bar.classList.remove("hidden");
      const open = picked.filter((i) => i.status !== "active").length;
      bar.innerHTML = `
        <span><b>${picked.length}</b> ausgewählt</span>
        <button class="small" data-clear>Auswahl aufheben</button>
        <span class="spacer"></span>
        <button data-sel-action="confirm" ${open ? "" : "disabled"}>Übernehmen${open && open < picked.length ? ` (${open})` : ""}</button>
        <button class="danger" data-sel-action="delete">Löschen</button>`;
      bar.querySelector("[data-clear]").addEventListener("click", () => {
        this._selected.clear();
        this._syncSelection();
      });
      bar.querySelectorAll("[data-sel-action]").forEach((b) =>
        b.addEventListener("click", () => this._bulkSelected(b.dataset.selAction, picked))
      );
      return;
    }
    const pending = this._filters.status === "pending" && this._items.length > 0;
    const show = pending || groups.size > 0;
    bar.classList.toggle("hidden", !show);
    if (!show) return;
    const n = this._items.length;
    const scope = this._filters.search ? ` passend zu „${esc(this._filters.search)}“` : "";
    bar.innerHTML = `
      ${pending ? `<span>${n} zu prüfende Einträge${scope}</span>` : ""}
      ${groups.size ? `<span class="dup-info">${groups.size} Doubletten-Gruppe${groups.size > 1 ? "n" : ""}</span>` : ""}
      <span class="spacer"></span>
      ${groups.size ? `<button data-dups title="Behält pro Gruppe einen Eintrag (bestätigte zuerst, sonst den vollständigsten Namen) und verwirft die übrigen ungeprüften">Doubletten bereinigen</button>` : ""}
      ${pending ? `<button data-bulk="confirm">Alle ${n} bestätigen</button>
      <button class="danger" data-bulk="delete">Alle ${n} verwerfen</button>` : ""}`;
    bar.querySelectorAll("[data-bulk]").forEach((b) =>
      b.addEventListener("click", () => this._bulk(b.dataset.bulk, n))
    );
    const dups = bar.querySelector("[data-dups]");
    if (dups) dups.addEventListener("click", () => this._resolveDuplicates(null, groups.size));
  }

  async _resolveDuplicates(keepId, groups) {
    const question = keepId
      ? "Diesen Eintrag behalten und die übrigen ungeprüften Einträge der Gruppe verwerfen?"
      : `${groups} Doubletten-Gruppen bereinigen? Pro Gruppe bleibt ein Eintrag erhalten, bestätigte Artikel werden nie gelöscht.`;
    if (!confirm(question)) return;
    const msg = { type: `${DOMAIN}/resolve_duplicates` };
    if (keepId) msg.keep_id = keepId;
    try {
      const res = await this._hass.callWS(msg);
      this._toast(`${res.count} Doubletten verworfen.`);
      await this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  async _bulkSelected(action, picked) {
    const n = picked.length;
    const confirmed = picked.filter((i) => i.status === "active").length;
    let question;
    if (action === "delete") {
      question = `${n} ausgewählte Einträge löschen?`;
      if (confirmed) question += `\n\nAchtung: ${confirmed} davon sind bereits bestätigte Artikel – sie werden samt Anleitungen endgültig gelöscht.`;
    } else {
      question = `${n - confirmed} ausgewählte Einträge als geprüft übernehmen?`;
    }
    if (!confirm(question)) return;
    const ids = action === "delete" ? picked.map((i) => i.id)
      : picked.filter((i) => i.status !== "active").map((i) => i.id);
    try {
      const res = await this._hass.callWS({ type: `${DOMAIN}/bulk`, action, ids });
      this._toast(`${res.count} Einträge ${action === "delete" ? "gelöscht" : "übernommen"}.`);
      this._selected.clear();
      await this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  async _bulk(action, n) {
    const question =
      action === "delete"
        ? `${n} Einträge verwerfen? Die zugehörigen Mails werden nicht erneut ausgewertet.`
        : `${n} Einträge als geprüft übernehmen?`;
    if (!confirm(question)) return;
    // exactly the listed entries – never more than the user sees
    const msg = { type: `${DOMAIN}/bulk`, action, ids: this._items.map((i) => i.id) };
    for (const [key, value] of Object.entries(this._filters)) {
      if (value && key !== "duplicates") msg[key] = value;
    }
    try {
      const res = await this._hass.callWS(msg);
      this._toast(`${res.count} Einträge ${action === "delete" ? "verworfen" : "bestätigt"}.`);
      await this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  // -------------------------------------------------------------- detail
  async _openDetail(itemId, refreshOnly = false) {
    const dialog = this.shadowRoot.getElementById("detail");
    if (refreshOnly && !dialog.open) return;
    let item;
    try {
      item = await this._hass.callWS({ type: `${DOMAIN}/get`, item_id: itemId });
    } catch (err) {
      if (refreshOnly) {
        dialog.close();
        this._detail = null;
        return;
      }
      this._toast(`Fehler: ${err.message || err}`);
      return;
    }
    this._detail = item;
    const url = safeUrl(item.manufacturer_url);
    const row = (label, value) =>
      value ? `<div class="row"><div class="label">${label}</div><div>${value}</div></div>` : "";
    dialog.innerHTML = `
      <div class="dialog-head">
        <h2>${esc(item.name)}</h2>
        <button class="icon" data-act="close" title="Schließen">✕</button>
      </div>
      <div class="dialog-body">
        ${item.status === "pending" ? `<div class="notice">Automatisch erkannt – bitte prüfen, ggf. bearbeiten und bestätigen.
            <div class="notice-actions">
              <button class="primary small" data-act="confirm">Bestätigen</button>
              <button class="small" data-act="discard">Verwerfen</button>
            </div></div>` : ""}
        ${item.duplicates && item.duplicates.length ? `<div class="notice dup-notice">
            Mögliche Doublette – gleiche Bestellnummer und gleicher Preis wie:
            <ul>${item.duplicates
              .map(
                (d) => `<li><a href="#" data-dup="${esc(d.id)}">${esc(d.name)}</a>
                  <span class="sub">${this._date(d.purchase_date)} · ${esc(STATUS_LABELS[d.status] || d.status)}</span></li>`
              )
              .join("")}</ul>
            <div class="notice-actions">
              <button class="small" data-act="keep">Diesen behalten, andere verwerfen</button>
            </div></div>` : ""}
        ${row("Hersteller", esc(item.manufacturer))}
        ${row("Modell", esc(item.model))}
        ${row("Seriennummer", esc(item.serial_number))}
        ${row("Herstellerlink", url ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(url)}</a>` : esc(item.manufacturer_url))}
        ${row("Kategorie", esc(item.category))}
        ${row("Ort", esc([item.area_name, item.location].filter(Boolean).join(" · ")))}
        ${item.quantity > 1 ? row("Menge", String(item.quantity)) : ""}
        ${row("Kaufdatum", item.purchase_date ? this._date(item.purchase_date) : "")}
        ${row("Händler", esc(item.shop))}
        ${row("Bestellnummer", esc(item.order_number))}
        ${row("Kaufwert", item.purchase_price !== null ? this._money(item.purchase_price) : "")}
        ${row("Zeitwert", this._money(item.computed_value) + (item.current_value !== null ? " (manuell)" : " (berechnet)"))}
        ${row("Garantie bis", item.warranty_until ? this._date(item.warranty_until) : "")}
        ${row("Status", esc(STATUS_LABELS[item.status] || item.status))}
        ${row("Notizen", esc(item.notes).replace(/\n/g, "<br>"))}
        ${row("Artikel-ID", `<code>${esc(item.id)}</code>`)}

        <h3>Anleitungen &amp; Dokumente</h3>
        <ul class="manuals">
          ${
            item.manuals.length
              ? item.manuals
                  .map(
                    (m) => `<li>
                <a href="#" data-manual="${esc(m.id)}">${m.filename ? "📄" : "🔗"} ${esc(m.title)}</a>
                <button class="icon" data-del-manual="${esc(m.id)}" title="Entfernen">🗑</button>
              </li>`
                  )
                  .join("")
              : `<li class="sub">Noch keine Anleitungen hinterlegt.</li>`
          }
        </ul>
        <div class="manual-add">
          <input id="m-title" type="text" placeholder="Titel (optional)">
          <input id="m-url" type="url" placeholder="https://… Link zur Anleitung">
          <button data-act="add-url">Link hinzufügen</button>
          <label class="button">Datei hochladen<input id="m-file" type="file" hidden></label>
        </div>
      </div>
      <div class="dialog-actions">
        <button class="danger" data-act="delete">Löschen</button>
        <span class="spacer"></span>
        <button class="primary" data-act="edit">Bearbeiten</button>
      </div>`;

    dialog.querySelector('[data-act="close"]').onclick = () => {
      dialog.close();
      this._detail = null;
    };
    dialog.querySelector('[data-act="edit"]').onclick = () => {
      dialog.close();
      this._openEdit(item);
    };
    dialog.querySelector('[data-act="delete"]').onclick = () => this._delete(item);
    const confirmBtn = dialog.querySelector('[data-act="confirm"]');
    if (confirmBtn)
      confirmBtn.onclick = () => this._save(item.id, { status: "active" }, false);
    const keepBtn = dialog.querySelector('[data-act="keep"]');
    if (keepBtn) keepBtn.onclick = () => this._resolveDuplicates(item.id);
    dialog.querySelectorAll("[data-dup]").forEach((a) =>
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        this._openDetail(a.dataset.dup);
      })
    );
    const discardBtn = dialog.querySelector('[data-act="discard"]');
    if (discardBtn) discardBtn.onclick = () => this._delete(item, true);
    dialog.querySelector('[data-act="add-url"]').onclick = () => this._addManualUrl(item.id);
    dialog.querySelector("#m-file").onchange = (ev) => this._uploadManual(item.id, ev.target.files[0]);
    dialog.querySelectorAll("[data-manual]").forEach((a) =>
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        this._openManual(a.dataset.manual);
      })
    );
    dialog.querySelectorAll("[data-del-manual]").forEach((b) =>
      b.addEventListener("click", () => this._deleteManual(b.dataset.delManual))
    );
    if (!dialog.open) dialog.showModal();
  }

  async _openManual(manualId) {
    const manual = this._detail?.manuals.find((m) => m.id === manualId);
    if (manual && !manual.filename) {
      const url = safeUrl(manual.url);
      if (url) window.open(url, "_blank", "noopener");
      return;
    }
    // Open the window synchronously so popup blockers don't interfere.
    const win = window.open("", "_blank");
    try {
      const res = await this._hass.callWS({
        type: "auth/sign_path",
        path: `/api/${DOMAIN}/manuals/${manualId}`,
        expires: 300,
      });
      if (win) win.location = res.path;
      else window.location = res.path;
    } catch (err) {
      if (win) win.close();
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  async _addManualUrl(itemId) {
    const root = this.shadowRoot;
    const url = root.getElementById("m-url").value.trim();
    const title = root.getElementById("m-title").value.trim();
    if (!url) return this._toast("Bitte eine URL eingeben.");
    try {
      await this._hass.callWS({ type: `${DOMAIN}/manual_add_url`, item_id: itemId, url, title });
      await this._openDetail(itemId, true);
      this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  async _uploadManual(itemId, file) {
    if (!file) return;
    const form = new FormData();
    form.append("item_id", itemId);
    form.append("title", this.shadowRoot.getElementById("m-title").value.trim() || file.name);
    form.append("file", file, file.name);
    try {
      const res = await this._hass.fetchWithAuth(`/api/${DOMAIN}/manuals/upload`, {
        method: "POST",
        body: form,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.message || res.statusText);
      }
      this._toast("Datei hochgeladen.");
      await this._openDetail(itemId, true);
      this._load();
    } catch (err) {
      this._toast(`Upload fehlgeschlagen: ${err.message || err}`);
    }
  }

  async _deleteManual(manualId) {
    if (!confirm("Anleitung entfernen?")) return;
    try {
      await this._hass.callWS({ type: `${DOMAIN}/manual_delete`, manual_id: manualId });
      await this._openDetail(this._detail.id, true);
      this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  async _delete(item, discard = false) {
    const question = discard
      ? `„${item.name}“ verwerfen? Die Mail wird beim nächsten Abruf nicht erneut ausgewertet.`
      : `„${item.name}“ wirklich löschen? Hochgeladene Dateien werden ebenfalls entfernt.`;
    if (!confirm(question)) return;
    try {
      await this._hass.callWS({ type: `${DOMAIN}/delete`, item_id: item.id });
      this.shadowRoot.getElementById("detail").close();
      this._detail = null;
      this._toast("Artikel gelöscht.");
      this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    }
  }

  // ---------------------------------------------------------------- edit
  _openEdit(item) {
    const dialog = this.shadowRoot.getElementById("edit");
    const value = (key) => (item && item[key] !== null && item[key] !== undefined ? item[key] : "");
    const input = (f) => {
      const v = esc(value(f.key));
      switch (f.type) {
        case "textarea":
          return `<textarea name="${f.key}" rows="3">${v}</textarea>`;
        case "area":
          return `<select name="area_id"><option value="">–</option>${this._areas()
            .map((a) => `<option value="${esc(a.area_id)}" ${a.area_id === value("area_id") ? "selected" : ""}>${esc(a.name)}</option>`)
            .join("")}</select>`;
        case "status": {
          const current = value("status") || "active";
          return `<select name="status">${Object.entries(STATUS_LABELS)
            .map(([k, l]) => `<option value="${k}" ${k === current ? "selected" : ""}>${l}</option>`)
            .join("")}</select>`;
        }
        case "number":
          return `<input name="${f.key}" type="number" step="0.01" min="0" value="${v}">`;
        case "int":
          return `<input name="${f.key}" type="number" step="1" min="1" value="${v || 1}">`;
        default:
          return `<input name="${f.key}" type="${f.type}" value="${v}" ${f.required ? "required" : ""} ${
            f.list ? `list="${f.list}"` : ""
          }>`;
      }
    };
    dialog.innerHTML = `
      <form method="dialog">
        <div class="dialog-head">
          <h2>${item ? "Artikel bearbeiten" : "Neuer Artikel"}</h2>
          <button type="button" class="icon" data-act="close">✕</button>
        </div>
        <div class="dialog-body grid">
          ${FIELDS.map((f) => `<label class="${f.wide ? "wide" : ""}">${f.label}${input(f)}</label>`).join("")}
        </div>
        <div class="dialog-actions">
          <span class="spacer"></span>
          <button type="button" data-act="close">Abbrechen</button>
          <button type="submit" class="primary">Speichern</button>
        </div>
      </form>`;
    dialog.querySelectorAll('[data-act="close"]').forEach((b) => (b.onclick = () => dialog.close()));
    dialog.querySelector("form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      const data = {};
      for (const f of FIELDS) {
        const el = ev.target.elements[f.key];
        const raw = el.value.trim();
        if (f.type === "number") data[f.key] = raw === "" ? null : Number(raw);
        else if (f.type === "int") data[f.key] = raw === "" ? 1 : parseInt(raw, 10);
        else data[f.key] = raw === "" ? null : raw;
      }
      if (!data.name) return this._toast("Bitte eine Bezeichnung angeben.");
      this._save(item?.id, data, true);
    });
    dialog.showModal();
    dialog.querySelector('input[name="name"]').focus();
  }

  async _save(itemId, data, fromEditDialog) {
    try {
      const saved = await this._hass.callWS(
        itemId
          ? { type: `${DOMAIN}/update`, item_id: itemId, ...data }
          : { type: `${DOMAIN}/create`, ...data }
      );
      if (fromEditDialog) this.shadowRoot.getElementById("edit").close();
      this._toast("Gespeichert.");
      await this._load();
      await this._openDetail(saved.id);
    } catch (err) {
      this._toast(`Speichern fehlgeschlagen: ${err.message || err}`);
    }
  }

  // ---------------------------------------------------------------- mail
  async _scanMail() {
    const btn = this.shadowRoot.getElementById("scan");
    btn.disabled = true;
    btn.textContent = "✉ Prüfe …";
    try {
      const res = await this._hass.callWS({ type: `${DOMAIN}/scan_email` });
      if (res.status === "busy") {
        this._toast("Abruf läuft bereits.");
      } else {
        const errors = (res.errors || []).map((e) => `${e.account}: ${e.error}`);
        const found = res.new_items
          ? `${res.new_items} neue Artikel erkannt – siehe „Zu prüfen“.`
          : "Keine neuen Einkäufe gefunden.";
        this._toast(
          errors.length
            ? `Fehler – ${errors.join(" · ")}`
            : res.remaining
              ? `${found} Noch ${res.remaining} ältere Mails – der Abruf läuft im Hintergrund weiter.`
              : found
        );
      }
      await this._load();
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "✉ E-Mails prüfen";
    }
  }

  async _openMailLog() {
    const dialog = this.shadowRoot.getElementById("maillog");
    let status;
    try {
      status = await this._hass.callWS({ type: `${DOMAIN}/mail_status` });
    } catch (err) {
      this._toast(`Fehler: ${err.message || err}`);
      return;
    }
    const last = status.last_result;
    dialog.innerHTML = `
      <div class="dialog-head">
        <h2>E-Mail-Import</h2>
        <button class="icon" data-act="close" title="Schließen">✕</button>
      </div>
      <div class="dialog-body">
        <div class="sub">Konten: ${esc(status.accounts.join(", ") || "–")}${status.scanning ? " · Abruf läuft …" : ""}</div>
        ${last ? `<div class="sub">Letzter Abruf: ${last.accounts
          .map((a) => `${esc(a.account)}: ${a.error ? `<span class="err">${esc(a.error)}</span>` : `${a.scanned} Mails geprüft, ${a.candidates} Kandidaten, ${a.new_items} neue Artikel${a.remaining ? `, noch ${a.remaining} offen` : ""}`}`)
          .join(" · ")}</div>` : ""}
        <h3>Zuletzt ausgewertete Mails</h3>
        ${status.log.length ? `<table class="log"><tbody>${status.log
          .map((l) => `<tr>
            <td class="nowrap">${this._date(l.mail_date)}</td>
            <td><div>${esc(l.subject)}</div><div class="sub">${esc(l.sender)}</div></td>
            <td>${esc(MAIL_RESULTS[l.result] || l.result)}${l.item_count ? ` (${l.item_count})` : ""}</td>
          </tr>`).join("")}</tbody></table>` : `<div class="sub">Noch keine Mails ausgewertet.</div>`}
      </div>`;
    dialog.querySelector('[data-act="close"]').onclick = () => dialog.close();
    dialog.showModal();
  }

  _toast(text) {
    const el = this.shadowRoot.getElementById("toast");
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => el.classList.remove("show"), 3500);
  }
}

const STYLE = `
  :host {
    display: block;
    height: 100%;
    background: var(--primary-background-color);
    color: var(--primary-text-color);
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
    --si-radius: var(--ha-card-border-radius, 12px);
  }
  .toolbar {
    display: flex; align-items: center; gap: 8px;
    height: var(--header-height, 56px); padding: 0 12px;
    background: var(--app-header-background-color, var(--primary-color));
    color: var(--app-header-text-color, white);
    border-bottom: var(--app-header-border-bottom, none);
    box-sizing: border-box;
  }
  .title { flex: 1; font-size: 20px; margin-left: 4px; }
  .content { padding: 16px; max-width: 1200px; margin: 0 auto; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .stat {
    background: var(--card-background-color); border-radius: var(--si-radius);
    padding: 12px 16px; box-shadow: var(--ha-card-box-shadow, none);
    border: 1px solid var(--divider-color); color: var(--secondary-text-color); font-size: 13px;
  }
  .stat span { display: block; font-size: 22px; color: var(--primary-text-color); margin-bottom: 2px; }
  #pending-stat { cursor: pointer; }
  .stat.warn span { color: var(--warning-color, #ff9800); }
  .filters { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }
  .filters input { flex: 1 1 260px; }
  input, select, textarea {
    font: inherit; padding: 8px 10px; border-radius: 8px;
    border: 1px solid var(--divider-color); background: var(--card-background-color);
    color: var(--primary-text-color); box-sizing: border-box;
  }
  textarea { resize: vertical; }
  button, .button {
    font: inherit; cursor: pointer; border-radius: 8px; padding: 8px 14px;
    border: 1px solid var(--divider-color); background: var(--card-background-color);
    color: var(--primary-text-color);
  }
  button.primary { background: var(--primary-color); color: var(--text-primary-color, white); border-color: transparent; }
  .toolbar button.primary { background: rgba(255,255,255,.18); }
  .hidden { display: none !important; }
  .bulk {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 10px 12px; margin-bottom: 12px; border-radius: var(--si-radius);
    background: rgba(255,152,0,.12);
  }
  .notice-actions { margin-top: 8px; }
  .notice-actions button.small { margin-left: 0; margin-right: 8px; }
  .err { color: var(--error-color, #db4437); }
  .nowrap { white-space: nowrap; }
  table.log td { font-size: 14px; }
  button.danger { color: var(--error-color, #db4437); }
  button.small { padding: 4px 10px; margin-left: 8px; }
  button.icon { border: none; background: none; padding: 4px 8px; font-size: 16px; }
  .list { background: var(--card-background-color); border-radius: var(--si-radius); border: 1px solid var(--divider-color); overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; }
  th.sel, td.sel { width: 28px; padding-right: 0; cursor: pointer; }
  td.sel input, th.sel input { width: 18px; height: 18px; margin: 0; cursor: pointer; }
  tr.selected td { background: rgba(var(--rgb-primary-color, 3,169,244), .10); }
  .bulk button[disabled] { opacity: .45; cursor: default; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--divider-color); vertical-align: top; }
  th { font-size: 12px; text-transform: uppercase; color: var(--secondary-text-color); font-weight: 500; }
  tbody tr { cursor: pointer; }
  tbody tr:hover { background: var(--secondary-background-color); }
  tbody tr:last-child td { border-bottom: none; }
  tr.status-disposed { opacity: .55; }
  .num { text-align: right; white-space: nowrap; }
  .icons { white-space: nowrap; color: var(--secondary-text-color); }
  .name { font-weight: 500; }
  label.check { display: flex; align-items: center; gap: 4px; font-size: 14px; white-space: nowrap; }
  tr.dup td:first-child { border-left: 3px solid var(--info-color, #039be5); padding-left: 9px; }
  tr.dup:not(.dup-last) td { border-bottom-style: dashed; }
  tr.dup-first td { border-top: 2px solid var(--divider-color, #ddd); }
  .badge.dup-badge { background: var(--info-color, #039be5); }
  .dup-info { color: var(--info-color, #039be5); font-weight: 500; }
  .dup-notice ul { margin: 6px 0; padding-left: 18px; }
  .sub { font-size: 13px; color: var(--secondary-text-color); }
  .badge { font-size: 11px; padding: 1px 6px; border-radius: 6px; margin-left: 6px; background: var(--warning-color, #ff9800); color: white; font-weight: 400; }
  .empty { padding: 32px; text-align: center; color: var(--secondary-text-color); }
  dialog {
    border: none; border-radius: var(--si-radius); padding: 0; width: min(720px, 96vw);
    background: var(--card-background-color); color: var(--primary-text-color);
    box-shadow: 0 8px 32px rgba(0,0,0,.3);
  }
  dialog::backdrop { background: rgba(0,0,0,.45); }
  .dialog-head { display: flex; align-items: center; padding: 16px 20px 0; }
  .dialog-head h2 { flex: 1; margin: 0; font-size: 20px; font-weight: 500; }
  .dialog-body { padding: 16px 20px; max-height: 70vh; overflow-y: auto; }
  .dialog-body h3 { font-size: 15px; margin: 20px 0 8px; }
  .dialog-actions { display: flex; gap: 8px; padding: 12px 20px 16px; border-top: 1px solid var(--divider-color); }
  .spacer { flex: 1; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .grid label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--secondary-text-color); }
  .grid label.wide { grid-column: 1 / -1; }
  @media (max-width: 600px) { .grid { grid-template-columns: 1fr; } }
  .row { display: grid; grid-template-columns: 140px 1fr; gap: 8px; padding: 6px 0; border-bottom: 1px solid var(--divider-color); }
  .row .label { color: var(--secondary-text-color); font-size: 13px; }
  .row a, .manuals a { color: var(--primary-color); word-break: break-all; }
  .notice { background: rgba(255,152,0,.12); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; }
  .manuals { list-style: none; padding: 0; margin: 0 0 8px; }
  .manuals li { display: flex; align-items: center; justify-content: space-between; padding: 4px 0; }
  .manual-add { display: flex; flex-wrap: wrap; gap: 8px; }
  .manual-add input { flex: 1 1 180px; }
  .toast {
    position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%) translateY(100px);
    background: #323232; color: white; padding: 10px 18px; border-radius: 8px;
    transition: transform .2s; z-index: 10; pointer-events: none;
  }
  .toast.show { transform: translateX(-50%) translateY(0); }
`;

customElements.define("smart-inventory-panel", SmartInventoryPanel);
