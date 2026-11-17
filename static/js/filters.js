/*
 * static/js/filters.js
 *
 * Сворачивание блоков фильтров (partials/filter_bar.html и filter_card.html).
 * По умолчанию блок свёрнут; если фильтр активен или у формы есть ошибки,
 * сервер сразу рисует его развёрнутым. Состояние между загрузками не
 * запоминаем, поэтому скрипт только синхронизирует подпись и aria-expanded,
 * не разворачивая и не сворачивая блок при загрузке.
 */
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('[data-filters-block]').forEach(function (block) {
    var body = block.querySelector('[data-filters-body]');
    var toggle = block.querySelector('[data-filters-toggle]');
    if (!body || !toggle || !window.bootstrap) {
      return;
    }

    try {
      window.bootstrap.Collapse.getOrCreateInstance(body, { toggle: false });
    } catch (error) {
      return;
    }

    function setToggleLabel(expanded) {
      toggle.textContent = expanded ? 'Свернуть' : 'Развернуть';
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }

    body.addEventListener('shown.bs.collapse', function () {
      setToggleLabel(true);
    });

    body.addEventListener('hidden.bs.collapse', function () {
      setToggleLabel(false);
    });

    setToggleLabel(body.classList.contains('show'));
  });
});
