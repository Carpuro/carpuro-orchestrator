/* Apply the saved choice before styles paint. Storage may be unavailable in WebView. */
(() => {
  const root = document.documentElement;
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  const valid = value => ['system', 'light', 'dark'].includes(value) ? value : 'system';
  let choice = 'system';
  try { choice = valid(localStorage.getItem('nexo.theme')); } catch (_) {}
  function apply(value, save = false) {
    choice = valid(value);
    root.dataset.theme = choice;
    if (save) { try { localStorage.setItem('nexo.theme', choice); } catch (_) {} }
    window.dispatchEvent(new Event('nexo-theme-change'));
  }
  window.nexoTheme = { get: () => choice, set: value => apply(value, true),
    isDark: () => choice === 'dark' || choice === 'system' && system.matches };
  system.addEventListener('change', () => { if (choice === 'system') apply(choice); });
  window.addEventListener('storage', event => { if (event.key === 'nexo.theme' || event.key === null) apply(event.newValue); });
  apply(choice);
})();
