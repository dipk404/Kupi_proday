/*
 * static/js/textarea-resize.js
 *
 * Изменение высоты поля ввода в модальных окнах за нижнюю ручку. Поле
 * оборачивается в .resizable-field, ниже появляется .field-resize-handle.
 * Высота задаётся через element.style (CSSOM), поэтому CSP не нарушается.
 *
 * Ручка работает мышью/пальцем (Pointer Events) и с клавиатуры (стрелки
 * вверх/вниз, шаг 24 px). При ручном изменении поле перестаёт растягиваться
 * как flex-элемент (класс .is-manual), а тело окна прокручивается. При
 * закрытии окна высота и класс сбрасываются.
 */
document.addEventListener('DOMContentLoaded', function () {
  var MIN_STEP = 24;
  var VIEWPORT_MARGIN = 40;

  function viewportHeight() {
    return document.documentElement.clientHeight || window.innerHeight;
  }

  function currentHeight(textarea) {
    return textarea.getBoundingClientRect().height;
  }

  function minHeight(textarea) {
    var value = parseFloat(window.getComputedStyle(textarea).minHeight);
    return isNaN(value) ? 96 : value;
  }

  function setHeight(textarea, height) {
    var min = minHeight(textarea);
    var max = Math.max(min, viewportHeight() - VIEWPORT_MARGIN);
    var value = Math.min(Math.max(height, min), max);
    textarea.style.height = Math.round(value) + 'px';
    if (textarea.parentNode) {
      textarea.parentNode.classList.add('is-manual');
    }
  }

  function trackPointer(event, textarea) {
    var handle = event.currentTarget;
    var pointerId = event.pointerId;
    var startY = event.clientY;
    var startHeight = currentHeight(textarea);

    if (handle.setPointerCapture) {
      handle.setPointerCapture(pointerId);
    }

    function move(moveEvent) {
      if (moveEvent.pointerId !== pointerId) {
        return;
      }
      setHeight(textarea, startHeight + (moveEvent.clientY - startY));
    }

    function finish(finishEvent) {
      if (finishEvent.pointerId !== pointerId) {
        return;
      }
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', finish);
      handle.removeEventListener('pointercancel', finish);
      if (handle.hasPointerCapture && handle.hasPointerCapture(pointerId)) {
        handle.releasePointerCapture(pointerId);
      }
    }

    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', finish);
    handle.addEventListener('pointercancel', finish);
  }

  function startResize(event, textarea) {
    if (!event.isPrimary || event.button !== 0) {
      return;
    }
    event.preventDefault();
    trackPointer(event, textarea);
  }

  function handleKeyDown(event, textarea) {
    var delta = 0;
    if (event.key === 'ArrowUp') {
      delta = -MIN_STEP;
    } else if (event.key === 'ArrowDown') {
      delta = MIN_STEP;
    } else {
      return;
    }
    event.preventDefault();
    setHeight(textarea, currentHeight(textarea) + delta);
  }

  function enhance(textarea) {
    if (textarea.dataset.resizeReady === '1') {
      return;
    }
    textarea.dataset.resizeReady = '1';

    var wrapper = document.createElement('div');
    wrapper.className = 'resizable-field';
    textarea.parentNode.insertBefore(wrapper, textarea);
    wrapper.appendChild(textarea);

    var handle = document.createElement('div');
    handle.className = 'field-resize-handle';
    handle.setAttribute('role', 'separator');
    handle.setAttribute('aria-orientation', 'horizontal');
    handle.setAttribute('aria-label', 'Изменить высоту поля');
    handle.setAttribute('tabindex', '0');
    handle.addEventListener('pointerdown', function (event) {
      startResize(event, textarea);
    });
    handle.addEventListener('keydown', function (event) {
      handleKeyDown(event, textarea);
    });
    wrapper.appendChild(handle);
  }

  function enhanceAll(root) {
    var textareas = root.querySelectorAll('.modal textarea');
    for (var index = 0; index < textareas.length; index += 1) {
      if (textareas[index].closest('[data-modal-static]')) {
        continue;
      }
      enhance(textareas[index]);
    }
  }

  function reset(modal) {
    var wrappers = modal.querySelectorAll('.resizable-field');
    for (var index = 0; index < wrappers.length; index += 1) {
      wrappers[index].classList.remove('is-manual');
      var textarea = wrappers[index].querySelector('textarea');
      if (textarea) {
        textarea.style.height = '';
      }
    }
  }

  enhanceAll(document);

  document.addEventListener('shown.bs.modal', function (event) {
    enhanceAll(event.target);
  });

  document.addEventListener('hidden.bs.modal', function (event) {
    reset(event.target);
  });
});
