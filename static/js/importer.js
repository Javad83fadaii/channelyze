/* Unified importer: streamed upload with progress and the mapping wizard. */
(function () {
  "use strict";

  function readJson(id, fallback) {
    var node = document.getElementById(id);
    if (!node) return fallback;
    try {
      return JSON.parse(node.textContent);
    } catch (error) {
      return fallback;
    }
  }

  /* --- Upload ------------------------------------------------------------ */

  function setupUpload() {
    var form = document.getElementById("upload-form");
    if (!form) return;
    var input = document.getElementById("upload-file");
    var dropzone = document.getElementById("dropzone");
    var nameLabel = document.getElementById("upload-name");
    var wrap = document.getElementById("upload-progress-wrap");
    var bar = document.getElementById("upload-progress-bar");
    var submit = document.getElementById("upload-submit");
    var csrf = form.querySelector("input[name=csrfmiddlewaretoken]");

    function showName() {
      if (!nameLabel || !input) return;
      if (input.files && input.files.length) {
        var file = input.files[0];
        nameLabel.hidden = false;
        nameLabel.textContent =
          "فایل انتخاب‌شده: " + file.name + " (" + (file.size / 1048576).toFixed(2) + " مگابایت)";
      } else {
        nameLabel.hidden = true;
      }
    }

    if (input) {
      input.addEventListener("change", showName);
    }

    if (dropzone) {
      ["dragenter", "dragover"].forEach(function (eventName) {
        dropzone.addEventListener(eventName, function (event) {
          event.preventDefault();
          dropzone.classList.add("is-dragging");
        });
      });
      ["dragleave", "drop"].forEach(function (eventName) {
        dropzone.addEventListener(eventName, function (event) {
          event.preventDefault();
          dropzone.classList.remove("is-dragging");
        });
      });
      dropzone.addEventListener("drop", function (event) {
        if (!input || !event.dataTransfer || !event.dataTransfer.files.length) return;
        input.files = event.dataTransfer.files;
        showName();
      });
    }

    form.addEventListener("submit", function (event) {
      if (!window.FormData || !window.XMLHttpRequest) return; // normal submit
      event.preventDefault();
      if (!input || !input.files.length) {
        window.alert("ابتدا یک فایل انتخاب کنید.");
        return;
      }
      var data = new FormData();
      if (csrf) data.append("csrfmiddlewaretoken", csrf.value);
      var type = form.querySelector("input[name=data_type]:checked");
      data.append("data_type", type ? type.value : "channels");
      data.append("upload_file", input.files[0]);

      var xhr = new XMLHttpRequest();
      xhr.open("POST", form.getAttribute("action"));
      xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      if (wrap) wrap.hidden = false;
      if (submit) submit.disabled = true;

      xhr.upload.addEventListener("progress", function (progressEvent) {
        if (!progressEvent.lengthComputable || !bar) return;
        var percent = Math.round((progressEvent.loaded / progressEvent.total) * 100);
        bar.style.width = percent + "%";
        bar.setAttribute("aria-valuenow", percent);
      });

      xhr.addEventListener("load", function () {
        var payload = null;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch (error) {
          payload = null;
        }
        if (xhr.status >= 200 && xhr.status < 300 && payload && payload.redirect) {
          window.location.href = payload.redirect;
          return;
        }
        if (submit) submit.disabled = false;
        if (wrap) wrap.hidden = true;
        window.alert((payload && payload.message) || "آپلود فایل ناموفق بود.");
      });

      xhr.addEventListener("error", function () {
        if (submit) submit.disabled = false;
        if (wrap) wrap.hidden = true;
        window.alert("ارتباط هنگام آپلود قطع شد؛ دوباره تلاش کنید.");
      });

      xhr.send(data);
    });
  }

  /* --- Mapping ----------------------------------------------------------- */

  function setupMapping() {
    var form = document.getElementById("mapping-form");
    if (!form) return;

    var mappingJson = document.getElementById("mapping-json");
    var headers = readJson("headers-data", []);
    var blocksData = readJson("blocks-data", []);
    var autoFields = readJson("auto-data", {});
    var requiredKeys = readJson("required-data", []);
    var samples = readJson("percent-data", []);
    var percentUnit = document.getElementById("percent-unit");
    var percentPreview = document.getElementById("percent-preview");
    var startBtn = document.getElementById("start-btn");
    var previewBtn = document.getElementById("preview-btn");
    var missingBox = document.getElementById("mapping-missing");
    var statusHint = document.getElementById("mapping-status-hint");
    var modeSelect = document.getElementById("import-mode");
    var replaceConfirm = document.getElementById("replace-confirm");
    var replaceCheck = replaceConfirm ? replaceConfirm.querySelector("input") : null;
    var templateSelect = document.getElementById("template-select");
    var saveChoice = document.getElementById("save-template-choice");
    var templateName = form.querySelector("input[name=template_name]");

    function fieldSelects() {
      return Array.prototype.slice.call(form.querySelectorAll("select[data-field]"));
    }

    function readFields() {
      var fields = {};
      fieldSelects().forEach(function (select) {
        if (select.value) fields[select.getAttribute("data-field")] = select.value;
      });
      return fields;
    }

    function blockFields(blockKey) {
      var fields = {};
      Array.prototype.slice
        .call(form.querySelectorAll('select[data-post-field][data-block="' + blockKey + '"]'))
        .forEach(function (select) {
          if (select.value) fields[select.getAttribute("data-post-field")] = select.value;
        });
      return fields;
    }

    function isBlockEnabled(blockKey) {
      var checkbox = form.querySelector('[data-block-enabled="' + blockKey + '"]');
      return checkbox ? checkbox.checked : true;
    }

    function readBlocks() {
      var result = [];
      blocksData.forEach(function (block) {
        var fields = blockFields(block.key);
        if (!Object.keys(fields).length) return;
        result.push({
          key: block.key,
          group: block.group,
          label: block.label,
          kind: block.kind,
          position: block.position,
          enabled: isBlockEnabled(block.key),
          fields: fields,
        });
      });
      return result;
    }

    function buildMapping() {
      var mapping = { fields: readFields(), post_blocks: readBlocks() };
      if (percentUnit) mapping.percent_unit = percentUnit.value;
      var statusDefault = form.querySelector("select[name=status_default]");
      if (statusDefault) mapping.status_default = statusDefault.value;
      var keywordType = form.querySelector("select[name=keyword_default_type]");
      if (keywordType) mapping.keyword_default_type = keywordType.value;
      return mapping;
    }

    function updateFieldRows() {
      var fields = readFields();
      fieldSelects().forEach(function (select) {
        var key = select.getAttribute("data-field");
        var status = document.querySelector('[data-status-for="' + key + '"]');
        if (status) {
          if (!fields[key]) {
            status.textContent = "نگاشت‌نشده";
            status.className = "badge field-status badge-unmapped";
          } else if (autoFields[key] === fields[key]) {
            status.textContent = "خودکار";
            status.className = "badge field-status badge-auto";
          } else {
            status.textContent = "دستی";
            status.className = "badge field-status badge-manual";
          }
        }
        var effect = document.querySelector('[data-effect-for="' + key + '"]');
        if (effect) {
          effect.hidden = Boolean(fields[key]);
        }
      });

      var missing = requiredKeys.filter(function (key) {
        return !fields[key];
      });
      if (startBtn) startBtn.disabled = missing.length > 0;
      if (missingBox) {
        missingBox.hidden = missing.length === 0;
        if (missing.length) {
          var labels = missing.map(function (key) {
            var select = form.querySelector('select[data-field="' + key + '"]');
            var row = select ? select.closest("tr") : null;
            var strong = row ? row.querySelector("strong") : null;
            return strong ? strong.textContent : key;
          });
          missingBox.textContent = "فیلدهای اجباری نگاشت نشده‌اند: " + labels.join("، ");
        }
      }
      if (statusHint) {
        statusHint.textContent = missing.length
          ? "تا کامل‌شدن نگاشت اجباری، شروع غیرفعال است."
          : "همه فیلدهای اجباری نگاشت شده‌اند.";
      }
    }

    function parseNumber(text) {
      var value = String(text == null ? "" : text).trim();
      if (!value) return null;
      value = value
        .replace(/[۰-۹]/g, function (d) {
          return String("۰۱۲۳۴۵۶۷۸۹".indexOf(d));
        })
        .replace(/[٠-٩]/g, function (d) {
          return String("٠١٢٣٤٥٦٧٨٩".indexOf(d));
        })
        .replace(/[,٬\s\u00a0]/g, "")
        .replace("٫", ".");
      var number = parseFloat(value);
      return isNaN(number) ? null : number;
    }

    function updatePercentPreview() {
      if (!percentUnit || !percentPreview) return;
      var numbers = samples
        .map(parseNumber)
        .filter(function (value) {
          return value !== null;
        });
      var unit = percentUnit.value;
      if (unit === "auto") {
        var allSmall =
          numbers.length > 0 &&
          numbers.every(function (value) {
            return Math.abs(value) <= 1;
          });
        unit = allSmall ? "ratio" : "percent";
      }
      var parts = numbers.slice(0, 5).map(function (value) {
        var shown = unit === "ratio" ? value * 100 : value;
        return value + " → " + Math.round(shown * 100) / 100 + "٪";
      });
      if (!parts.length) {
        percentPreview.textContent = "ستون درصد بازدید نگاشت نشده یا مقدار عددی ندارد.";
      } else {
        percentPreview.textContent =
          "تفسیر (" + (unit === "ratio" ? "نسبت" : "درصد") + "): " + parts.join("، ");
      }
    }

    function updateReplace() {
      if (!modeSelect || !replaceConfirm) return;
      var isReplace = modeSelect.value === "replace";
      replaceConfirm.hidden = !isReplace;
      if (replaceCheck) replaceCheck.required = isReplace;
      if (startBtn) {
        var missing = requiredKeys.some(function (key) {
          return !readFields()[key];
        });
        startBtn.disabled = missing;
      }
    }

    form.addEventListener("change", function (event) {
      var target = event.target;
      if (target && target.getAttribute && target.getAttribute("data-field") !== null) {
        updateFieldRows();
      }
      if (target === percentUnit) {
        updatePercentPreview();
      }
      if (target === modeSelect) {
        updateReplace();
      }
    });

    form.addEventListener("submit", function (event) {
      var mapping = buildMapping();
      if (mappingJson) mappingJson.value = JSON.stringify(mapping);
      var isStart = event.submitter && event.submitter.id === "start-btn";
      var isReplace = modeSelect && modeSelect.value === "replace";
      if (isStart && isReplace && replaceCheck && !replaceCheck.checked) {
        event.preventDefault();
        window.alert("برای «حذف همه و ایمپورت مجدد» ابتدا تأیید کنید.");
        return;
      }
      if (saveChoice && saveChoice.querySelector("input").checked && templateName && !templateName.value.trim()) {
        event.preventDefault();
        window.alert("برای ذخیره قالب، یک نام وارد کنید.");
        if (templateName) templateName.focus();
      }
    });

    if (templateSelect) {
      templateSelect.addEventListener("change", function () {
        var url = new URL(window.location.href);
        if (templateSelect.value) {
          url.searchParams.set("template", templateSelect.value);
        } else {
          url.searchParams.delete("template");
        }
        window.location.href = url.toString();
      });
    }

    updateFieldRows();
    updatePercentPreview();
    updateReplace();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      setupUpload();
      setupMapping();
    });
  } else {
    setupUpload();
    setupMapping();
  }
})();
