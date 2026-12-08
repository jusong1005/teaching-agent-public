(function () {
  try {
    var t = localStorage.getItem('ta.theme') || 'light';
    var dark =
      t === 'dark' ||
      (t === 'system' && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    document.documentElement.style.backgroundColor = dark ? '#0d1014' : '#f6f7f9';
  } catch (_) {}
})();
