document.addEventListener('DOMContentLoaded', function () {
  var selectAllBtn = document.getElementById('select-all-btn');
  if (selectAllBtn) {
    selectAllBtn.addEventListener('click', function () {
      document.querySelectorAll('.notif-checkbox').forEach(function (cb) {
        cb.checked = true;
      });
    });
  }
});