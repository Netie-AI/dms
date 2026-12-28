/*! Netie bar 1.2.1 | SPDX-License-Identifier: Apache-2.0
 *  The Netie tile at the top left of every app, and the menu of the other apps behind it.
 *
 *    <script src="/netie-bar.js" defer></script>
 *    <netie-switch here="dms" src="/suite.json" name="DMS">what stands there when there is nothing to switch to</netie-switch>
 *
 *  here   the id of this app: crew, dms, airgpt, deck, meet, track or vault
 *  src    the list, from this app's own server
 *  name   words beside the tile (may be left out)
 *  look   light or dark (left out: as the system says)
 *
 *  An app whose session goes in a header leaves src out and reads the list itself: el.read = () => a promise of the list; el.refresh().
 *  el.apps                     the apps that are shown, checked
 *  el.jobAddress(text, ref)    the address that opens Crew's box with this text in it and a link back to ref (left out: this page
 *                              without its ?). "" when there is no Crew. It only makes an address.
 *  "change"                    this event says that el.apps is there or has changed
 *
 *  The list is docs/SUITE.md of Netie Crew: {"apps": [{id, name, url, about, up, needs}]}. With fewer than two apps
 *  nothing is drawn and what is inside the element stands there. Text goes in as text nodes only, an address is http or
 *  https without a sign-in, a ? or a #, and no session or token is passed on.
 *  It draws in its own shadow root: nothing of the page is touched. Change it in Netie Crew, never in a copy.
 */
