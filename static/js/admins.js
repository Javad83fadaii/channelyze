/* Admin list/detail helpers: copy handles and poll extraction progress. */
(function () {
  "use strict";

  function copyText(value) {
    if (!value) return Promise.reject(new Error("empty"));
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value);
    }
    var input = document.createElement("textarea");
    input.value = value;
    input.setAttribute("readonly", "");
    input.style.position = "fixed";
    input.style.opacity = "0";
    document.body.appendChild(input);
    input.select();
    try {
      document.execCommand("copy");
      return Promise.resolve();
    } finally {
      input.remove();
    }
  }

  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-copy]");
    if (!trigger) return;
    copyText(trigger.getAttribute("data-copy")).then(function () {
      var original = trigger.textContent;
      trigger.textContent = "کپی شد";
      window.setTimeout(function () { trigger.textContent = original; }, 1400);
    }).catch(function () {
      trigger.textContent = "کپی نشد";
    });
  });

  var configElement = document.getElementById("admin-config");
  var form = document.getElementById("admin-extract-form");
  if (!configElement || !form) return;
  var config = JSON.parse(configElement.textContent);
  var button = document.getElementById("admin-extract-button");
  var statusBox = document.getElementById("admin-extract-status");
  var message = document.getElementById("admin-extract-message");
  var progress = document.getElementById("admin-extract-progress");
  var timer = null;

  function show(text, percent, failed) {
    if (statusBox) statusBox.hidden = false;
    if (message) message.textContent = text;
    if (progress) {
      progress.hidden = failed;
      if (percent !== undefined) progress.value = percent;
    }
    var spinner = statusBox && statusBox.querySelector(".spinner");
    if (spinner) spinner.hidden = failed || percent === 100;
  }

  function poll(url) {
    window.clearTimeout(timer);
    fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) throw new Error(payload.message || "وضعیت استخراج در دسترس نیست.");
        var job = payload.job;
        var percent = Number(job.progress || 0);
        if (job.status === "failed") {
          show("استخراج ناموفق بود: " + (job.error || "خطای ناشناخته"), 0, true);
          if (button) button.disabled = false;
          return;
        }
        if (job.status === "done") {
          show("استخراج کامل شد؛ صفحه به‌روزرسانی می‌شود.", 100);
          window.setTimeout(function () { window.location.reload(); }, 700);
          return;
        }
        show("در حال استخراج… " + percent + "٪ (" + (job.done || 0) + " از " + (job.total || 0) + ")", percent);
        timer = window.setTimeout(function () { poll(url); }, 600);
      })
      .catch(function (error) {
        show(error.message, 0, true);
        if (button) button.disabled = false;
      });
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    if (button) button.disabled = true;
    show("در حال شروع استخراج…", 0);
    var body = new URLSearchParams();
    var scan = form.querySelector('input[name="scan_posts"]');
    if (scan && scan.checked) body.set("scan_posts", "1");
    fetch(config.extractUrl, {
      method: "POST",
      headers: {
        "X-CSRFToken": config.csrfToken,
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"
      },
      body: body
    })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) throw new Error(payload.message || "شروع استخراج ناموفق بود.");
        poll(payload.status_url);
      })
      .catch(function (error) {
        show(error.message, 0, true);
        if (button) button.disabled = false;
      });
  });
})();
