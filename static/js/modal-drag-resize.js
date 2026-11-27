/*
 * static/js/modal-drag-resize.js
 *
 * Перемещение модального окна Bootstrap за заголовок и изменение размера
 * за любой из восьми краёв/углов. Позиция и размеры задаются через
 * element.style (CSSOM), поэтому CSP не нарушается.
 *
 * На shown.bs.modal к .modal-content добавляются невидимые ручки, на
 * hidden.bs.modal инлайн-стили сбрасываются — окно снова открывается
 * по центру. На экранах уже 576 px функция отключена.
 */
document.addEventListener('DOMContentLoaded', function () {
  var MIN_WIDTH = 320;
  var MIN_HEIGHT = 200;
  var VISIBLE_HEADER = 40;
  var MIN_VIEWPORT = 576;
  var DIRECTIONS = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw'];
  var INTERACTIVE =
    'button, a, input, select, textarea, label, [role="tab"], [data-bs-dismiss="modal"]';

  function viewportWidth() {
    return document.documentElement.clientWidth || window.innerWidth;
  }

  function viewportHeight() {
    return document.documentElement.clientHeight || window.innerHeight;
  }

  function clamp(value, min, max) {
    return Math.min(Math.max(value, min), max);
  }

  function apply(dialog, left, top, width, height) {
    dialog.style.left = Math.round(left) + 'px';
    dialog.style.top = Math.round(top) + 'px';
    if (typeof width === 'number') {
      dialog.style.width = Math.round(width) + 'px';
    }
    if (typeof height === 'number') {
      dialog.style.height = Math.round(height) + 'px';
    }
  }

  function trackPointer(event, onMove) {
    var target = event.currentTarget;
    var pointerId = event.pointerId;
    if (target.setPointerCapture) {
      target.setPointerCapture(pointerId);
    }

    function move(ev) {
      if (ev.pointerId !== pointerId) {
        return;
      }
      onMove(ev);
    }

    function finish(ev) {
      if (ev.pointerId !== pointerId) {
        return;
      }
      target.removeEventListener('pointermove', move);
      target.removeEventListener('pointerup', finish);
      target.removeEventListener('pointercancel', finish);
      if (target.hasPointerCapture && target.hasPointerCapture(pointerId)) {
        target.releasePointerCapture(pointerId);
      }
    }

    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', finish);
    target.addEventListener('pointercancel', finish);
  }

  function startDrag(event, dialog) {
    if (!event.isPrimary || event.button !== 0) {
      return;
    }
    if (event.target.closest(INTERACTIVE)) {
      return;
    }
    event.preventDefault();

    var rect = dialog.getBoundingClientRect();
    var startX = event.clientX;
    var startY = event.clientY;

    trackPointer(event, function (moveEvent) {
      var left = rect.left + (moveEvent.clientX - startX);
      var top = rect.top + (moveEvent.clientY - startY);
      left = clamp(left, VISIBLE_HEADER - rect.width, viewportWidth() - VISIBLE_HEADER);
      top = clamp(top, 0, viewportHeight() - VISIBLE_HEADER);
      apply(dialog, left, top);
    });
  }

  function startResize(event, dialog, direction) {
    if (!event.isPrimary || event.button !== 0) {
      return;
    }
    event.preventDefault();

    var rect = dialog.getBoundingClientRect();
    var startX = event.clientX;
    var startY = event.clientY;
    var startLeft = rect.left;
    var startTop = rect.top;
    var startWidth = rect.width;
    var startHeight = rect.height;

    trackPointer(event, function (moveEvent) {
      var dx = moveEvent.clientX - startX;
      var dy = moveEvent.clientY - startY;
      var left = startLeft;
      var top = startTop;
      var width = startWidth;
      var height = startHeight;

      if (direction.indexOf('e') !== -1) {
        width = startWidth + dx;
      }
      if (direction.indexOf('s') !== -1) {
        height = startHeight + dy;
      }
      if (direction.indexOf('w') !== -1) {
        width = startWidth - dx;
        left = startLeft + dx;
      }
      if (direction.indexOf('n') !== -1) {
        height = startHeight - dy;
        top = startTop + dy;
      }

      if (width < MIN_WIDTH) {
        if (direction.indexOf('w') !== -1) {
          left = startLeft + startWidth - MIN_WIDTH;
        }
        width = MIN_WIDTH;
      }
      if (height < MIN_HEIGHT) {
        if (direction.indexOf('n') !== -1) {
          top = startTop + startHeight - MIN_HEIGHT;
        }
        height = MIN_HEIGHT;
      }

      left = clamp(left, VISIBLE_HEADER - width, viewportWidth() - VISIBLE_HEADER);
      top = clamp(top, 0, viewportHeight() - VISIBLE_HEADER);
      apply(dialog, left, top, width, height);
    });
  }

  function reset(dialog) {
    dialog.style.position = '';
    dialog.style.left = '';
    dialog.style.top = '';
    dialog.style.width = '';
    dialog.style.height = '';
    dialog.style.margin = '';
    dialog.style.maxWidth = '';
  }

  function enhance(modal) {
    if (modal.hasAttribute('data-modal-static')) {
      return;
    }
    var dialog = modal.querySelector('.modal-dialog');
    var content = modal.querySelector('.modal-content');
    var header = modal.querySelector('.modal-header');
    if (!dialog || !content || !header) {
      return;
    }

    if (dialog.dataset.dragReady !== '1') {
      dialog.dataset.dragReady = '1';
      DIRECTIONS.forEach(function (direction) {
        var handle = document.createElement('div');
        handle.className = 'modal-resize-handle';
        handle.setAttribute('data-dir', direction);
        handle.addEventListener('pointerdown', function (event) {
          startResize(event, dialog, direction);
        });
        content.appendChild(handle);
      });
      header.addEventListener('pointerdown', function (event) {
        startDrag(event, dialog);
      });
    }

    var rect = dialog.getBoundingClientRect();
    dialog.style.margin = '0';
    dialog.style.position = 'fixed';
    dialog.style.maxWidth = 'none';
    apply(dialog, rect.left, rect.top, rect.width);
  }

  document.addEventListener('shown.bs.modal', function (event) {
    if (viewportWidth() < MIN_VIEWPORT) {
      return;
    }
    enhance(event.target);
  });

  document.addEventListener('hidden.bs.modal', function (event) {
    var dialog = event.target.querySelector('.modal-dialog');
    if (dialog) {
      reset(dialog);
    }
  });
});
