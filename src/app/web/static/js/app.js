// TG Reminder progressive enhancement (zero external CDN, strict CSP compatible)
(function () {
  "use strict";

  function showToast(msg) {
    var existing = document.getElementById("tg-toast");
    if (existing) existing.remove();
    var el = document.createElement("div");
    el.id = "tg-toast";
    el.className = "toast";
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.remove();
    }, 2400);
  }

  function getCsrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.className = "sr-only-copy";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      showToast("Message copied!");
    } catch (_e) {
      showToast("Copy failed — select manually.");
    }
    document.body.removeChild(ta);
  }

  // Copy reminder message buttons
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest("[data-copy-target], [data-copy-text]");
    if (!btn) return;
    var text = btn.getAttribute("data-copy-text");
    if (!text) {
      var targetId = btn.getAttribute("data-copy-target");
      var targetEl = targetId ? document.getElementById(targetId) : null;
      text = targetEl ? targetEl.textContent : "";
    }
    if (!text) return;
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(
        function () { showToast("Message copied!"); },
        function () { fallbackCopy(text); }
      );
    } else {
      fallbackCopy(text);
    }
  });

  // Mobile sidebar drawer
  var menuBtn = document.getElementById("menu-toggle");
  var closeBtn = document.getElementById("drawer-close");
  var sidebar = document.getElementById("app-sidebar");
  var backdrop = document.getElementById("sidebar-backdrop");
  function setDrawer(open) {
    if (!sidebar || !backdrop) return;
    sidebar.classList.toggle("open", open);
    backdrop.classList.toggle("open", open);
    document.body.classList.toggle("drawer-open", open);
  }
  if (menuBtn && sidebar && backdrop) {
    menuBtn.addEventListener("click", function () {
      setDrawer(!sidebar.classList.contains("open"));
    });
    backdrop.addEventListener("click", function () { setDrawer(false); });
    if (closeBtn) closeBtn.addEventListener("click", function () { setDrawer(false); });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") setDrawer(false);
    });
  }

  // Confirm guard on destructive/reversal forms
  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    var confirmMsg = form.getAttribute("data-confirm");
    if (confirmMsg && !window.confirm(confirmMsg)) {
      ev.preventDefault();
      return;
    }
    var submitBtns = form.querySelectorAll('button[type="submit"]');
    submitBtns.forEach(function (b) {
      if (!b.hasAttribute("data-no-disable")) {
        b.disabled = true;
      }
    });
  });

  // Re-enable submit buttons if browser restores page from bfcache (Back button)
  window.addEventListener("pageshow", function () {
    document.querySelectorAll('button[type="submit"][disabled]').forEach(function (b) {
      b.disabled = false;
    });
  });

  // Live extension preview on subscription detail page
  var extForm = document.getElementById("extend-form");
  var extPreview = document.getElementById("extend-preview");
  if (extForm && extPreview) {
    var updatePreview = function () {
      var subId = extForm.getAttribute("data-sub-id");
      var planId = (extForm.querySelector('[name="plan_id"]') || {}).value || "";
      var customMonths = (extForm.querySelector('[name="custom_months"]') || {}).value || "0";
      var customDays = (extForm.querySelector('[name="custom_days"]') || {}).value || "0";
      var amount = (extForm.querySelector('[name="amount"]') || {}).value || "";
      var baseRadio = extForm.querySelector('[name="base_mode"]:checked');
      var baseMode = baseRadio ? baseRadio.value : "today";

      var params = new URLSearchParams({
        sub_id: subId,
        plan_id: planId,
        custom_months: customMonths,
        custom_days: customDays,
        amount: amount,
        base_mode: baseMode,
      });
      fetch("/subscriptions/preview-extend?" + params.toString(), {
        headers: { Accept: "application/json" },
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) {
            extPreview.textContent = data.error || "Select a plan or enter custom duration.";
            return;
          }
          extPreview.textContent =
            "Preview: " + data.current_expiry + " -> " + data.new_expiry +
            "  |  " + data.plan_name +
            "  (from " + data.base_date + ")";
        })
        .catch(function () {});
    };

    var extPlanSelect = extForm.querySelector('[name="plan_id"]');
    var customMonthsInput = extForm.querySelector('[name="custom_months"]');
    var customDaysInput = extForm.querySelector('[name="custom_days"]');
    var switchToCustomIfTyped = function () {
      var m = parseInt((customMonthsInput || {}).value || "0", 10) || 0;
      var d = parseInt((customDaysInput || {}).value || "0", 10) || 0;
      if (extPlanSelect && (m > 0 || d > 0) && extPlanSelect.value !== "") {
        extPlanSelect.value = "";
      }
    };
    if (customMonthsInput) customMonthsInput.addEventListener("input", switchToCustomIfTyped);
    if (customDaysInput) customDaysInput.addEventListener("input", switchToCustomIfTyped);

    extForm.addEventListener("change", updatePreview);
    extForm.addEventListener("input", updatePreview);
    updatePreview();
  }

  // Live template preview + preset buttons on /settings
  var tplTextarea = document.getElementById("reminder_template");
  var tplPreviewBox = document.getElementById("template-live-preview");
  var paymentInput = document.getElementById("payment_info");
  var previewBtn = document.getElementById("btn-preview-template");

  function runTemplatePreview() {
    if (!tplTextarea || !tplPreviewBox) return;
    var fd = new FormData();
    fd.append("csrf_token", getCsrfToken());
    fd.append("reminder_template", tplTextarea.value);
    fd.append("payment_info", paymentInput ? paymentInput.value : "");
    fetch("/settings/template-preview", {
      method: "POST",
      headers: { "X-CSRF-Token": getCsrfToken() },
      body: fd,
    })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data.ok) {
          tplPreviewBox.textContent = data.rendered;
          tplPreviewBox.classList.remove("alert-error");
        } else {
          tplPreviewBox.textContent = "Error: " + (data.error || "Invalid template");
          tplPreviewBox.classList.add("alert-error");
        }
      })
      .catch(function () {});
  }

  if (previewBtn) {
    previewBtn.addEventListener("click", runTemplatePreview);
  }

  // Live existing-customer match hint on unified /subscriptions/new form
  var fullNameInput = document.getElementById("full_name");
  var matchBanner = document.getElementById("customer-match-banner");
  if (fullNameInput && matchBanner) {
    var lookupTimer = null;
    var checkExisting = function () {
      var name = fullNameInput.value.trim();
      if (!name) {
        matchBanner.classList.add("hidden");
        matchBanner.textContent = "";
        return;
      }
      fetch("/subscriptions/lookup-customer?name=" + encodeURIComponent(name), {
        headers: { Accept: "application/json" },
      })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.found) {
            matchBanner.textContent =
              "Existing customer found: " + data.full_name +
              " (" + data.contact + ") — this subscription will be added under their profile (blank contact fields will be filled; existing details stay intact).";
            matchBanner.classList.remove("hidden");
          } else {
            matchBanner.classList.add("hidden");
            matchBanner.textContent = "";
          }
        })
        .catch(function () {});
    };
    fullNameInput.addEventListener("input", function () {
      if (lookupTimer) clearTimeout(lookupTimer);
      lookupTimer = setTimeout(checkExisting, 220);
    });
    fullNameInput.addEventListener("change", checkExisting);
    if (fullNameInput.value.trim()) checkExisting();
  }

  document.addEventListener("click", function (ev) {
    var presetBtn = ev.target.closest("[data-template-preset]");
    if (!presetBtn || !tplTextarea) return;
    var srcId = presetBtn.getAttribute("data-template-preset");
    var srcEl = srcId ? document.getElementById(srcId) : null;
    if (srcEl) {
      tplTextarea.value = srcEl.textContent;
      runTemplatePreview();
    }
  });
})();