(() => {
  "use strict";
  const VERSION = "1.2.1", TAG = "netie-switch", KEPT = "netie:switch";
  if (!globalThis.customElements || customElements.get(TAG)) return;

  /* ---- the seven apps. An id that is not here is not shown ---- */
  const APPS = {
    crew: ["Crew", "M8.5 6a2.7 2.7 0 1 0 0 5.4a2.7 2.7 0 0 0 0-5.4M3.5 18.5c.4-2.8 2.3-4.2 5-4.2s4.6 1.4 5 4.2M16 7.2a2.3 2.3 0 0 1 0 4.5M16.8 14.6c2 .3 3.3 1.6 3.7 3.9"],
    dms: ["DMS", "M4 20h16M6.5 16.5V12M12 16.5V5M17.5 16.5V9"],
    airgpt: ["AirGPT", "M4 5.5h16v11H11l-4 3.5v-3.5H4zM8.5 11h.01M12 11h.01M15.5 11h.01"],
    deck: ["Deck Studio", "M3.5 5h17M5 5v10.5h14V5M12 15.500v4M9 19.500h6M8.500 12l2.500-2.500 2 2 2.500-3"],
    meet: ["Meetings", "M12 4a2.6 2.6 0 0 0-2.6 2.6v4.8a2.6 2.6 0 0 0 5.2 0V6.6A2.6 2.6 0 0 0 12 4M6.5 11.5a5.5 5.5 0 0 0 11 0M12 17v3"],
    track: ["Tracker", "M6 20.500V4.500M6 5.500h11.500l-2.500 3.500 2.500 3.500H6"],
    vault: ["OpenVault", "M5 10.5h14v9H5zM8 10.5V8a4 4 0 0 1 8 0v2.5M12 14v2.5"],
  };
  const WORDS = {
    en: { apps: "Netie apps", down: "Not answering", needs: (n) => (n === 1 ? "1 needs you" : `${n} need you`), wait: "Loading" },
    zh: { apps: "Netie \u5e94\u7528", down: "\u6ca1\u6709\u56de\u5e94", needs: (n) => `${n} \u4ef6\u7b49\u4f60\u5904\u7406`, wait: "\u6b63\u5728\u8bfb\u53d6" },
  };
  const MOST_BYTES = 65536, MOST_APPS = 20, MOST_TEXT = 4000, FRESH_MS = 60000;

  /* ---- the list, checked again here: a list is only data ---- */
  const words = (value, most) => typeof value !== "string" ? "" : [...value.slice(0, 400).replace(/[\p{C}\p{Zl}\p{Zp}\s]+/gu, " ").trim()].slice(0, most).join("");
  function address(value) {
    if (typeof value !== "string" || value.length > 300 || !/^https?:\/\/[^\s\\@?#"'<>`{}|^]+$/i.test(value)) return "";
    try { const to = new URL(value); return /^https?:$/.test(to.protocol) && to.hostname && !to.username && !to.password ? to.href : ""; } catch { return ""; }
  }
  function checked(list, here) {
    const out = [], seen = new Set(), given = Array.isArray(list?.apps) ? list.apps.slice(0, MOST_APPS) : [];
    for (const app of given) {
      const id = typeof app?.id === "string" && Object.hasOwn(APPS, app.id) ? app.id : "", url = id && address(app.url);
      if (!url || seen.has(id)) continue;
      seen.add(id);
      out.push({ id, url, name: words(app.name, 40) || APPS[id][0], about: words(app.about, 80), here: id === here, down: app.up === false, needs: Number.isSafeInteger(app.needs) && app.needs > 0 ? app.needs : 0 });
    }
    /* Somebody who came in by another name of the same machine (its number, a cable) goes on by that name. */
    const mine = out.find((a) => a.here), home = mine && new URL(mine.url).hostname;
    if (home && home !== location.hostname && /^https?:$/.test(location.protocol)) for (const app of out) {
      const to = new URL(app.url); if (to.hostname !== home) continue;
      to.protocol = location.protocol; to.hostname = location.hostname; app.listed = app.url; app.url = to.href;
    }
    return out;
  }
  async function read(src) {
    const at = new URL(src, document.baseURI);
    if (at.origin !== location.origin) throw new Error("the list has to come from this app's own server");
    const stop = new AbortController(), late = setTimeout(() => stop.abort(), 8000);
    try {
      const res = await fetch(at, { credentials: "same-origin", redirect: "error", headers: { accept: "application/json" }, signal: stop.signal });
      if (!res.ok || !res.body) throw new Error("no list (" + res.status + ")");
      const reader = res.body.getReader(), parts = []; let size = 0;
      for (;;) { const { done, value } = await reader.read(); if (done) break; size += value.length; if (size > MOST_BYTES) throw new Error("the list is too long"); parts.push(value); }
      const all = new Uint8Array(size); let n = 0; for (const p of parts) { all.set(p, n); n += p.length; }
      return JSON.parse(new TextDecoder().decode(all));
    } catch (e) { stop.abort(); throw e; } finally { clearTimeout(late); }
  }

  /* ---- drawing ---- */
  const SVG = "http://www.w3.org/2000/svg";
  function make(tag, props = {}, ...kids) {
    const el = ["svg", "path"].includes(tag) ? document.createElementNS(SVG, tag) : document.createElement(tag);
    for (const [k, v] of Object.entries(props)) if (v !== null && v !== false) el.setAttribute(k, v === true ? "" : String(v));
    el.append(...kids.filter((k) => k !== null)); return el;
  }
  const line = (d, cls = "ico") => make("svg", { viewBox: "0 0 24 24", class: cls, "aria-hidden": "true" }, make("path", { d }));
  /* The logo of Netie. */
  const tile = () => make("svg", { viewBox: "0 0 512 512", class: "tile", "aria-hidden": "true" }, make("path", { class: "field", d: "M0 0H512V512H0Z" }),
    make("path", { class: "n", d: "M176 352V160H220V194.4C235.5 168 263 154 293.4 154C345.8 154 376 188 376 246.1V352H330V252.3C330 214.9 312 196 282.1 196C244.4 196 222 224 222 262V352Z" }));

  /* The tokens of Netie Crew (CortexOS/crew/ui/look.css); tests/test_crew_suite_bar.py compares them. */
  const LIGHT = { ink: "#1a1d1c", mute: "#646b69", lift: "#fff", raise: "#f3f5f4", "line-2": "#d8dcda", fill: "#0d6b5c", "on-fill": "#fff", main: "#0d6b5c", "ask-dot": "#f5b041", scrim: "rgb(14 24 21 / .3)", shade: "rgb(20 28 25 / .18)" };
  const DARK = { ink: "#eceeed", mute: "#9aa19f", lift: "#1c201f", raise: "#212524", "line-2": "#363c3a", fill: "#117564", "on-fill": "#fff", main: "#5cc9b2", "ask-dot": "#f5b041", scrim: "rgb(2 8 6 / .55)", shade: "rgb(0 0 0 / .6)" };
  const set = (tokens) => Object.entries(tokens).map(([k, v]) => `--nb-${k}: ${v};`).join(" ");
  /* A row under the mouse, or reached by a key. A finger fills none: there the green tile and the tick say which app this is. */
  const lit = (row) => `${row} { background: var(--nb-fill); color: var(--nb-on-fill); } ${row} .box { background: rgb(255 255 255 / .16); color: inherit; } ${row} :is(.say, .ico) { color: inherit; }`;
  const CSS = `
    :host { display: contents; } :host([data-on]) { display: inline-flex; min-width: 0; max-width: 100%; vertical-align: middle; } :host([hidden]) { display: none !important; }
    .root { all: initial; visibility: inherit; pointer-events: inherit; position: relative; display: inline-flex; flex: 0 1 auto; min-width: 0; max-width: 100%; ${set(LIGHT)}
      color: var(--nb-ink); font: 400 14px/1.4 "Inter Crew", Inter, -apple-system, "PingFang SC", "Microsoft YaHei UI", "Noto Sans CJK SC", system-ui, sans-serif; letter-spacing: -.006em; -webkit-font-smoothing: antialiased; }
    @media (prefers-color-scheme: dark) { :host(:not([look="light"])) .root { ${set(DARK)} } }
    :host([look="dark"]) .root { ${set(DARK)} }
    @media (prefers-contrast: more) { .root { --nb-mute: var(--nb-ink); --nb-line-2: var(--nb-ink); } }
    *, ::before, ::after { box-sizing: border-box; } [hidden] { display: none !important; }
    .tile { display: block; flex: none; width: var(--netie-switch-size, 28px); height: var(--netie-switch-size, 28px); } .field { fill: #0d6b5c; } .n { fill: #faf8f4; }
    .ico { display: block; flex: none; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
    .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
    button, a { -webkit-tap-highlight-color: transparent; touch-action: manipulation; }

    .open { position: relative; display: inline-flex; align-items: center; min-width: 0; margin: 0; padding: 0; border: 0; border-radius: 4px; background: none; color: inherit; font: inherit; font-size: 15px; font-weight: 500; line-height: 1.2; letter-spacing: -.01em; cursor: pointer; }
    .open:focus-visible { outline: 2px solid var(--nb-main); outline-offset: 3px; } .open:active .tile { transform: scale(.96); }
    /* In a tight row the tile stays whole and the rest is cut off here: nothing lies on what stands beside it. */
    .rest { display: flex; align-items: center; min-width: 0; overflow: hidden; } .name { min-width: 0; margin-left: 10px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .rest .ico { width: 14px; height: 14px; margin-left: 6px; color: var(--nb-mute); }
    .mark { position: relative; flex: none; } .dot { position: absolute; right: -3px; top: -3px; width: 9px; height: 9px; border-radius: 50%; background: var(--nb-ask-dot); }

    .layer { position: fixed; inset: 0; width: 100%; height: 100%; max-width: none; max-height: none; margin: 0; padding: 0; border: 0; background: none; color: inherit; overflow: hidden; touch-action: none; z-index: 2147483647; }
    .menu { position: absolute; width: 268px; max-width: calc(100vw - 16px); max-height: min(80vh, 560px); padding: 6px; overflow: auto; overscroll-behavior: contain; touch-action: pan-y; border-radius: 12px; background: var(--nb-lift); box-shadow: 0 0 0 1px var(--nb-line-2), 0 12px 32px -8px var(--nb-shade); opacity: 0; transform: scale(.97); transform-origin: 0 0; transition: opacity 120ms linear, transform 180ms cubic-bezier(.2, .7, .2, 1); scrollbar-width: thin; }
    .is-open .menu { opacity: 1; transform: none; } .menu:focus { outline: 0; }
    .row { position: relative; display: flex; align-items: center; gap: 12px; width: 100%; min-height: 40px; margin: 0; padding: 5px 10px 5px 6px; border: 0; border-radius: 8px; background: none; color: inherit; font: inherit; text-align: left; text-decoration: none; cursor: pointer; }
    .row:focus { outline: 2px solid transparent; outline-offset: -2px; }
    .box { display: grid; place-items: center; flex: none; width: 28px; height: 28px; border-radius: 7px; background: var(--nb-raise); } .box .ico { width: 17px; height: 17px; }
    .what { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
    .say { flex: none; color: var(--nb-mute); font-size: 12px; } .row > .ico { width: 16px; height: 16px; }
    .count { flex: none; min-width: 20px; padding: 0 6px; border-radius: 99px; background: var(--nb-ask-dot); color: #2a1a00; font-size: 12px; font-weight: 500; line-height: 18px; text-align: center; font-variant-numeric: tabular-nums; }
    .is-here .box { background: var(--nb-fill); color: var(--nb-on-fill); } .is-down, .is-down .box { color: var(--nb-mute); }
    ${lit(".row:focus-visible")} @media (pointer: fine) { ${lit(".row:focus")} }
    .bone { height: 28px; margin: 6px; border-radius: 7px; background: var(--nb-raise); }

    @media (pointer: coarse), (max-width: 760px) {
      .row { min-height: 48px; } .open::after { content: ""; position: absolute; left: 50%; top: 50%; width: max(100%, 44px); height: max(100%, 44px); transform: translate(-50%, -50%); }
    }
    @media (max-width: 760px) {
      .layer { background: transparent; transition: background 180ms linear; } .layer.is-open { background: var(--nb-scrim); }
      .menu { left: 0 !important; right: 0; top: auto !important; bottom: 0; width: 100%; max-width: none; max-height: 80vh; max-height: 80dvh; padding: 10px 10px calc(10px + env(safe-area-inset-bottom)); border-radius: 18px 18px 0 0; opacity: 1; transform: translateY(100%); transition: transform 240ms cubic-bezier(.2, .7, .2, 1); }
      .row { min-height: 52px; font-size: 15px; } .box { width: 32px; height: 32px; } .box .ico { width: 19px; height: 19px; }
    }
    @media (prefers-reduced-motion: reduce) { .menu, .layer { transition: none !important; } .open:active .tile { transform: none; } }
    @media print { .root { display: none; } }`;
  /* A sheet made by a script passes a page policy without 'unsafe-inline'. An old browser gets a style element. */
  let sheet = null; try { sheet = new CSSStyleSheet(); sheet.replaceSync(CSS); } catch { sheet = null; }
  const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

  class NetieSwitch extends HTMLElement {
    static observedAttributes = ["here", "src", "name", "look", "lang"];
    static version = VERSION;
    #root; #button; #layer; #menu; #slot; #apps = []; #at = 0; #busy = null; #ready = false; #typed = ""; #typedAt = 0; #live = false; #wide = 0; #drawn = ""; #told = "[]";

    constructor() {
      super();
      const shadow = this.attachShadow({ mode: "open" });
      if (sheet && "adoptedStyleSheets" in shadow) shadow.adoptedStyleSheets = [sheet]; else shadow.append(make("style", {}, CSS));
      this.#slot = make("slot");
      this.#button = make("button", { type: "button", class: "open", part: "button", "aria-haspopup": "menu", "aria-expanded": "false" });
      this.#menu = make("div", { class: "menu", role: "menu", tabindex: "-1" });
      this.#layer = make("div", { class: "layer", hidden: true, popover: "manual" }, this.#menu);
      this.#root = make("div", { class: "root", hidden: true }, this.#button, this.#layer);
      shadow.append(this.#root, this.#slot);
      this.#button.addEventListener("click", () => (this.#isOpen ? this.close() : this.open()));
      this.#button.addEventListener("keydown", (e) => { if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); e.stopPropagation(); this.open(e.key === "ArrowUp" ? -1 : 0); } });
      this.#layer.addEventListener("click", (e) => { e.stopPropagation(); if (e.target === this.#layer) this.close(); });   /* a press beside the menu only shuts it */
      this.#layer.addEventListener("contextmenu", (e) => { if (!e.target.closest("a")) e.preventDefault(); });
      this.#menu.addEventListener("keydown", (e) => this.#key(e));
    }
    connectedCallback() {
      this.#live = true;
      try { if (localStorage.getItem(KEPT) === "1") this.#show(true); } catch { /* a private window */ }   /* the tile stands there at once, so nothing moves when the list comes */
      this.refresh();
      document.addEventListener("visibilitychange", this.#seen); addEventListener("resize", this.#drop);
    }
    disconnectedCallback() { this.#live = false; document.removeEventListener("visibilitychange", this.#seen); removeEventListener("resize", this.#drop); this.close(false); }
    attributeChangedCallback(name, was, now) { if (!this.#live || was === now) return; if (name === "src" || name === "here") { this.#at = 0; this.refresh(); } else if (this.#ready) this.#face(); }

    get #isOpen() { return !this.#layer.hidden && this.#button.getAttribute("aria-expanded") === "true"; }
    get #say() { return WORDS[(this.closest("[lang]")?.getAttribute("lang") || "").toLowerCase().startsWith("zh") ? "zh" : "en"]; }
    #seen = () => { if (!document.hidden && Date.now() - this.#at > FRESH_MS) this.refresh(); };
    /* A phone's keyboard that goes away makes the window taller: the menu stays. Another width shuts it. */
    #drop = () => { if (this.#isOpen) { if (innerWidth !== this.#wide) this.close(false); else this.#place(); } };

    /* Reads the list again. The apps that are shown stay when it cannot be read. */
    refresh() {
      const src = this.getAttribute("src"), own = typeof this.read === "function" ? this.read : null; if (!src && !own) return Promise.resolve();
      return this.#busy ??= (own ? Promise.resolve().then(own) : read(src)).then((list) => { this.#apps = checked(list, this.getAttribute("here")); this.#at = Date.now(); }, (e) => { console.warn("netie-switch: " + e.message); if (!this.#at) this.#apps = []; })
        .then(() => { this.#busy = null; if (!this.#live) return; const many = this.#apps.length > 1; this.#show(many); try { if (many) localStorage.setItem(KEPT, "1"); else if (this.#at) localStorage.removeItem(KEPT); } catch { /* a private window */ } if (this.#isOpen) this.#rows();
          const now = JSON.stringify(this.#apps); if (now !== this.#told) { this.#told = now; this.dispatchEvent(new Event("change")); } });
    }
    get apps() { return this.#apps.map((a) => ({ ...a })); }
    jobAddress(text, ref) {
      const crew = this.#apps.find((a) => a.id === "crew"), mine = this.#apps.find((a) => a.here), what = typeof text === "string" ? [...text.trim()].slice(0, MOST_TEXT).join("") : "";
      if (!crew || crew.here || !what) return "";
      let back = ""; try {   /* Crew takes a link back to an app of its list only, so this app goes by the name that Crew knows */
        const at = new URL(ref ?? location.pathname + location.hash, location.href), known = at.origin === location.origin && mine ? new URL((!crew.listed && mine.listed) || mine.url).origin : at.origin;
        if (/^https?:$/.test(at.protocol)) back = known + at.pathname + at.search + at.hash;
      } catch { /* no way back */ }
      return crew.url + "#/jobs?new=" + encodeURIComponent(what) + "&from=" + encodeURIComponent(this.getAttribute("here") || "") + (back ? "&ref=" + encodeURIComponent(back) : "");
    }
    #show(on) {
      if (!on && this.#isOpen) this.close(false);
      this.#ready = on; this.toggleAttribute("data-on", on); this.#root.hidden = !on; this.#slot.hidden = on; if (on) this.#face();
    }
    #face() {
      const name = words(this.getAttribute("name"), 40), waits = this.#apps.reduce((n, a) => n + (a.here ? 0 : a.needs), 0), say = this.#say;
      const arrow = line("M8 10l4 4 4-4"); arrow.setAttribute("part", "arrow");
      this.#button.replaceChildren(make("span", { class: "mark" }, tile(), waits ? make("i", { class: "dot" }) : null), make("span", { class: "rest" }, name ? make("span", { class: "name", part: "name" }, name) : null, arrow));
      this.#button.setAttribute("aria-label", [name, say.apps, waits ? say.needs(waits) : ""].filter(Boolean).join(", ")); if (!name) this.#button.setAttribute("title", say.apps); else this.#button.removeAttribute("title");
      this.#menu.setAttribute("aria-label", say.apps);
    }

    /* ---- the menu ---- */
    #row(app) {
      const say = this.#say, state = app.down && !app.here ? say.down : "", el = make(app.here ? "button" : "a", { class: "row" + (app.here ? " is-here" : state ? " is-down" : ""), role: app.here ? "menuitemradio" : "menuitem", "aria-checked": app.here ? "true" : null, type: app.here ? "button" : null, href: app.here ? null : app.url, target: app.here ? null : "_top", rel: app.here ? null : "noreferrer", tabindex: "-1", title: app.about || null, "data-id": app.id },
        make("span", { class: "box" }, line(APPS[app.id][1])), make("span", { class: "what" }, app.name), state ? make("span", { class: "say" }, state) : null,
        app.needs ? make("span", { class: "count", "aria-hidden": "true" }, app.needs > 99 ? "99+" : String(app.needs)) : null, app.needs ? make("span", { class: "sr" }, say.needs(app.needs)) : null, app.here ? line("M5 12.5l4.5 4.5L19 7.5") : null);
      el.addEventListener("click", () => { if (app.here) this.close(); else setTimeout(() => this.close(false)); });
      el.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") el.focus({ preventScroll: true }); });
      return el;
    }
    #rows() {
      const had = this.shadowRoot.activeElement, now = JSON.stringify(this.#apps) + this.#say.apps; if (now === this.#drawn) return; this.#drawn = now;
      this.#menu.replaceChildren(...(this.#apps.length ? this.#apps.map((a) => this.#row(a)) : [make("div", { role: "status", "aria-label": this.#say.wait }, make("div", { class: "bone" }), make("div", { class: "bone" }), make("div", { class: "bone" }))]));
      if (had && had !== this.#button) (this.#all().find((r) => r.dataset.id === had.dataset.id) || this.#first()).focus({ preventScroll: true });
    }
    #all() { return [...this.#menu.querySelectorAll(".row")]; }
    #first() { return this.#menu.querySelector(".is-here") || this.#all()[0] || this.#menu; }
    open(at = 0) {
      if (!this.#ready || this.#isOpen) return;
      this.#layer.hidden = false; try { this.#layer.showPopover?.(); } catch { /* it was still going away */ }
      this.#button.setAttribute("aria-expanded", "true"); this.#wide = innerWidth; this.#rows(); this.#place();
      this.#menu.getBoundingClientRect(); this.#layer.classList.add("is-open");
      (at === -1 ? this.#all().at(-1) : this.#first())?.focus({ preventScroll: true });
      this.refresh();
    }
    #place() {   /* under the tile, and never past an edge */
      const r = this.#button.getBoundingClientRect(), s = this.#menu.style, W = this.#menu.offsetWidth, H = this.#menu.offsetHeight, below = r.bottom + 8, above = r.top - H - 8;
      s.left = Math.max(8, Math.min(r.left - 6, innerWidth - W - 8)) + "px"; s.top = Math.max(8, below + H <= innerHeight - 8 || above < 8 ? Math.min(below, innerHeight - H - 8) : above) + "px";
    }
    close(focus = true) {
      if (!this.#isOpen) return;
      this.#button.setAttribute("aria-expanded", "false"); this.#layer.classList.remove("is-open"); if (focus) this.#button.focus({ preventScroll: true });
      const end = () => { if (this.#button.getAttribute("aria-expanded") === "true") return; try { this.#layer.hidePopover?.(); } catch { /* it is gone already */ } this.#layer.hidden = true; };
      if (calm() || !this.isConnected) end(); else setTimeout(end, 200);
    }
    #key(e) {
      const all = this.#all(), at = all.indexOf(this.shadowRoot.activeElement), to = (n) => all[(n + all.length) % all.length]?.focus(), k = e.key;
      e.stopPropagation();   /* the page has keys of its own */
      if (k === "Tab") return this.close();
      if (k === "ArrowDown") to(at + 1); else if (k === "ArrowUp") to(at < 0 ? -1 : at - 1); else if (k === "Home") to(0); else if (k === "End") to(-1); else if (k === "Escape") this.close();
      else if (k === " ") this.shadowRoot.activeElement?.click();
      else if (k.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) { this.#typed = e.timeStamp - this.#typedAt > 700 ? k : this.#typed + k; this.#typedAt = e.timeStamp; all.find((r) => r.querySelector(".what").textContent.toLowerCase().startsWith(this.#typed.toLowerCase()))?.focus(); } else return;
      e.preventDefault();
    }
  }
  customElements.define(TAG, NetieSwitch);
})();
