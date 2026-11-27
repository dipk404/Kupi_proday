(function () {
  "use strict";

  function addCounter(field) {
    if (field.dataset.charCounterReady === "true") {
      return;
    }
    var limit = Number(field.getAttribute("maxlength"));
    if (!Number.isFinite(limit) || limit <= 0) {
      return;
    }

    var counter = document.createElement("span");
    counter.className = "char-counter";
    counter.setAttribute("aria-live", "polite");

    function update() {
      var length = (field.value || "").length;
      counter.textContent = length + " / " + limit;
      counter.classList.toggle("char-counter-over", length > limit);
    }

    field.insertAdjacentElement("afterend", counter);
    field.addEventListener("input", update);
    field.addEventListener("change", update);
    update();
    field.dataset.charCounterReady = "true";
  }

  function init() {
    var selector =
      "textarea[maxlength], input[type='text'][maxlength], " +
      "input[type='email'][maxlength], input[type='password'][maxlength], " +
      "input[type='tel'][maxlength]";
    document.querySelectorAll(selector).forEach(addCounter);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
  document.addEventListener("shown.bs.modal", init);
})();
