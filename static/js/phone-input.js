(function () {
  "use strict";

  function clean(value) {
    var raw = String(value || "");
    var plus = raw.trim().charAt(0) === "+" ? "+" : "";
    return plus + raw.replace(/\D/g, "");
  }

  function sanitize(field) {
    var cleaned = clean(field.value);
    if (field.value !== cleaned) {
      field.value = cleaned;
    }
  }

  function init() {
    document.querySelectorAll("input[data-phone='true'], input[type='tel']").forEach(function (field) {
      if (field.dataset.phoneReady === "true") {
        return;
      }
      sanitize(field);
      field.addEventListener("input", function () {
        sanitize(field);
      });
      field.addEventListener("paste", function () {
        // afterinput обработает вставку; здесь только убираем мусор сразу.
        window.setTimeout(function () {
          sanitize(field);
        }, 0);
      });
      field.addEventListener("beforeinput", function (event) {
        if (!event.data) {
          return;
        }
        var value = field.value;
        var position = field.selectionStart;
        var invalid = Array.from(event.data).some(function (char) {
          if (/\d/.test(char)) {
            return false;
          }
          return !(char === "+" && position === 0 && !value.startsWith("+"));
        });
        if (invalid) {
          event.preventDefault();
        }
      });
      field.dataset.phoneReady = "true";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  document.addEventListener("shown.bs.modal", init);
})();
