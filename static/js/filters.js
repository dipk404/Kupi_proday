/*
 * static/js/filters.js
 *
 * Сворачивание блоков фильтров (partials/filter_bar.html и filter_card.html).
 * Состояние запоминается в localStorage, но блок не сворачивается, если в GET
 * есть непустой фильтр или у формы есть ошибки: в этом случае сервер ставит
 * data-filters-lock-expanded="1".
 */
document.addEventListener('DOMContentLoaded', function () {
  var STORAGE_PREFIX = 'filters-collapsed:';

  function readCollapsed(key) {
    try {
      return window.localStorage.getItem(key) === '1';
    } catch (error) {
      return false;
    }
  }

  function writeCollapsed(key, value) {
    try {
      window.localStorage.setItem(key, value ? '1' : '0');
    } catch (error) {
      // Приватный режим или переполненное хранилище — просто не запоминаем.
    }
  }

  document.querySelectorAll('[data-filters-block]').forEach(function (block) {
    var body = block.querySelector('[data-filters-body]');
    var toggle = block.querySelector('[data-filters-toggle]');
    if (!body || !toggle || !window.bootstrap) {
      return;
    }

    var key = STORAGE_PREFIX + body.id;
    var locked = block.getAttribute('data-filters-lock-expanded') === '1';
    var collapse = window.bootstrap.Collapse.getOrCreateInstance(body, { toggle: false });

    function setToggleLabel(expanded) {
      toggle.textContent = expanded ? 'Свернуть' : 'Развернуть';
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }

    body.addEventListener('shown.bs.collapse', function () {
      setToggleLabel(true);
      if (!locked) {
        writeCollapsed(key, false);
      }
    });

    body.addEventListener('hidden.bs.collapse', function () {
      setToggleLabel(false);
      if (!locked) {
        writeCollapsed(key, true);
      }
    });

    if (locked) {
      collapse.show();
      setToggleLabel(true);
      return;
    }

    if (readCollapsed(key)) {
      collapse.hide();
      setToggleLabel(false);
    } else {
      setToggleLabel(true);
    }
  });
});
