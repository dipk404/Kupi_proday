document.addEventListener('DOMContentLoaded', function () {
  var bars = document.querySelectorAll('[data-progress]');
  bars.forEach(function (bar) {
    var value = parseFloat(bar.getAttribute('data-progress'));
    if (!Number.isFinite(value)) return;
    var clamped = Math.min(100, Math.max(0, value));
    bar.style.width = clamped + '%';
  });
});
