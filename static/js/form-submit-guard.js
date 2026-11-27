/*
 * static/js/form-submit-guard.js
 *
 * Защита от двойной отправки форм в модальных окнах и форм с атрибутом
 * data-single-submit: после первого submit кнопки отключаются, повторные
 * submit-события игнорируются. При возврате на страницу (pageshow, в том
 * числе из bfcache) блокировка снимается — form можно отправить заново.
 */
(function () {
  var LOCKED = "data-submit-locked";

  function guarded(form) {
    return form && (form.hasAttribute("data-single-submit") || form.closest(".modal"));
  }

  function setButtonsDisabled(form, disabled) {
    var buttons = form.querySelectorAll('button[type="submit"], input[type="submit"]');
    Array.prototype.forEach.call(buttons, function (button) {
      button.disabled = disabled;
    });
  }

  function unlock(form) {
    if (form.getAttribute(LOCKED) === "1") {
      form.removeAttribute(LOCKED);
      setButtonsDisabled(form, false);
    }
  }

  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!guarded(form)) {
      return;
    }
    if (form.getAttribute(LOCKED) === "1") {
      event.preventDefault();
      return;
    }
    form.setAttribute(LOCKED, "1");
    setButtonsDisabled(form, true);
  });

  window.addEventListener("pageshow", function () {
    Array.prototype.forEach.call(
      document.querySelectorAll("form[" + LOCKED + '="1"], .modal form'),
      unlock
    );
  });
})();
