document.addEventListener('DOMContentLoaded', function () {
  var selectAllBtn = document.getElementById('select-all-btn');
  if (!selectAllBtn) return;

  function allAreChecked() {
    var boxes = document.querySelectorAll('.notif-checkbox');
    return boxes.length > 0 && Array.prototype.every.call(boxes, function (cb) {
      return cb.checked;
    });
  }

  function updateButtonText() {
    selectAllBtn.textContent = allAreChecked() ? 'Снять выделение' : 'Выбрать все';
  }

  selectAllBtn.addEventListener('click', function () {
    var boxes = document.querySelectorAll('.notif-checkbox');
    var shouldCheck = !allAreChecked();
    boxes.forEach(function (cb) { cb.checked = shouldCheck; });
    updateButtonText();
  });

  document.querySelectorAll('.notif-checkbox').forEach(function (cb) {
    cb.addEventListener('change', updateButtonText);
  });

  updateButtonText();
});
