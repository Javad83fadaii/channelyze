(function () {
  "use strict";

  var configEl = document.getElementById("workspace-config");
  if (!configEl) return;
  var cfg = JSON.parse(configEl.textContent);
  var workspace = document.getElementById("workspace");
  var accordion = document.getElementById("ws-accordion");
  var searchResults = document.getElementById("ws-search-results");
  var searchInput = document.getElementById("ws-search-input");
  var flash = document.getElementById("ws-flash");
  var drawer = document.getElementById("ws-drawer");
  var drawerBackdrop = document.querySelector(".ws-drawer-backdrop");
  var modal = document.getElementById("ws-modal");
  var addModal = document.getElementById("ws-add-category-modal");
  var modalBackdrop = document.querySelector(".ws-modal-backdrop");
  var modalTitle = document.getElementById("ws-modal-title");
  var modalBody = document.getElementById("ws-modal-body");
  var modalFoot = document.getElementById("ws-modal-foot");
  var toasts = document.getElementById("ws-toasts");
  var state = { filter: "all", query: "" };
  var advanced = localStorage.getItem("ws-advanced-view") === "1";

  function url(template, id) {
    return String(template).replace("__ID__", id);
  }

  function params(extra) {
    var data = new URLSearchParams();
    if (state.query) data.set("q", state.query);
    if (state.filter === "frequent") data.set("frequent", "1");
    if (state.filter === "inactive") data.set("inactive", "1");
    Object.keys(extra || {}).forEach(function (key) {
      data.set(key, extra[key]);
    });
    return data;
  }

  function csrfBody(data) {
    if (data instanceof FormData) return data;
    var body = new URLSearchParams();
    Object.keys(data || {}).forEach(function (key) {
      body.set(key, data[key] == null ? "" : data[key]);
    });
    return body;
  }

  async function request(method, target, data) {
    var options = {
      method: method,
      headers: { "X-CSRFToken": cfg.csrfToken, "X-Requested-With": "XMLHttpRequest" },
    };
    if (method !== "GET") {
      var body = csrfBody(data);
      if (body instanceof URLSearchParams) {
        options.headers["Content-Type"] = "application/x-www-form-urlencoded;charset=UTF-8";
      }
      options.body = body;
    }
    var response = await fetch(target, options);
    var payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = { ok: false, message: "پاسخ سرور قابل خواندن نبود." };
    }
    if (!response.ok || payload.ok === false) {
      var failure = new Error(payload.message || "عملیات انجام نشد.");
      failure.payload = payload;
      throw failure;
    }
    return payload;
  }

  function toast(message, kind) {
    if (!toasts || !message) return;
    var item = document.createElement("div");
    item.className = "toast toast-" + (kind || "success");
    item.textContent = message;
    toasts.appendChild(item);
    window.setTimeout(function () {
      item.classList.add("is-leaving");
      window.setTimeout(function () { item.remove(); }, 250);
    }, 3200);
  }

  function flashMessage(message, kind) {
    if (!flash) return;
    flash.hidden = !message;
    flash.className = "alert alert-" + (kind || "info");
    flash.textContent = message || "";
  }

  function categoryCard(id) {
    return accordion ? accordion.querySelector('.kw-cat[data-category-id="' + id + '"]') : null;
  }

  function applyCounts(counts) {
    if (!counts) return;
    var totalEl = document.querySelector("[data-total-keywords]");
    if (totalEl && counts.total_keywords != null) totalEl.textContent = counts.total_keywords;
    Object.keys(counts.categories || {}).forEach(function (id) {
      var card = categoryCard(id);
      if (!card) return;
      var values = counts.categories[id];
      ["total", "strong", "weak", "penalty", "inactive", "channels"].forEach(function (key) {
        var node = card.querySelector('[data-count="' + key + '"]');
        if (node) node.textContent = values[key];
      });
    });
  }

  function syncKeywordType(row, payload) {
    var select = row.querySelector('[data-action="keyword-type"]');
    if (!select || !payload || !payload.type) return;
    var option = select.querySelector('option[value="' + payload.type + '"]');
    if (!option) {
      option = document.createElement("option");
      option.value = payload.type;
      option.textContent = payload.type_label || "سفارشی";
      option.disabled = payload.type === "custom";
      select.appendChild(option);
    }
    select.value = payload.type;
  }

  function applyAdvanced() {
    workspace.classList.toggle("is-advanced", advanced);
    document.querySelectorAll(".kw-table").forEach(function (table) {
      table.classList.toggle("is-advanced", advanced);
    });
  }

  function applyDensity() {
    var comfortable = localStorage.getItem("ws-density") === "comfort";
    document.documentElement.setAttribute("data-density", comfortable ? "comfort" : "compact");
    var button = document.getElementById("ws-density");
    if (button) button.textContent = comfortable ? "راحت" : "فشرده";
  }

  async function loadCategory(article, force) {
    var body = article.querySelector(".kw-cat-body");
    var button = article.querySelector('[data-action="toggle-category"]');
    if (!body) return;
    var open = button && button.getAttribute("aria-expanded") === "true";
    if (!open) return;
    if (body.dataset.loaded === "1" && !force) return;
    body.innerHTML = '<p class="muted loading-line">در حال بارگذاری…</p>';
    try {
      var response = await fetch(url(cfg.categoryUrlTemplate, article.dataset.categoryId) + "?" + params().toString(), {
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      var payload = await response.json();
      body.innerHTML = payload.html;
      body.dataset.loaded = "1";
      applyCounts(payload.counts);
      applyAdvanced();
    } catch (error) {
      body.innerHTML = '<p class="alert alert-error">بارگذاری کلیدواژه‌ها ناموفق بود.</p>';
    }
  }

  function renderSearch(payload) {
    if (!searchResults) return;
    if (!payload.groups.length) {
      searchResults.innerHTML = '<div class="empty-state ws-empty"><h3>نتیجه‌ای پیدا نشد</h3><p>عبارت دیگری را امتحان کنید.</p></div>';
    } else {
      searchResults.innerHTML = payload.groups.map(function (group) {
        return '<section class="kw-search-group" data-category-id="' + group.id + '">' +
          '<header class="kw-search-head"><strong>' + group.name + '</strong>' +
          '<span class="chip">' + group.group + '</span>' +
          '<span class="count-chip">' + group.count + ' نتیجه</span></header>' +
          group.html + '</section>';
      }).join("");
    }
    searchResults.hidden = false;
    if (accordion) accordion.hidden = true;
    applyAdvanced();
  }

  async function runSearch() {
    state.query = (searchInput && searchInput.value.trim()) || "";
    if (!state.query) {
      if (searchResults) { searchResults.hidden = true; searchResults.innerHTML = ""; }
      if (accordion) accordion.hidden = false;
      return;
    }
    if (searchResults) {
      searchResults.hidden = false;
      searchResults.innerHTML = '<p class="muted loading-line">در حال جستجو…</p>';
    }
    if (accordion) accordion.hidden = true;
    try {
      var target = cfg.searchUrl + "?" + params().toString();
      var response = await fetch(target, { headers: { "X-Requested-With": "XMLHttpRequest" } });
      var payload = await response.json();
      renderSearch(payload);
      var note = document.getElementById("ws-filter-note");
      if (note) note.textContent = payload.total + " نتیجه";
    } catch (error) {
      if (searchResults) searchResults.innerHTML = '<p class="alert alert-error">جستجو ناموفق بود.</p>';
    }
  }

  function setFilter(filter) {
    state.filter = filter;
    document.querySelectorAll("[data-ws-filter]").forEach(function (button) {
      button.classList.toggle("is-active", button.dataset.wsFilter === filter);
    });
    if (state.query) { runSearch(); return; }
    document.querySelectorAll(".kw-cat").forEach(function (article) {
      var body = article.querySelector(".kw-cat-body");
      var toggle = article.querySelector('[data-action="toggle-category"]');
      if (!body) return;
      body.dataset.loaded = "";
      if (toggle && toggle.getAttribute("aria-expanded") === "true") loadCategory(article, true);
    });
  }

  function openDrawer(name) {
    if (!drawer) return;
    var titles = { import: "ایمپورت اکسل", settings: "تنظیمات دسته‌بندی", preview: "پیش‌نمایش دسته‌بندی" };
    document.getElementById("ws-drawer-title").textContent = titles[name] || "تنظیمات";
    drawer.querySelectorAll("[data-panel]").forEach(function (panel) {
      panel.hidden = panel.dataset.panel !== name;
    });
    drawer.hidden = false;
    drawerBackdrop.hidden = false;
    document.body.classList.add("ws-no-scroll");
    if (name === "preview") {
      var body = document.getElementById("ws-preview-body");
      if (body && body.querySelector("[data-load-preview]")) loadPreview();
    }
  }

  function closeDrawer() {
    if (!drawer) return;
    drawer.hidden = true;
    drawerBackdrop.hidden = true;
    document.body.classList.remove("ws-no-scroll");
  }

  function openModal(options) {
    if (!modal) return;
    modalTitle.textContent = options.title || "تأیید";
    modalBody.innerHTML = options.body || "";
    modalFoot.innerHTML = "";
    (options.buttons || []).forEach(function (button) {
      var element = document.createElement("button");
      element.type = "button";
      element.className = "btn " + (button.className || "");
      element.textContent = button.label;
      element.addEventListener("click", button.onClick);
      modalFoot.appendChild(element);
    });
    modal.hidden = false;
    if (addModal) addModal.hidden = true;
    modalBackdrop.hidden = false;
    document.body.classList.add("ws-no-scroll");
    var first = modal.querySelector("input, select, textarea, button");
    if (first) first.focus();
  }

  function closeModals() {
    if (modal) modal.hidden = true;
    if (addModal) addModal.hidden = true;
    if (modalBackdrop) modalBackdrop.hidden = true;
    document.body.classList.remove("ws-no-scroll");
  }

  function openAddCategory() {
    if (!addModal) return;
    addModal.hidden = false;
    if (modal) modal.hidden = true;
    modalBackdrop.hidden = false;
    document.body.classList.add("ws-no-scroll");
    var input = addModal.querySelector('input[name="name"]');
    if (input) { input.value = ""; input.focus(); }
  }

  function categoryOptions(excludeId) {
    var seen = {};
    return Array.prototype.map.call(document.querySelectorAll("#ws-accordion .kw-cat"), function (card) {
      return { id: card.dataset.categoryId, name: card.dataset.categoryName, group: card.dataset.group || "بدون گروه" };
    }).filter(function (item) {
      if (item.id === String(excludeId) || seen[item.id]) return false;
      seen[item.id] = true;
      return true;
    });
  }

  async function loadPreview() {
    var body = document.getElementById("ws-preview-body");
    if (!body) return;
    body.innerHTML = '<p class="muted loading-line">در حال محاسبهٔ پیش‌نمایش…</p>';
    try {
      var response = await fetch(cfg.previewUrl + "?partial=1&panel=preview", {
        headers: { "X-Requested-With": "XMLHttpRequest" },
      });
      body.innerHTML = await response.text();
    } catch (error) {
      body.innerHTML = '<p class="alert alert-error">ساخت پیش‌نمایش ناموفق بود.</p>';
    }
  }

  function setBusy(card, busy) {
    if (!card) return;
    card.classList.toggle("is-busy", busy);
  }

  async function deleteCategory(card) {
    var id = card.dataset.categoryId;
    var preview = await request("GET", url(cfg.categoryDeletePreviewUrlTemplate, id));
    var impact = preview.impact;
    var lines = [
      '<p>دستهٔ <strong>' + impact.name + '</strong> حذف یا غیرفعال شود؟</p>',
      '<ul class="impact-list">',
      '<li>' + impact.keyword_count + ' کلیدواژه</li>',
      '<li>' + impact.auto_links + ' اتصال خودکار کانال</li>',
      '<li>' + impact.manual_links + ' سابقهٔ دستی کانال</li>',
      '</ul>',
    ];
    if (impact.manual_links) {
      lines.push('<label class="choice"><input type="checkbox" id="ws-confirm-manual"><span>حذف سابقه‌های دستی را هم تأیید می‌کنم.</span></label>');
    }
    openModal({
      title: "حذف دسته",
      body: lines.join(""),
      buttons: [
        {
          label: "غیرفعال کردن (پیشنهادی)",
          className: "btn-secondary",
          onClick: async function () {
            await request("POST", url(cfg.categoryDeleteUrlTemplate, id), { deactivate: "1" });
            closeModals();
            window.location.reload();
          },
        },
        {
          label: "حذف کامل",
          className: "btn-danger",
          onClick: async function () {
            var manual = document.getElementById("ws-confirm-manual");
            if (impact.manual_links && manual && !manual.checked) {
              toast("برای حذف سابقه‌های دستی، تیک تأیید را بزنید.", "error");
              return;
            }
            try {
              await request("POST", url(cfg.categoryDeleteUrlTemplate, id), {
                confirm_manual: manual && manual.checked ? "1" : "0",
              });
              closeModals();
              window.location.reload();
            } catch (error) {
              toast(error.message, "error");
            }
          },
        },
      ],
    });
  }

  function mergeCategory(card) {
    var id = card.dataset.categoryId;
    var options = categoryOptions(id);
    if (!options.length) {
      toast("دستهٔ دیگری برای ادغام وجود ندارد.", "error");
      return;
    }
    var select = '<label class="field"><span class="field-label">دستهٔ مقصد</span><select id="ws-merge-target">' +
      options.map(function (item) {
        return '<option value="' + item.id + '">' + item.name + " — " + item.group + "</option>";
      }).join("") + "</select></label>";
    openModal({
      title: "ادغام دسته",
      body: '<p>کلیدواژه‌ها و اتصال‌های کانال به دستهٔ مقصد منتقل و موارد تکراری حذف می‌شوند؛ سپس این دسته حذف می‌شود.</p>' + select,
      buttons: [
        {
          label: "ادغام",
          className: "btn-danger",
          onClick: async function () {
            var target = document.getElementById("ws-merge-target");
            try {
              var payload = await request("POST", url(cfg.categoryMergeUrlTemplate, id), { target: target.value });
              closeModals();
              toast(payload.message);
              window.setTimeout(function () { window.location.reload(); }, 450);
            } catch (error) {
              toast(error.message, "error");
            }
          },
        },
      ],
    });
  }

  function moveGroup(card) {
    var id = card.dataset.categoryId;
    var current = card.dataset.group || "";
    openModal({
      title: "گروه دسته",
      body: '<label class="field"><span class="field-label">نام گروه (خالی = بدون گروه)</span><input id="ws-group-input" type="text" maxlength="120" value="' + current + '" list="ws-group-list"></label>',
      buttons: [
        {
          label: "ذخیره",
          onClick: async function () {
            var input = document.getElementById("ws-group-input");
            try {
              var payload = await request("POST", url(cfg.categoryUpdateUrlTemplate, id), { group: input.value.trim() });
              card.dataset.group = payload.group;
              var chip = card.querySelector('[data-action="move-group"]');
              if (chip) { chip.textContent = payload.group || "بدون گروه"; chip.classList.toggle("chip-muted", !payload.group); }
              closeModals();
              toast("گروه دسته تغییر کرد.");
            } catch (error) {
              toast(error.message, "error");
            }
          },
        },
      ],
    });
  }

  function renameGroup(name) {
    openModal({
      title: "تغییر نام گروه",
      body: '<p>نام گروه برای همهٔ دسته‌های این گروه تغییر می‌کند.</p><label class="field"><span class="field-label">نام تازه</span><input id="ws-group-name" type="text" maxlength="120" value="' + name + '"></label>',
      buttons: [
        {
          label: "ذخیره",
          onClick: async function () {
            var input = document.getElementById("ws-group-name");
            var value = input.value.trim();
            if (!value) { toast("نام گروه خالی است.", "error"); return; }
            try {
              var payload = await request("POST", cfg.groupRenameUrl, { old: name, new: value });
              closeModals();
              toast(payload.message);
              window.setTimeout(function () { window.location.reload(); }, 450);
            } catch (error) {
              toast(error.message, "error");
            }
          },
        },
      ],
    });
  }

  function deleteKeyword(row) {
    var keywordId = row.dataset.keywordId;
    var phrase = row.querySelector(".kw-phrase");
    openModal({
      title: "حذف کلیدواژه",
      body: '<p>کلیدواژهٔ <strong>' + (phrase ? phrase.textContent.trim() : "") + '</strong> حذف شود؟</p><p class="form-hint">این کار روی دسته‌بندی بعدی اثر می‌گذارد و قابل بازگشت نیست.</p>',
      buttons: [
        {
          label: "حذف",
          className: "btn-danger",
          onClick: async function () {
            try {
              var payload = await request("POST", url(cfg.deleteUrlTemplate, keywordId));
              row.remove();
              closeModals();
              applyCounts(payload.counts);
              toast("کلیدواژه حذف شد.");
            } catch (error) {
              toast(error.message, "error");
            }
          },
        },
      ],
    });
  }

  async function renameKeyword(phraseEl) {
    var row = phraseEl.closest(".kw-row");
    if (!row) return;
    var original = phraseEl.dataset.original || "";
    var value = phraseEl.textContent.replace(/\s+/g, " ").trim();
    if (!value || value === original) {
      phraseEl.textContent = original;
      return;
    }
    try {
      var payload = await request("POST", url(cfg.renameUrlTemplate, row.dataset.keywordId), { phrase: value });
      phraseEl.dataset.original = payload.phrase;
      phraseEl.textContent = payload.phrase;
      applyCounts(payload.counts);
      toast("کلیدواژه ویرایش شد.");
    } catch (error) {
      phraseEl.textContent = original;
      toast(error.message, "error");
    }
  }

  async function quickAdd(form) {
    var button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      var payload = await request("POST", cfg.addUrl, new FormData(form));
      var input = form.querySelector('input[name="phrase"]');
      if (input) { input.value = ""; input.focus(); }
      toast(payload.message);
      var article = form.closest(".kw-cat");
      if (article) { article.querySelector(".kw-cat-body").dataset.loaded = ""; loadCategory(article, true); }
      else if (state.query) runSearch();
      applyCounts(payload.counts);
    } catch (error) {
      var message = form.querySelector(".kw-form-message");
      if (message) { message.hidden = false; message.textContent = error.message; }
      toast(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function bulkAdd(form) {
    try {
      var payload = await request("POST", cfg.bulkAddUrl, new FormData(form));
      var area = form.querySelector("textarea");
      if (area) area.value = "";
      toast(payload.message);
      var article = form.closest(".kw-cat");
      if (article) { article.querySelector(".kw-cat-body").dataset.loaded = ""; loadCategory(article, true); }
      else if (state.query) runSearch();
      applyCounts(payload.counts);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function addCategory(form) {
    var button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      var payload = await request("POST", cfg.categoryAddUrl, new FormData(form));
      closeModals();
      toast(payload.message);
      window.setTimeout(function () { window.location.reload(); }, 350);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  async function submitPreview(form) {
    var button = form.querySelector('button[type="submit"]');
    if (button) button.disabled = true;
    try {
      var response = await fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "XMLHttpRequest" } });
      var html = await response.text();
      document.getElementById("ws-preview-body").innerHTML = html;
    } catch (error) {
      toast("ساخت پیش‌نمایش ناموفق بود.", "error");
    } finally {
      if (button) button.disabled = false;
    }
  }

  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-action], [data-open], [data-close-drawer], [data-close-modal], [data-load-preview], [data-dismiss-summary]");
    if (!trigger) return;

    if (trigger.hasAttribute("data-open")) {
      var panel = trigger.getAttribute("data-open");
      if (panel === "add-category") openAddCategory();
      else openDrawer(panel);
      return;
    }
    if (trigger.hasAttribute("data-close-drawer")) { closeDrawer(); return; }
    if (trigger.hasAttribute("data-close-modal")) { closeModals(); return; }
    if (trigger.hasAttribute("data-load-preview")) { loadPreview(); return; }
    if (trigger.hasAttribute("data-dismiss-summary")) {
      var summary = trigger.closest(".ws-import-summary");
      if (summary) summary.remove();
      return;
    }

    var action = trigger.dataset.action;
    var card = trigger.closest(".kw-cat");
    if (action === "toggle-category") {
      event.preventDefault();
      var expanded = trigger.getAttribute("aria-expanded") === "true";
      trigger.setAttribute("aria-expanded", expanded ? "false" : "true");
      var body = card.querySelector(".kw-cat-body");
      if (body) body.hidden = expanded;
      if (!expanded) loadCategory(card);
      return;
    }
    if (action === "rename-group") { renameGroup(trigger.dataset.group); return; }
    if (action === "move-group") { moveGroup(card); return; }
    if (action === "merge-category") { mergeCategory(card); return; }
    if (action === "delete-category") { deleteCategory(card).catch(function (error) { toast(error.message, "error"); }); return; }
    if (action === "delete-keyword") { deleteKeyword(trigger.closest(".kw-row")); return; }
    if (action === "toggle-advanced") {
      advanced = !advanced;
      localStorage.setItem("ws-advanced-view", advanced ? "1" : "0");
      applyAdvanced();
      return;
    }
    if (action === "toggle-bulk-add") {
      var bodyEl = trigger.closest(".kw-add-grid");
      var bulkForm = bodyEl && bodyEl.querySelector(".kw-bulk-add-form");
      if (bulkForm) {
        bulkForm.hidden = !bulkForm.hidden;
        var textarea = bulkForm.querySelector("textarea");
        if (textarea && !bulkForm.hidden) textarea.focus();
      }
      return;
    }
    if (action === "select-all") {
      var scope = trigger.closest(".kw-cat-body, .kw-search-group");
      if (scope) {
        scope.querySelectorAll('input[name="selected"]').forEach(function (box) { box.checked = trigger.checked; });
      }
    }
  });

  document.addEventListener("change", async function (event) {
    var trigger = event.target.closest("[data-action]");
    if (!trigger) return;
    var action = trigger.dataset.action;
    var card = trigger.closest(".kw-cat");
    var row = trigger.closest(".kw-row");
    try {
      if (action === "category-active" && card) {
        var active = await request("POST", url(cfg.categoryUpdateUrlTemplate, card.dataset.categoryId), { is_active: trigger.checked ? "1" : "0" });
        card.classList.toggle("is-inactive", !active.is_active);
        card.dataset.active = active.is_active ? "1" : "0";
        toast(active.is_active ? "دسته فعال شد." : "دسته غیرفعال شد.");
      } else if (action === "category-commercial" && card) {
        await request("POST", url(cfg.categoryUpdateUrlTemplate, card.dataset.categoryId), { is_commercial: trigger.checked ? "1" : "0" });
        toast(trigger.checked ? "دسته تجاری شد." : "دسته از حالت تجاری خارج شد.");
      } else if (action === "category-color" && card) {
        var color = await request("POST", url(cfg.categoryUpdateUrlTemplate, card.dataset.categoryId), { color: trigger.value });
        var dot = card.querySelector("[data-color-dot]");
        if (dot) dot.style.background = color.color;
        toast("رنگ دسته تغییر کرد.");
      } else if (action === "keyword-type" && row) {
        var typed = await request("POST", url(cfg.typeUrlTemplate, row.dataset.keywordId), { strength: trigger.value });
        applyCounts(typed.counts);
        toast("نوع کلیدواژه تغییر کرد.");
      } else if (action === "keyword-score" && row) {
        var scoreBody = {};
        scoreBody[trigger.dataset.field] = trigger.value;
        var scored = await request("POST", url(cfg.scoresUrlTemplate, row.dataset.keywordId), scoreBody);
        syncKeywordType(row, scored);
        applyCounts(scored.counts);
        toast("امتیاز کلیدواژه ذخیره شد.");
      } else if (action === "keyword-mode" && row) {
        var moded = await request("POST", url(cfg.scoresUrlTemplate, row.dataset.keywordId), { match_mode: trigger.value });
        syncKeywordType(row, moded);
        applyCounts(moded.counts);
        toast("حالت تطبیق ذخیره شد.");
      } else if (action === "keyword-toggle" && row) {
        var toggled = await request("POST", url(cfg.toggleUrlTemplate, row.dataset.keywordId));
        row.classList.toggle("is-inactive", !toggled.is_active);
        applyCounts(toggled.counts);
        toast(toggled.is_active ? "کلیدواژه فعال شد." : "کلیدواژه غیرفعال شد.");
      }
    } catch (error) {
      toast(error.message, "error");
    }
  });

  document.addEventListener("blur", function (event) {
    var target = event.target.closest('[data-action="rename-category"]');
    if (target) {
      var card = target.closest(".kw-cat");
      var original = target.dataset.original || "";
      var value = target.textContent.replace(/\s+/g, " ").trim();
      if (!value || value === original) { target.textContent = original; return; }
      request("POST", url(cfg.categoryRenameUrlTemplate, card.dataset.categoryId), { name: value })
        .then(function (payload) {
          target.textContent = payload.name;
          target.dataset.original = payload.name;
          card.dataset.categoryName = payload.name;
          toast("نام دسته ویرایش شد.");
        })
        .catch(function (error) {
          target.textContent = original;
          toast(error.message, "error");
        });
    }
    var phrase = event.target.closest('[data-action="rename-keyword"]');
    if (phrase) renameKeyword(phrase);
  }, true);

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      if (modal && !modal.hidden) { closeModals(); return; }
      if (drawer && !drawer.hidden) { closeDrawer(); return; }
    }
    var editable = event.target.closest('[contenteditable="true"]');
    if (!editable) return;
    if (event.key === "Enter") {
      event.preventDefault();
      editable.blur();
    } else if (event.key === "Escape") {
      event.preventDefault();
      editable.textContent = editable.dataset.original || editable.textContent;
      editable.blur();
    }
  });

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (form.matches(".kw-add-form")) { event.preventDefault(); quickAdd(form); return; }
    if (form.matches(".kw-bulk-add-form")) { event.preventDefault(); bulkAdd(form); return; }
    if (form.id === "ws-add-category-form") { event.preventDefault(); addCategory(form); return; }
    if (form.matches(".preview-form")) { event.preventDefault(); submitPreview(form); return; }
    if (form.id === "ws-search-form" || form.id === "channel-filters") { /* handled below */ }
  });

  var searchForm = document.getElementById("ws-search-form");
  if (searchForm) {
    searchForm.addEventListener("submit", function (event) {
      event.preventDefault();
      runSearch();
    });
  }
  if (searchInput) {
    var timer = null;
    searchInput.addEventListener("input", function () {
      window.clearTimeout(timer);
      timer = window.setTimeout(function () {
        if (!searchInput.value.trim()) runSearch();
      }, 240);
    });
  }

  document.querySelectorAll("[data-ws-filter]").forEach(function (button) {
    button.addEventListener("click", function () { setFilter(button.dataset.wsFilter); });
  });

  var densityButton = document.getElementById("ws-density");
  if (densityButton) {
    densityButton.addEventListener("click", function () {
      var comfortable = localStorage.getItem("ws-density") === "comfort";
      localStorage.setItem("ws-density", comfortable ? "compact" : "comfort");
      applyDensity();
    });
  }

  var importMode = document.getElementById("ws-import-mode");
  if (importMode) {
    var confirmRow = document.querySelector(".ws-replace-confirm");
    var syncImportMode = function () {
      if (confirmRow) confirmRow.hidden = importMode.value !== "replace";
    };
    importMode.addEventListener("change", syncImportMode);
    syncImportMode();
  }

  if (drawerBackdrop) drawerBackdrop.addEventListener("click", closeDrawer);
  if (modalBackdrop) modalBackdrop.addEventListener("click", closeModals);

  applyDensity();
  applyAdvanced();
  if (workspace && workspace.dataset.openPanel) openDrawer(workspace.dataset.openPanel);
})();
