/* Friendly multi-select filter groups: each option toggles, "only this" keeps one. */
(function () {
  "use strict";

  function groupCheckboxes(group, name) {
    return group.querySelectorAll(
      'input[type="checkbox"][name="' + name + '"]'
    );
  }

  function selectOnly(button) {
    var group = button.closest("[data-multi-group]");
    if (!group) return;
    var form = group.closest("form");
    var first = group.querySelector('input[type="checkbox"]');
    var name =
      group.getAttribute("data-multi-name") ||
      (first ? first.getAttribute("name") : "");
    if (!name) return;
    var value = button.getAttribute("data-value");

    groupCheckboxes(group, name).forEach(function (checkbox) {
      checkbox.checked = checkbox.value === value;
    });

    if (form) {
      // "Only this category" always means "has this category", never exclude.
      if (name === "cats") {
        var logic = form.querySelector('select[name="cat_logic"]');
        if (logic) {
          logic.value = "and";
          logic.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }
      var target = group.querySelector(
        'input[type="checkbox"][name="' + name + '"][value="' + value + '"]'
      );
      if (target) {
        target.dispatchEvent(new Event("change", { bubbles: true }));
      }
      if (form.requestSubmit) {
        form.requestSubmit();
      } else {
        form.submit();
      }
    }
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-only-this]");
    if (!button) return;
    event.preventDefault();
    selectOnly(button);
  });
})();
