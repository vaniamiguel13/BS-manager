// Shared behaviour for every page. Forms, links and menus keep working without it.
(() => {
  const accountMenu = document.querySelector('.account-menu');
  if (accountMenu) {
    document.addEventListener('click', (event) => {
      if (!accountMenu.contains(event.target)) accountMenu.open = false;
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && accountMenu.open) {
        accountMenu.open = false;
        accountMenu.querySelector('summary').focus();
      }
    });
  }

  document.addEventListener('click', (event) => {
    event.target.closest('[data-close-dialog]')?.closest('dialog')?.close();
  });

  // Ask before destructive actions, and send each form once: a second click while the first request
  // is on its way would duplicate the record or replace its confirmation with a conflict message.
  const release = (form) => { delete form.dataset.sending; };
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (event.defaultPrevented || form.method !== 'post') return;
    if (form.dataset.sending || (form.dataset.confirm && !confirm(form.dataset.confirm))) {
      event.preventDefault();
      return;
    }
    form.dataset.sending = 'true';
    setTimeout(release, 10000, form); // Allow another try if the network never answers.
  });
  window.addEventListener('pageshow', () => document.querySelectorAll('form[data-sending]').forEach(release));
})();
