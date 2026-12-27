/* NEXUS front-end behaviour. No inline scripts anywhere (strict CSP): everything is wired through data-* attributes. */
(function () {
  "use strict";
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";

  // ---- toasts (server flashes are rendered as .toast elements) ----
  $$(".toast").forEach(function (t) { setTimeout(function () { t.style.opacity = "0"; t.style.transition = "opacity .4s"; setTimeout(function () { t.remove(); }, 450); }, t.classList.contains("error") ? 9000 : 5000); });

  // ---- mobile menu ----
  var menu = $("[data-menu]");
  if (menu) menu.addEventListener("click", function () { $(".side").classList.toggle("open"); });

  // ---- confirmation dialogs: <form data-confirm="Are you sure?"> ----
  var dlg = $("#confirm-dialog");
  $$("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (form.dataset.confirmed) return;
      e.preventDefault();
      if (!dlg || !dlg.showModal) { if (window.confirm(form.dataset.confirm)) { form.dataset.confirmed = "1"; form.submit(); } return; }
      $("#confirm-text").textContent = form.dataset.confirm;
      dlg.showModal();
      $("#confirm-yes").onclick = function () { dlg.close(); form.dataset.confirmed = "1"; form.submit(); };
      $("#confirm-no").onclick = function () { dlg.close(); };
    });
  });

  // ---- auto-submit filters ----
  $$("[data-autosubmit]").forEach(function (el) { el.addEventListener("change", function () { el.form.submit(); }); });

  // ---- tabs ----
  $$("[data-tabs]").forEach(function (bar) {
    var buttons = $$("[data-tab]", bar);
    function show(name) {
      buttons.forEach(function (b) { b.classList.toggle("active", b.dataset.tab === name); });
      $$(".tabpanel").forEach(function (p) { p.classList.toggle("active", p.id === "tab-" + name); });
      if (history.replaceState) history.replaceState(null, "", "#" + name);
    }
    buttons.forEach(function (b) { b.addEventListener("click", function () { show(b.dataset.tab); }); });
    var map = { participants: "people" };
    function fromHash() {
      var hash = (location.hash || "").slice(1), wanted = map[hash] || hash;
      show(buttons.some(function (b) { return b.dataset.tab === wanted; }) ? wanted : buttons[0].dataset.tab);
    }
    window.addEventListener("hashchange", fromHash);
    fromHash();
  });

  // ---- submit guard: disable buttons on submit, and RESET them when the page is restored from the back/forward cache ----
  function lock(form) {
    $$('button[type="submit"],input[type="submit"]', form).forEach(function (b) {
      b.dataset.label = b.textContent; b.disabled = true;
      if (b.dataset.busy) b.textContent = b.dataset.busy;
    });
  }
  function unlock() {
    $$('button[type="submit"][data-label]').forEach(function (b) { b.disabled = false; b.textContent = b.dataset.label; });
    var ov = $("#overlay"); if (ov) ov.classList.remove("show");
  }
  window.addEventListener("pageshow", function (e) { if (e.persisted) unlock(); });
  $$("form[data-guard]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (form.dataset.submitting) { e.preventDefault(); return; }
      if (e.defaultPrevented) return;
      form.dataset.submitting = "1";
      setTimeout(function () { lock(form); }, 0);
      var ov = $("#overlay");
      if (ov && form.dataset.overlay) { $("#overlay-text").textContent = form.dataset.overlay; ov.classList.add("show"); }
    });
  });

  // ---- drag & drop file zones ----
  $$("[data-dropzone]").forEach(function (zone) {
    var input = $("input[type=file]", zone), label = $("[data-filename]", zone);
    function show() { if (label) label.textContent = input.files.length ? Array.prototype.map.call(input.files, function (f) { return f.name + " (" + (f.size / 1048576).toFixed(1) + " MB)"; }).join(", ") : "No file chosen"; }
    input.addEventListener("change", show);
    ["dragenter", "dragover"].forEach(function (n) { zone.addEventListener(n, function (e) { e.preventDefault(); zone.classList.add("drag"); }); });
    ["dragleave", "drop"].forEach(function (n) { zone.addEventListener(n, function (e) { e.preventDefault(); zone.classList.remove("drag"); }); });
    zone.addEventListener("drop", function (e) { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; show(); } });
  });

  // ---- copy buttons ----
  $$("[data-copy]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var src = document.getElementById(btn.dataset.copy);
      if (!src) return;
      var text = src.value !== undefined ? src.value : src.textContent;
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () { btn.textContent = "Copied"; }, function () { src.select && src.select(); btn.textContent = "Press Ctrl+C"; });
    });
  });

  // ---- processing status polling on the meeting page ----
  var poll = $("[data-status-url]");
  if (poll) {
    var timer = setInterval(function () {
      fetch(poll.dataset.statusUrl, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (r) {
          // Signed out or meeting deleted: polling can never succeed, so stop and reload once.
          if (r.redirected || r.status === 401 || r.status === 403 || r.status === 404) { clearInterval(timer); location.reload(); return null; }
          if (!r.ok) throw new Error("status " + r.status);
          return r.json();
        })
        .then(function (d) {
          if (!d) return;
          var label = $("[data-status-label]");
          if (label) label.textContent = d.status === "transcribing" ? "Transcribing the recording…" : "Analyzing the meeting…";
          if (!d.busy) { clearInterval(timer); location.reload(); }
        }).catch(function () { /* transient network error: keep polling */ });
    }, 3000);
  }

  // ---- chat widgets ----
  $$("[data-chat]").forEach(function (box) {
    var log = $(".chat-log", box), form = $("form", box), input = $("input[name=message]", box), url = box.dataset.chat;
    log.scrollTop = log.scrollHeight;
    function add(role, text) { var d = document.createElement("div"); d.className = "msg " + role; d.textContent = text; log.appendChild(d); log.scrollTop = log.scrollHeight; return d; }
    $$("[data-suggest]", box).forEach(function (b) { b.addEventListener("click", function () { input.value = b.dataset.suggest; form.requestSubmit ? form.requestSubmit() : form.submit(); }); });
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var q = input.value.trim(); if (!q) return;
      add("user", q); input.value = ""; input.disabled = true;
      var pending = add("assistant typing", "Thinking…");
      fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" }, body: JSON.stringify({ message: q }) })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) { pending.remove(); if (res.ok && res.d.answer) add("assistant", res.d.answer); else add("assistant error", res.d.error || "The assistant could not answer."); })
        .catch(function () { pending.remove(); add("assistant error", "Network error. Please try again."); })
        .then(function () { input.disabled = false; input.focus(); });
    });
  });

  // ---- charts (data comes from data-chart attributes; Chart.js is bundled locally) ----
  if (window.Chart) {
    var palette = ["#7454ff", "#72e0b9", "#f5b66b", "#59a5ff", "#ff7a9a", "#a65bff", "#9bd75c", "#e8edf7"];
    Chart.defaults.color = "#7f8ba2"; Chart.defaults.borderColor = "#182035"; Chart.defaults.font.family = "system-ui,sans-serif";
    $$("canvas[data-chart]").forEach(function (canvas) {
      var cfg; try { cfg = JSON.parse(canvas.dataset.chart); } catch (e) { return; }
      if (!cfg.labels || !cfg.labels.length) { canvas.parentNode.innerHTML = '<div class="empty small">No data for this period yet.</div>'; return; }
      var round = cfg.type === "doughnut" || cfg.type === "pie";
      new Chart(canvas, {
        type: cfg.type || "bar",
        data: { labels: cfg.labels, datasets: [{ label: cfg.label || "", data: cfg.values, backgroundColor: round ? palette : (cfg.type === "line" ? "#7454ff33" : "#7454ffcc"), borderColor: round ? "#0a0f19" : "#a65bff", borderWidth: round ? 2 : 2, fill: cfg.type === "line", tension: .3, borderRadius: cfg.type === "bar" ? 6 : 0 }] },
        options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: round, position: "bottom" } }, scales: round ? {} : { y: { beginAtZero: true, ticks: { precision: 0 } }, x: { grid: { display: false } } } }
      });
    });
  }
})();
