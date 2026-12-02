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

  // Auto-size the sandboxed message iframe
  const frame = $("iframe.mail-body");
  if (frame) {
    const fit = () => { try { frame.style.height = frame.contentDocument.documentElement.scrollHeight + 8 + "px"; } catch { /* cross-origin */ } };
    frame.addEventListener("load", () => { fit(); $$("img", frame.contentDocument).forEach((i) => i.addEventListener("load", fit)); });
    window.addEventListener("resize", fit);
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

  // Storage page: generate a Fernet-compatible key (url-safe base64 of 32 random bytes)
  const gen = $("#gen-key");
  if (gen) gen.addEventListener("click", () => {
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    const key = btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_");
    $("#key-view").value = key;
    const target = $("#s-storage_encryption_key"); if (target) target.value = key;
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
