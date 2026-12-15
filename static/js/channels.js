/* Stage 6-9: channel list filtering and presentation without page refresh.
 * Plain browser JavaScript, no external dependencies. */
(function () {
  "use strict";

  var configElement = document.getElementById("channel-config");
  if (!configElement) {
    return;
  }
  var config = JSON.parse(configElement.textContent);
  var form = document.getElementById("channel-filters");
  var tbody = document.getElementById("channel-rows");
  var countElement = document.getElementById("result-count");
  var timeElement = document.getElementById("result-time");
  var footElement = document.getElementById("result-foot");
  var warningElement = document.getElementById("result-warning");
  var pagination = document.getElementById("pagination");
  var saveQueryInput = document.getElementById("save-filter-query");
  var exportExcel = document.getElementById("export-excel");
  var exportCsv = document.getElementById("export-csv");
  var activeFilters = document.getElementById("active-filters");
  var resultsPanel = document.getElementById("results-panel");
  var exportStatus = document.getElementById("export-status");
  var exportMessage = document.getElementById("export-message");
  var exportProgress = document.getElementById("export-progress");
  var exportDownload = document.getElementById("export-download");
  var exportTimer = null;

  var COLUMNS_KEY = "channels.visibleColumns";
  var ALL_COLUMNS = [
    "channel_id",
    "name",
    "members",
    "view_percent",
    "status",
    "categories",
    "is_shop",
    "bio"
  ];
  var availability = config.availability || {};

  function columnAvailable(name) {
    if (name === "view_percent") return availability.has_view_percent !== false;
    if (name === "bio") return availability.has_bio !== false;
    if (name === "status") return availability.has_status !== false;
    if (name === "members") return availability.has_members !== false;
    return true;
  }

  var AVAILABLE_COLUMNS = ALL_COLUMNS.filter(columnAvailable);
  var FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹";
  var STATUS_CLASSES = {
    complete: "status-complete",
    low_activity: "status-low",
    no_data: "status-none",
    not_found: "status-missing"
  };

  var debounceTimer = null;
  var lastParams = new URLSearchParams(window.location.search);

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function escapeAttribute(value) {
    return escapeHtml(value).replace(/`/g, "&#96;");
  }

  // --- Persian number helpers ----------------------------------------------
  function toFaDigits(value) {
    return String(value).replace(/[0-9]/g, function (digit) {
      return FA_DIGITS[Number(digit)];
    });
  }

  function faNumber(value, maximumFractionDigits) {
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

  function updateExactLabel() {
    var label = document.querySelector("[data-exact-label]");
    if (!label || !form) {
      return;
    }
    var count = form.querySelectorAll('input[name="cats"]:checked').length;
    label.textContent = count
      ? "فقط همین " + faNumber(count, 0) + " دسته"
      : "فقط همین دسته‌ها";
    var exact = form.elements.cat_exact;
    if (!exact) {
      return;
    }
    var toggle = exact.closest(".exact-toggle");
    exact.disabled = count === 0;
    if (toggle) {
      toggle.classList.toggle("is-disabled", count === 0);
    }
    if (!count) {
      exact.checked = false;
    }
    var logic = form.elements.cat_logic;
    if (logic) {
      // "Exactly these categories" is inherently an AND match.
      logic.disabled = exact.checked;
      if (exact.checked) {
        logic.value = "and";
      }
    }
    var logicField = form.querySelector("[data-cat-logic-field]");
    var exactNote = form.querySelector("[data-cat-exact-note]");
    if (logicField) {
      logicField.hidden = exact.checked;
    }
    if (exactNote) {
      exactNote.hidden = !exact.checked;
    }
  }

  function faCompact(value) {
    var number = Number(value);
    if (!isFinite(number)) {
      return "—";
    }
    if (number >= 1000000) {
      return (
        toFaDigits(
          (number / 1000000).toFixed(1).replace(/\.0$/, "").replace(".", "٫")
        ) + "M"
      );
    }
    if (number >= 10000) {
      return (
        toFaDigits(
          (number / 1000).toFixed(1).replace(/\.0$/, "").replace(".", "٫")
        ) + "K"
      );
    }
    return faNumber(number, 0);
  }

  function faPercent(value) {
    return faNumber(value, 2) + "٪";
  }

  function applyNumberFormatting(root) {
    var scope = root || document;
    scope.querySelectorAll("[data-format]").forEach(function (element) {
      var raw = element.getAttribute("data-raw");
      if (raw === null || raw === "") {
        return;
      }
      var kind = element.getAttribute("data-format");
      if (kind === "compact") {
        element.textContent = faCompact(raw);
        element.setAttribute("title", faNumber(raw, 0));
      } else if (kind === "percent") {
        element.textContent = faPercent(raw);
      } else {
        element.textContent = faNumber(raw, 2);
      }
    });
  }

  // --- Markup helpers -------------------------------------------------------
  function statusBadge(status, label) {
    var statusClass = STATUS_CLASSES[status];
    if (!statusClass) {
      return '<span class="muted">—</span>';
    }
    return (
      '<span class="status-badge ' +
      statusClass +
      '"><span class="status-dot" aria-hidden="true"></span>' +
      escapeHtml(label || "—") +
      "</span>"
    );
  }

  function categoryBadges(categories) {
    var list = categories || [];
    var html = list
      .slice(0, 3)
      .map(function (category) {
        var levelClass =
          category.level === "strong" ? "cat-strong" : "cat-probable";
        var main = category.is_main
          ? '<span class="cat-main" aria-label="دسته اصلی">★</span>'
          : "";
        return (
          '<span class="cat-badge ' +
          levelClass +
          '" style="--cat-color: ' +
          escapeAttribute(category.color) +
          ';" title="' +
          escapeAttribute(
            category.name + (category.is_main ? " — دسته اصلی" : "")
          ) +
          ';">' +
          main +
          escapeHtml(category.name) +
          "</span>"
        );
      })
      .join(" ");
    if (list.length > 3) {
      var extra = list
        .slice(3)
        .map(function (category) {
          return category.name;
        })
        .join("، ");
      html +=
        ' <span class="cat-badge cat-more" title="' +
        escapeAttribute(extra) +
        '">+' +
        toFaDigits(list.length - 3) +
        "</span>";
    }
    if (!html) {
      html = '<span class="muted">بدون دسته</span>';
    }
    return '<div class="cat-list">' + html + "</div>";
  }

  function formParams() {
    var params = new URLSearchParams();
    var data = new FormData(form);
    data.forEach(function (value, key) {
      if (value === "") {
        return;
      }
      params.append(key, value);
    });
    if (params.get("q") && !params.has("scope")) {
      ["name", "bio", "posts"].forEach(function (scope) {
        if (scope === "bio" && availability.has_bio === false) return;
        if (scope === "posts" && availability.has_posts === false) return;
        params.append("scope", scope);
      });
    }
    return params;
  }

  function rowHtml(row) {
    var detailUrl =
      config.detailUrlTemplate.replace(
        "__CHANNEL_ID__",
        encodeURIComponent(row.channel_id)
      ) + (window.location.search || "");
    var membersCell =
      row.members === null || row.members === undefined
        ? '<span class="muted">—</span>'
        : '<span class="num" data-format="compact" data-raw="' +
          escapeAttribute(row.members) +
          '">' +
          escapeHtml(row.members) +
          "</span>";
    var viewCell;
    if (row.view_percent === null || row.view_percent === undefined) {
      viewCell =
        '<span class="view-null" title="' +
        escapeAttribute(row.view_reason) +
        '">' +
        escapeHtml(row.view_reason) +
        "</span>";
    } else {
      viewCell =
        '<span class="num" data-format="percent" data-raw="' +
        escapeAttribute(row.view_percent) +
        '">' +
        escapeHtml(row.view_percent) +
        "٪</span>";
    }
    var shop = row.is_shop
      ? '<span class="badge badge-shop"><span class="badge-spark" aria-hidden="true">●</span>فروشنده</span>'
      : '<span class="badge badge-noshop">غیرفروشنده</span>';
    var cells = "";
    cells +=
      '<td data-col="channel_id" data-label="شناسه"><a class="channel-id-link" dir="ltr" href="' +
      escapeAttribute(detailUrl) +
      '" title="باز کردن جزئیات کانال">' +
      escapeHtml(row.channel_id) +
      "</a></td>";
    cells +=
      '<td data-col="name" data-label="نام"><span class="channel-name" title="' +
      escapeAttribute(row.name) +
      '">' +
      escapeHtml(row.name) +
      "</span></td>";
    if (columnAvailable("members")) {
      cells +=
        '<td data-col="members" data-label="اعضا" dir="ltr">' +
        membersCell +
        "</td>";
    }
    if (columnAvailable("view_percent")) {
      cells +=
        '<td data-col="view_percent" data-label="درصد بازدید" dir="ltr">' +
        viewCell +
        "</td>";
    }
    if (columnAvailable("status")) {
      cells +=
        '<td data-col="status" data-label="وضعیت">' +
        statusBadge(row.status, row.status_label) +
        "</td>";
    }
    cells +=
      '<td data-col="categories" data-label="دسته‌ها">' +
      categoryBadges(row.categories) +
      "</td>";
    cells +=
      '<td data-col="is_shop" data-label="فروشنده">' + shop + "</td>";
    if (columnAvailable("bio")) {
      cells +=
        '<td data-col="bio" data-label="بیو" class="bio-cell"><span title="' +
        escapeAttribute(row.bio_short || "") +
        '">' +
        escapeHtml(row.bio_short || "—") +
        "</span></td>";
    }
    return (
      '<tr data-channel="' + escapeAttribute(row.channel_id) + '">' + cells + "</tr>"
    );
  }

  function emptyStateHtml() {
    var colspan = AVAILABLE_COLUMNS.length || 1;
    return (
      '<tr class="empty-row"><td colspan="' + colspan + '">' +
      '<div class="empty-state table-empty">' +
      '<span class="empty-icon" aria-hidden="true">' +
      '<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.2-3.2"></path></svg>' +
      "</span>" +
      "<h3>کانالی با این فیلترها پیدا نشد</h3>" +
      "<p>عبارت جستجو یا فیلترها را تغییر دهید تا نتیجه‌ای ببینید.</p>" +
      '<button type="button" class="btn btn-secondary" data-clear-all>پاک کردن فیلترها</button>' +
      "</div></td></tr>"
    );
  }

  function pageNumbers(current, total) {
    var pages = [];
    if (total <= 7) {
      for (var index = 1; index <= total; index += 1) {
        pages.push(index);
      }
      return pages;
    }
    pages.push(1);
    var start = Math.max(2, current - 1);
    var end = Math.min(total - 1, current + 1);
    if (start > 2) {
      pages.push("gap");
    }
    for (var page = start; page <= end; page += 1) {
      pages.push(page);
    }
    if (end < total - 1) {
      pages.push("gap");
    }
    pages.push(total);
    return pages;
  }

  function pageButton(page, label, extraClass, ariaLabel, isCurrent) {
    return (
      '<button type="button" class="btn btn-secondary page-btn ' +
      (extraClass || "") +
      '" data-page="' +
      page +
      '"' +
      (ariaLabel ? ' aria-label="' + escapeAttribute(ariaLabel) + '"' : "") +
      (isCurrent ? ' aria-current="page"' : "") +
      ">" +
      label +
      "</button>"
    );
  }

  function renderPagination(data) {
    var page = Number(data.page);
    var pages = Math.max(1, Number(data.pages));
    var parts = [];
    if (page > 1) {
      parts.push(pageButton(1, "«", "", "اولین صفحه"));
      parts.push(pageButton(page - 1, "قبلی"));
    }
    pageNumbers(page, pages).forEach(function (item) {
      if (item === "gap") {
        parts.push('<span class="page-gap" aria-hidden="true">…</span>');
        return;
      }
      parts.push(
        pageButton(
          item,
          faNumber(item, 0),
          item === page ? "is-active" : "",
          "صفحه " + item,
          item === page
        )
      );
    });
    if (page < pages) {
      parts.push(pageButton(page + 1, "بعدی"));
      parts.push(pageButton(pages, "»", "", "آخرین صفحه"));
    }
    parts.push(
      '<span class="page-status">صفحه ' +
        faNumber(page, 0) +
        " از " +
        faNumber(pages, 0) +
        "</span>"
    );
    pagination.innerHTML = parts.join(" ");
    pagination.dataset.page = page;
    pagination.dataset.pages = pages;
  }

  function render(data, params) {
    if (!data.rows.length) {
      tbody.innerHTML = emptyStateHtml();
    } else {
      tbody.innerHTML = data.rows.map(rowHtml).join("");
    }
    applyNumberFormatting(tbody);
    if (countElement) {
      countElement.dataset.raw = data.total;
      countElement.textContent = faNumber(data.total, 0);
    }
    var timing = "زمان پاسخ: " + faNumber(data.elapsed_ms, 1) + " میلی‌ثانیه";
    if (timeElement) {
      timeElement.textContent = timing;
      timeElement.dataset.elapsed = data.elapsed_ms;
    }
    if (footElement) {
      footElement.textContent =
        "زمان پاسخ کوئری: " + faNumber(data.elapsed_ms, 1) + " میلی‌ثانیه";
      footElement.dataset.elapsed = data.elapsed_ms;
    }
    if (warningElement) {
      if (data.warnings && data.warnings.length) {
        warningElement.textContent = data.warnings.join(" ");
        warningElement.hidden = false;
      } else {
        warningElement.textContent = "";
        warningElement.hidden = true;
      }
    }
    renderPagination(data);
    applyColumnVisibility(loadColumns());
    updateExportLinks(params);
    updateSortState();
    renderActiveFilters(params);
    if (saveQueryInput) {
      saveQueryInput.value = params.toString();
    }
    lastParams = params;
  }

  function updateExportLinks(params) {
    var query = params.toString();
    if (exportExcel) {
      exportExcel.href = config.excelUrl + (query ? "?" + query : "");
    }
    if (exportCsv) {
      exportCsv.href = config.csvUrl + (query ? "?" + query : "");
    }
  }

  // --- Large exports --------------------------------------------------------
  function currentTotal() {
    if (!countElement) return 0;
    return Number(countElement.dataset.raw || countElement.textContent || 0) || 0;
  }

  function showExportStatus(message, progress) {
    if (!exportStatus) return;
    exportStatus.hidden = false;
    if (exportMessage) exportMessage.textContent = message;
    if (exportProgress && progress !== undefined) exportProgress.value = progress;
  }

  function pollExport(statusUrl, downloadUrl) {
    window.clearTimeout(exportTimer);
    fetch(statusUrl, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) throw new Error(payload.message || "وضعیت خروجی در دسترس نیست.");
        var job = payload.job;
        var percent = Number(job.progress || 0);
        if (job.status === "failed") {
          showExportStatus("ساخت فایل ناموفق بود: " + (job.error || "خطای ناشناخته"), 0);
          if (exportProgress) exportProgress.hidden = true;
          return;
        }
        if (job.status === "done") {
          showExportStatus("فایل آماده است؛ دانلود کنید.", 100);
          if (exportProgress) exportProgress.hidden = true;
          if (exportDownload) {
            exportDownload.href = downloadUrl;
            exportDownload.hidden = false;
          }
          var spinner = exportStatus.querySelector(".spinner");
          if (spinner) spinner.hidden = true;
          return;
        }
        showExportStatus("در حال ساخت فایل… " + faNumber(percent, 0) + "٪", percent);
        exportTimer = window.setTimeout(function () { pollExport(statusUrl, downloadUrl); }, 650);
      })
      .catch(function (error) {
        showExportStatus(error.message, 0);
      });
  }

  function startLargeExport(fmt) {
    if (!config.exportJobUrl) return;
    if (exportDownload) { exportDownload.hidden = true; exportDownload.href = "#"; }
    if (exportProgress) { exportProgress.hidden = false; exportProgress.value = 0; }
    showExportStatus("در حال ساخت فایل…", 0);
    var spinner = exportStatus && exportStatus.querySelector(".spinner");
    if (spinner) spinner.hidden = false;
    var body = new URLSearchParams();
    body.set("fmt", fmt);
    body.set("query", lastParams.toString());
    fetch(config.exportJobUrl, {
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
        if (!payload.ok) throw new Error(payload.message || "شروع خروجی ناموفق بود.");
        pollExport(payload.status_url, payload.download_url);
      })
      .catch(function (error) { showExportStatus(error.message, 0); });
  }

  [exportExcel, exportCsv].forEach(function (link) {
    if (!link) return;
    link.addEventListener("click", function (event) {
      if (!config.exportThreshold || currentTotal() <= config.exportThreshold) return;
      event.preventDefault();
      startLargeExport(link === exportCsv ? "csv" : "xlsx");
    });
  });

  // --- Active filter chips --------------------------------------------------
  function optionLabel(name, value) {
    var controls = form.querySelectorAll('[name="' + name + '"]');
    for (var index = 0; index < controls.length; index += 1) {
      var control = controls[index];
      if (control.tagName === "SELECT") {
        for (var optionIndex = 0; optionIndex < control.options.length; optionIndex += 1) {
          if (control.options[optionIndex].value === value) {
            return control.options[optionIndex].textContent.trim();
          }
        }
      } else if (control.value === value) {
        if (control.dataset && control.dataset.label) {
          return control.dataset.label;
        }
        var label = control.closest("label");
        return label ? label.textContent.trim() : value;
      }
    }
    return value;
  }

  function hasOption(name, value) {
    var control = form.elements[name];
    if (!control || !control.options) {
      return false;
    }
    for (var index = 0; index < control.options.length; index += 1) {
      if (control.options[index].value === value) {
        return true;
      }
    }
    return false;
  }

  function chipRange(prefix, minimum, maximum, keys) {
    var label = prefix;
    if (minimum && maximum) {
      label += "از " + faNumber(minimum, 2) + " تا " + faNumber(maximum, 2);
    } else if (minimum) {
      label += "حداقل " + faNumber(minimum, 2);
    } else {
      label += "حداکثر " + faNumber(maximum, 2);
    }
    return { label: label, key: keys[0], keys: keys };
  }

  function chipData(params) {
    var chips = [];
    var q = params.get("q");
    if (q) {
      chips.push({ label: "جستجو: «" + q + "»", key: "q", keys: ["q"] });
    }
    var admin = params.get("admin");
    if (admin) {
      chips.push({
        label: "ادمین: «" + admin + "»",
        key: "admin",
        keys: ["admin"]
      });
    }
    if (params.get("shared_admin")) {
      chips.push({
        label: "دارای ادمین مشترک",
        key: "shared_admin",
        keys: ["shared_admin"]
      });
    }
    var vmin = params.get("vmin");
    var vmax = params.get("vmax");
    if (vmin || vmax) {
      chips.push(chipRange("بازدید: ", vmin, vmax, ["vmin", "vmax"]));
    }
    var vnull = params.get("vnull");
    if (vnull && vnull !== "auto") {
      chips.push({
        label: optionLabel("vnull", vnull),
        key: "vnull",
        keys: ["vnull"]
      });
    }
    var mmin = params.get("mmin");
    var mmax = params.get("mmax");
    if (mmin || mmax) {
      chips.push(chipRange("اعضا: ", mmin, mmax, ["mmin", "mmax"]));
    }
    params.getAll("status").forEach(function (value) {
      chips.push({
        label: "وضعیت: " + optionLabel("status", value),
        key: "status",
        keys: ["status"],
        value: value
      });
    });
    var categoryValues = params.getAll("cats");
    categoryValues.forEach(function (value) {
      chips.push({
        label: "دسته: " + optionLabel("cats", value),
        key: "cats",
        keys: ["cats"],
        value: value
      });
    });
    var logic = params.get("cat_logic");
    if (categoryValues.length > 1 && logic && logic !== "and") {
      chips.push({
        label: optionLabel("cat_logic", logic),
        key: "cat_logic",
        keys: ["cat_logic"]
      });
    }
    if (params.get("cat_exact")) {
      chips.push({
        label: "فقط همین دسته‌ها",
        key: "cat_exact",
        keys: ["cat_exact"]
      });
    }
    if (params.get("cat_main")) {
      chips.push({
        label: "فقط دسته اصلی",
        key: "cat_main",
        keys: ["cat_main"]
      });
    }
    var level = params.get("level");
    if (level && level !== "both") {
      chips.push({
        label: optionLabel("level", level),
        key: "level",
        keys: ["level"]
      });
    }
    var catMin = params.get("cat_min");
    var catMax = params.get("cat_max");
    if (catMin || catMax) {
      chips.push(
        chipRange("تعداد دسته: ", catMin, catMax, ["cat_min", "cat_max"])
      );
    }
    if (params.get("uncategorized")) {
      chips.push({
        label: "فقط بدون دسته",
        key: "uncategorized",
        keys: ["uncategorized"]
      });
    }
    var shop = params.get("shop");
    if (shop && shop !== "all") {
      chips.push({
        label: "فروشنده: " + optionLabel("shop", shop),
        key: "shop",
        keys: ["shop"]
      });
    }
    var sort = params.get("sort");
    var direction = params.get("dir");
    if (sort && (sort !== "members" || direction !== "desc")) {
      chips.push({
        label:
          "مرتب‌سازی: " +
          optionLabel("sort", sort) +
          " " +
          (direction === "asc" ? "↑" : "↓"),
        key: "sort",
        keys: ["sort", "dir"]
      });
    }
    var perPage = params.get("per_page");
    if (perPage && perPage !== "50" && hasOption("per_page", perPage)) {
      chips.push({
        label: "تعداد در صفحه: " + faNumber(perPage, 0),
        key: "per_page",
        keys: ["per_page"]
      });
    }
    var page = params.get("page");
    if (page && Number(page) > 1) {
      chips.push({
        label: "صفحه: " + faNumber(page, 0),
        key: "page",
        keys: ["page"]
      });
    }
    return chips;
  }

  function renderActiveFilters(params) {
    if (!activeFilters) {
      return;
    }
    var chips = chipData(params);
    activeFilters.innerHTML = "";
    if (!chips.length) {
      activeFilters.hidden = true;
      return;
    }
    activeFilters.hidden = false;
    var label = document.createElement("span");
    label.className = "active-filters-label";
    label.textContent = "فیلترهای فعال:";
    activeFilters.appendChild(label);
    chips.forEach(function (chip) {
      var span = document.createElement("span");
      span.className = "filter-chip";
      span.appendChild(document.createTextNode(chip.label));
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "chip-remove";
      remove.dataset.clearKeys = (chip.keys || [chip.key]).join(",");
      if (chip.value !== undefined) {
        remove.dataset.clearValue = chip.value;
      }
      remove.setAttribute("aria-label", "حذف فیلتر " + chip.label);
      remove.textContent = "×";
      span.appendChild(remove);
      activeFilters.appendChild(span);
    });
    var clearAll = document.createElement("button");
    clearAll.type = "button";
    clearAll.className = "btn btn-secondary btn-small clear-all-filters";
    clearAll.textContent = "پاک کردن همه";
    clearAll.addEventListener("click", function () {
      resetForm();
      fetchData(1);
    });
    activeFilters.appendChild(clearAll);
  }

  function updateSortState() {
    var column = form.elements.sort ? form.elements.sort.value : "members";
    var direction = form.elements.dir ? form.elements.dir.value : "desc";
    document.querySelectorAll(".sort-btn").forEach(function (button) {
      var isActive = button.dataset.sort === column;
      button.textContent = isActive ? (direction === "asc" ? "↑" : "↓") : "↕";
      button.classList.toggle("is-active", isActive);
      var header = button.closest("th");
      if (header) {
        header.setAttribute(
          "aria-sort",
          isActive
            ? direction === "asc"
              ? "ascending"
              : "descending"
            : "none"
        );
      }
    });
  }

  function showError(error) {
    if (warningElement) {
      warningElement.textContent =
        "خطا در دریافت نتیجه: " + (error && error.message ? error.message : error);
      warningElement.hidden = false;
    }
  }

  function setLoading(isLoading) {
    document.body.classList.toggle("is-loading", isLoading);
    if (resultsPanel) {
      resultsPanel.setAttribute("aria-busy", isLoading ? "true" : "false");
    }
  }

  function fetchData(page) {
    var params = formParams();
    params.set("page", String(page || 1));
    var url = config.dataUrl + "?" + params.toString();
    setLoading(true);
    fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("HTTP " + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        var urlState = formParams();
        urlState.set("page", String(data.page));
        history.replaceState(
          null,
          "",
          window.location.pathname +
            (urlState.toString() ? "?" + urlState.toString() : "")
        );
        render(data, urlState);
      })
      .catch(showError)
      .finally(function () {
        setLoading(false);
      });
  }

  function schedule(delay) {
    window.clearTimeout(debounceTimer);
    debounceTimer = window.setTimeout(function () {
      fetchData(1);
    }, delay === undefined ? 400 : delay);
  }

  // --- Column visibility ---------------------------------------------------
  function loadColumns() {
    try {
      var stored = JSON.parse(window.localStorage.getItem(COLUMNS_KEY));
      if (Array.isArray(stored)) {
        var filtered = stored.filter(function (name) {
          return AVAILABLE_COLUMNS.indexOf(name) !== -1;
        });
        return filtered;
      }
    } catch (error) {
      /* ignore malformed storage */
    }
    return AVAILABLE_COLUMNS.slice();
  }

  function applyColumnVisibility(columns) {
    var visible = Array.isArray(columns)
      ? columns.filter(function (name) {
          return AVAILABLE_COLUMNS.indexOf(name) !== -1;
        })
      : AVAILABLE_COLUMNS.slice();
    document.querySelectorAll("[data-col]").forEach(function (element) {
      element.classList.toggle(
        "col-hidden",
        visible.indexOf(element.dataset.col) === -1
      );
    });
    document.querySelectorAll("[data-column]").forEach(function (checkbox) {
      checkbox.checked = visible.indexOf(checkbox.dataset.column) !== -1;
    });
  }

  function saveColumnsFromCheckboxes() {
    var selected = [];
    document.querySelectorAll("[data-column]").forEach(function (checkbox) {
      if (checkbox.checked) {
        selected.push(checkbox.dataset.column);
      }
    });
    window.localStorage.setItem(COLUMNS_KEY, JSON.stringify(selected));
    applyColumnVisibility(selected);
  }

  document.querySelectorAll("[data-column]").forEach(function (checkbox) {
    checkbox.addEventListener("change", saveColumnsFromCheckboxes);
  });
  applyColumnVisibility(loadColumns());

  // --- Filter form events ---------------------------------------------------
  form.addEventListener("input", function (event) {
    var type = event.target.type;
    if (type === "search" || type === "text" || type === "number") {
      schedule(400);
    }
  });
  form.addEventListener("change", function () {
    updateExactLabel();
    schedule(250);
  });
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    window.clearTimeout(debounceTimer);
    fetchData(1);
  });

  document.querySelectorAll(".sort-btn").forEach(function (button) {
    button.addEventListener("click", function () {
      var field = button.dataset.sort;
      var sortSelect = form.elements.sort;
      var dirSelect = form.elements.dir;
      if (sortSelect.value === field) {
        dirSelect.value = dirSelect.value === "desc" ? "asc" : "desc";
      } else {
        sortSelect.value = field;
        dirSelect.value = field === "name" ? "asc" : "desc";
      }
      schedule(0);
    });
  });

  pagination.addEventListener("click", function (event) {
    var button = event.target.closest("button[data-page]");
    if (!button) {
      return;
    }
    fetchData(Number(button.dataset.page));
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  tbody.addEventListener("click", function (event) {
    if (!event.target.closest("[data-clear-all]")) {
      return;
    }
    resetForm();
    fetchData(1);
  });

  if (activeFilters) {
    activeFilters.addEventListener("click", function (event) {
      var button = event.target.closest("[data-clear-keys]");
      if (!button) {
        return;
      }
      var params = new URLSearchParams(window.location.search);
      var keys = button.dataset.clearKeys.split(",");
      keys.forEach(function (key) {
        if (button.dataset.clearValue !== undefined) {
          var values = params
            .getAll(key)
            .filter(function (value) {
              return value !== button.dataset.clearValue;
            });
          params.delete(key);
          values.forEach(function (value) {
            params.append(key, value);
          });
        } else {
          params.delete(key);
        }
      });
      params.delete("page");
      applyQuery(params.toString());
    });
  }

  // --- Reset and saved filters ---------------------------------------------
  function resetForm() {
    form.reset();
    ["q", "vmin", "vmax", "mmin", "mmax", "cat_min", "cat_max"].forEach(
      function (name) {
        var element = form.elements[name];
        if (element) {
          element.value = "";
        }
      }
    );
    form.elements.vnull.value = "auto";
    form.elements.cat_logic.value = "and";
    form.elements.level.value = "both";
    form.elements.shop.value = "all";
    form.elements.mode.value = "all";
    form.elements.sort.value = "members";
    form.elements.dir.value = "desc";
    form.elements.per_page.value = "50";
    form.elements.cat_main.checked = false;
    form.elements.uncategorized.checked = false;
    if (form.elements.cat_exact) {
      form.elements.cat_exact.checked = false;
    }
    form.querySelectorAll('[data-multi-group] input[type="checkbox"]').forEach(function (checkbox) {
      checkbox.checked = false;
    });
    form.querySelectorAll('input[name="scope"]').forEach(function (checkbox) {
      checkbox.checked = true;
    });
    updateExactLabel();
  }

  var resetButton = document.getElementById("reset-filters");
  if (resetButton) {
    resetButton.addEventListener("click", function () {
      resetForm();
      schedule(0);
    });
  }

  function applyQuery(query) {
    resetForm();
    var params = new URLSearchParams(query || "");
    params.forEach(function (value, key) {
      var elements = form.querySelectorAll('[name="' + key + '"]');
      if (!elements.length) {
        return;
      }
      var first = elements[0];
      if (first.type === "checkbox") {
        var checkedValues = params.getAll(key);
        elements.forEach(function (element) {
          element.checked = checkedValues.indexOf(element.value) !== -1;
        });
        return;
      }
      if (first.tagName === "SELECT" && first.multiple) {
        var wanted = params.getAll(key);
        Array.from(first.options).forEach(function (option) {
          option.selected = wanted.indexOf(option.value) !== -1;
        });
        return;
      }
      first.value = value;
    });
    if (!form.elements.q.value) {
      form.querySelectorAll('input[name="scope"]').forEach(function (checkbox) {
        checkbox.checked = true;
      });
    }
    updateExactLabel();
    window.clearTimeout(debounceTimer);
    fetchData(Number(params.get("page") || 1));
  }

  document.querySelectorAll(".saved-filter-load").forEach(function (button) {
    button.addEventListener("click", function () {
      applyQuery(button.dataset.query || "");
    });
  });

  var saveForm = document.getElementById("save-filter-form");
  if (saveForm) {
    saveForm.addEventListener("submit", function () {
      if (saveQueryInput) {
        saveQueryInput.value = formParams().toString();
      }
    });
  }

  // --- Initial paint --------------------------------------------------------
  applyNumberFormatting(document);
  if (countElement && countElement.dataset.raw) {
    countElement.textContent = faNumber(countElement.dataset.raw, 0);
  }
  [timeElement, footElement].forEach(function (element) {
    if (!element || !element.dataset.elapsed) {
      return;
    }
    var prefix = element === footElement ? "زمان پاسخ کوئری: " : "زمان پاسخ: ";
    element.textContent =
      prefix + faNumber(element.dataset.elapsed, 1) + " میلی‌ثانیه";
  });
  if (pagination && pagination.dataset.pages) {
    renderPagination({
      page: pagination.dataset.page,
      pages: pagination.dataset.pages
    });
  }
  updateSortState();
  updateExactLabel();
  renderActiveFilters(lastParams);
  updateExportLinks(lastParams);
})();
