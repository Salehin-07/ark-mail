(() => {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const body = document.body;

  // Mobile drawer
  const toggle = $("#menu-toggle"), scrim = $("#scrim");
  const setNav = (open) => {
    body.classList.toggle("nav-open", open);
    if (toggle) toggle.setAttribute("aria-expanded", String(open));
    if (scrim) scrim.hidden = !open;
  };
  if (toggle) toggle.addEventListener("click", () => setNav(!body.classList.contains("nav-open")));
  if (scrim) scrim.addEventListener("click", () => setNav(false));
  const closeMenus = (except) => $$("details.account-menu[open]").forEach((d) => { if (d !== except) d.open = false; });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { setNav(false); closeMenus(); } });
  document.addEventListener("click", (e) => closeMenus(e.target.closest("details.account-menu")));

  // Profile pictures sit on top of the initial letter. No picture means a 404: drop the image and the letter shows.
  const dropBroken = (img) => { if (img.classList.contains("photo") && img.complete && !img.naturalWidth) img.remove(); };
  document.addEventListener("error", (e) => { if (e.target.tagName === "IMG" && e.target.classList.contains("photo")) e.target.remove(); }, true);
  $$("img.photo").forEach(dropBroken);

  // Picking a profile picture: crop to a square and shrink it here, so only a few KB are uploaded and stored.
  const pick = $("#avatar-file"), pickData = $("#avatar-data"), preview = $("#avatar-preview"), note = $("#avatar-note");
  if (pick && pickData) pick.addEventListener("change", () => {
    const file = pick.files[0];
    if (!file) return;
    const url = URL.createObjectURL(file), img = new Image();
    img.onerror = () => { URL.revokeObjectURL(url); pickData.value = ""; if (note) note.textContent = "That file could not be read as a picture."; };
    img.onload = () => {
      const side = Math.min(img.naturalWidth, img.naturalHeight), sx = (img.naturalWidth - side) / 2, sy = (img.naturalHeight - side) / 2;
      let out = "";
      for (const size of [256, 192, 128]) {
        const c = document.createElement("canvas"); c.width = c.height = size;
        const ctx = c.getContext("2d");
        ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, size, size);
        ctx.drawImage(img, sx, sy, side, side, 0, 0, size, size);
        for (const type of ["image/webp", "image/jpeg"]) {
          for (let q = 0.85; q > 0.3 && !out; q -= 0.15) {
            const d = c.toDataURL(type, q);
            if (d.startsWith("data:" + type) && d.length * 0.75 < 38000) out = d;
          }
        }
        if (out) break;
      }
      URL.revokeObjectURL(url);
      pickData.value = out; pick.value = ""; // the shrunk copy is sent, not the original file
      if (!out) { if (note) note.textContent = "That picture is too detailed to shrink enough. Try another."; return; }
      if (preview) { let im = $("img", preview); if (!im) { im = document.createElement("img"); im.className = "photo"; im.alt = ""; preview.appendChild(im); } im.src = out; }
      if (note) note.textContent = "Looks good. Press Save picture.";
    };
    img.src = url;
  });

  // Localise timestamps
  const now = new Date();
  $$("time[data-ts]").forEach((el) => {
    const d = new Date(el.dataset.ts);
    if (isNaN(d)) return;
    const sameDay = d.toDateString() === now.toDateString();
    const sameYear = d.getFullYear() === now.getFullYear();
    let opts;
    if (el.dataset.long) opts = { dateStyle: "medium", timeStyle: "short" };
    else if (sameDay) opts = { hour: "numeric", minute: "2-digit" };
    else if (sameYear) opts = { month: "short", day: "numeric" };
    else opts = { year: "numeric", month: "numeric", day: "numeric" };
    el.textContent = d.toLocaleString(undefined, opts);
    el.title = d.toLocaleString();
  });

  // Unread markers live in this browser only; the server stores no read state.
  const KEY = "arkmail:read:" + (body.dataset.user || "");
  const readSet = () => { try { return new Set(JSON.parse(localStorage.getItem(KEY) || "[]")); } catch { return new Set(); } };
  const saveSet = (s) => { try { localStorage.setItem(KEY, JSON.stringify([...s].slice(-2000))); } catch { /* storage unavailable */ } };
  const list = $(".msg-list[data-folder=inbox]");
  if (list) {
    const seen = readSet();
    $$(".msg-row", list).forEach((row) => { if (!seen.has(row.dataset.id)) row.classList.add("unread"); });
  }
  const article = $("article.message[data-folder=inbox]");
  if (article) { const s = readSet(); s.add(article.dataset.id); saveSet(s); }

  // Fit the sandboxed message iframe: grow to the content's height and shrink wide (desktop-width) emails to the screen.
  // Re-measured whenever anything loads or resizes, because images and fonts change the height after first paint.
  const frame = $("iframe.mail-body");
  if (frame) {
    const frameDoc = () => { try { return frame.contentDocument; } catch { return null; } };
    const fit = () => {
      const doc = frameDoc();
      const wrap = doc && doc.getElementById("ark-wrap");
      if (!wrap) return;
      doc.documentElement.style.overflow = "hidden";
      wrap.style.transform = ""; wrap.style.width = "";
      frame.style.height = "1px"; // so scrollHeight reports the content, not the old frame
      const avail = frame.clientWidth;
      const natural = Math.max(doc.documentElement.scrollWidth, wrap.scrollWidth);
      let h;
      if (natural > avail + 1 && avail > 0) {
        const r = avail / natural;
        wrap.style.width = natural + "px"; wrap.style.transformOrigin = "0 0"; wrap.style.transform = `scale(${r})`;
        h = wrap.getBoundingClientRect().height;
      } else {
        h = doc.documentElement.scrollHeight;
      }
      frame.style.height = Math.max(24, Math.ceil(h)) + 4 + "px";
    };
    let raf = 0;
    const later = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(fit); };
    const start = () => {
      const doc = frameDoc();
      if (frame.classList.contains("simple")) { // plain mail: use the app's own colours
        const cs = getComputedStyle(document.body), accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
        doc.documentElement.style.color = cs.color; doc.body.style.fontFamily = cs.fontFamily;
        if (accent) $$("a", doc).forEach((a) => { a.style.color = accent; });
      }
      fit();
      doc.addEventListener("load", later, true); doc.addEventListener("error", later, true); // every image, as it arrives
      const win = frame.contentWindow;
      if (win && win.ResizeObserver) new win.ResizeObserver(later).observe(doc.getElementById("ark-wrap"));
      if (doc.fonts && doc.fonts.ready) doc.fonts.ready.then(later);
      [150, 600, 1500, 4000].forEach((t) => setTimeout(fit, t));
    };
    // Start as soon as the message document is parsed. Waiting for the frame's own "load" event is wrong: it
    // waits for every image, so one slow tracking pixel would leave the frame at its small default size.
    let started = false;
    const tryStart = () => {
      const doc = frameDoc();
      if (started || !doc || doc.readyState === "loading" || !doc.getElementById("ark-wrap")) return started;
      started = true; start(); return true;
    };
    if (!tryStart()) {
      const timer = setInterval(() => { if (tryStart()) clearInterval(timer); }, 30);
      setTimeout(() => clearInterval(timer), 20000);
    }
    frame.addEventListener("load", () => { if (tryStart()) later(); });
    let w = frame.clientWidth;
    window.addEventListener("resize", () => { if (frame.clientWidth !== w) { w = frame.clientWidth; later(); } });
  }

  // Compose
  $$("[data-toggle]").forEach((b) => b.addEventListener("click", () => {
    const row = $(b.dataset.toggle); row.hidden = !row.hidden; if (!row.hidden) $("input", row).focus();
  }));
  const files = $("#f-files"), fileList = $("#file-list");
  if (files) files.addEventListener("change", () => {
    fileList.replaceChildren(...[...files.files].map((f) => {
      const li = document.createElement("li"); li.textContent = `${f.name} (${Math.max(1, Math.round(f.size / 1024))} KB)`; return li;
    }));
  });
  const compose = $("form.compose");
  if (compose) {
    compose.addEventListener("submit", () => { const b = $("#send-btn"); b.disabled = true; b.textContent = "Sending…"; });
    compose.addEventListener("keydown", (e) => { if ((e.ctrlKey || e.metaKey) && e.key === "Enter") compose.requestSubmit(); });
  }

  // Destructive buttons: first tap arms, second tap confirms. No browser dialogs.
  $$("button[data-confirm]").forEach((btn) => {
    const label = btn.innerHTML; let timer;
    btn.addEventListener("click", (e) => {
      if (btn.classList.contains("armed")) return;
      e.preventDefault(); btn.classList.add("armed"); btn.textContent = btn.dataset.confirm;
      timer = setTimeout(() => { btn.classList.remove("armed"); btn.innerHTML = label; }, 4000);
    });
    btn.addEventListener("blur", () => { clearTimeout(timer); btn.classList.remove("armed"); btn.innerHTML = label; });
  });

  // PWA: service worker + install entry in the account menu
  if ("serviceWorker" in navigator && (location.protocol === "https:" || location.hostname === "localhost")) {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  }
  let deferred;
  const installBtn = $("#install-app");
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); deferred = e; if (installBtn) installBtn.hidden = false; });
  if (installBtn) installBtn.addEventListener("click", async () => {
    if (!deferred) return; deferred.prompt(); await deferred.userChoice; deferred = null; installBtn.hidden = true;
  });
  window.addEventListener("appinstalled", () => { if (installBtn) installBtn.hidden = true; });
})();
