(function () {
  "use strict";

  function withoutDigits(text) {
    return String(text || "").replace(/\d/g, "");
  }

  function init() {
    document.querySelectorAll("[data-no-digits='true']").forEach(function (field) {
      if (field.dataset.noDigitsReady === "true") {
        return;
      }
      field.addEventListener("beforeinput", function (event) {
        if (event.data && /\d/.test(event.data)) {
          event.preventDefault();
        }
      });
      field.addEventListener("paste", function (event) {
        var clipboard = event.clipboardData || window.clipboardData;
        if (!clipboard) {
          return;
        }
        var text = clipboard.getData("text");
        var cleaned = withoutDigits(text);
        if (cleaned !== text) {
          event.preventDefault();
          field.setRangeText(cleaned, field.selectionStart, field.selectionEnd, "end");
          field.dispatchEvent(new Event("input", { bubbles: true }));
        }
      });
      field.dataset.noDigitsReady = "true";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  document.addEventListener("shown.bs.modal", init);
})();
