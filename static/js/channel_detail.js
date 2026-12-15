/* Stage 7-9: channel detail page, manual category editing without a refresh. */
(function () {
  "use strict";

  var configNode = document.getElementById("detail-config");
  if (!configNode) return;
  var config = JSON.parse(configNode.textContent);
  var container = document.getElementById("detail-categories");
  var flash = document.getElementById("detail-flash");
  var flashTimer = null;
  var shared = window.ChannelyzeFormat || null;
  var FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";

  function toFaDigits(value) {
    if (shared) return shared.toFaDigits(value);
    return String(value).replace(/[0-9]/g, function (digit) {
      return FA_DIGITS[Number(digit)];
    });
  }

  function faNumber(value, maximumFractionDigits) {
    if (shared) return shared.faNumber(value, maximumFractionDigits);
    if (value === null || value === undefined || value === "") {
      return "—";
    }
    var number = Number(value);
    if (!isFinite(number)) {
      return String(value);
    }
    var digits =
      maximumFractionDigits === undefined ? 2 : maximumFractionDigits;
    var fixed = Number(number.toFixed(digits));
    var parts = String(fixed).split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, "٬");
    return toFaDigits(parts.join("٫"));
  }

  function applyNumberFormatting(root) {
    if (shared) {
      shared.applyFormatting(root || document);
      return;
    }
    var scope = root || document;
    scope.querySelectorAll("[data-format]").forEach(function (element) {
      var raw = element.getAttribute("data-raw");
      if (raw === null || raw === "") {
        return;
      }
      var kind = element.getAttribute("data-format");
      if (kind === "percent") {
        element.textContent = faNumber(raw, 2) + "٪";
      } else if (kind === "ratio") {
        element.textContent = "نسبت به اعضا: " + faNumber(raw, 1) + "٪";
      } else {
        element.textContent = faNumber(raw, 2);
      }
    });
  }

  function notify(message, isError) {
    if (!flash) return;
    flash.textContent = message;
    flash.className =
      "toast " + (isError ? "toast-error" : "toast-success");
    flash.hidden = false;
    if (flashTimer) window.clearTimeout(flashTimer);
    flashTimer = window.setTimeout(function () {
      flash.hidden = true;
    }, 6000);
  }

  // Non-JS fallback messages arrive through Django's messages framework.
  document.querySelectorAll(".content > .alert").forEach(function (alert) {
    if (alert === flash) return;
    var isError = alert.classList.contains("alert-error");
    alert.className = "toast " + (isError ? "toast-error" : "toast-success");
    document.body.appendChild(alert);
    window.setTimeout(function () {
      if (alert.parentNode) {
        alert.parentNode.removeChild(alert);
      }
    }, 6000);
  });

  async function post(url, formData) {
    var response = await fetch(url, {
      method: "POST",
      body: formData,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "X-CSRFToken": config.csrfToken,
        "X-Requested-With": "XMLHttpRequest"
      }
    });
    var data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok || !data || data.ok === false) {
      var message = (data && data.message) || "خطا در ارتباط با سرور.";
      throw new Error(message);
    }
    return data;
  }

  function apply(data) {
    if (data.html && container) {
      container.innerHTML = data.html;
      applyNumberFormatting(container);
    }
    var shop = document.getElementById("detail-shop");
    if (shop) {
      shop.textContent = data.is_shop ? "فروشگاهی" : "غیرفروشگاهی";
      shop.classList.toggle("badge-shop", !!data.is_shop);
      shop.classList.toggle("badge-noshop", !data.is_shop);
    }
    notify(data.message || "انجام شد.", false);
  }

  if (container) {
    container.addEventListener("click", function (event) {
      var button = event.target.closest("[data-action]");
      if (!button) return;
      if (
        button.dataset.action === "remove" &&
        !window.confirm("این دسته از کانال حذف شود؟")
      ) {
        return;
      }
      button.disabled = true;
      button.classList.add("is-busy");
      container.setAttribute("aria-busy", "true");
      post(button.dataset.url, new FormData())
        .then(apply)
        .catch(function (error) {
          notify(error.message, true);
        })
        .finally(function () {
          button.disabled = false;
          button.classList.remove("is-busy");
          container.setAttribute("aria-busy", "false");
        });
    });

    container.addEventListener("submit", function (event) {
      var form = event.target.closest(".detail-add-form");
      if (!form) return;
      event.preventDefault();
      var button = form.querySelector("button[type=submit]");
      if (button) button.disabled = true;
      container.setAttribute("aria-busy", "true");
      post(form.action, new FormData(form))
        .then(apply)
        .catch(function (error) {
          notify(error.message, true);
        })
        .finally(function () {
          if (button) button.disabled = false;
          container.setAttribute("aria-busy", "false");
        });
    });
  }

  // --- Copy channel id -----------------------------------------------------
  var copyButton = document.getElementById("copy-channel-id");
  if (copyButton) {
    copyButton.addEventListener("click", function () {
      var source = document.getElementById("channel-id");
      var text = source ? source.textContent.trim() : "";
      if (!text) return;

      function done() {
        copyButton.textContent = "کپی شد";
        window.setTimeout(function () {
          copyButton.textContent = "کپی";
        }, 1500);
      }

      function legacyCopy() {
        var area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        var ok = false;
        try {
          ok = document.execCommand("copy");
        } catch (error) {
          ok = false;
        }
        document.body.removeChild(area);
        if (ok) {
          done();
        } else {
          notify("کپی انجام نشد؛ شناسه را دستی انتخاب کنید.", true);
        }
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(legacyCopy);
        return;
      }
      legacyCopy();
    });
  }

  // --- Posts: show the first two and expand the rest without a refresh -------
  var morePosts = document.getElementById("more-posts");
  var toggleMore = document.getElementById("toggle-more-posts");
  if (morePosts && toggleMore) {
    toggleMore.addEventListener("click", function () {
      var expanded = !morePosts.hidden;
      morePosts.hidden = expanded;
      toggleMore.textContent = expanded
        ? toggleMore.getAttribute("data-more-label")
        : toggleMore.getAttribute("data-close-label");
      toggleMore.setAttribute("aria-expanded", expanded ? "false" : "true");
      if (!expanded) {
        applyNumberFormatting(morePosts);
      }
    });
  }

  applyNumberFormatting(document);
})();
