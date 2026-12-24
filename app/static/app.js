// Shared behaviour for every page. Forms, links and menus keep working without it.
(() => {
  const menus = [...document.querySelectorAll('.workspace-header details, .more-actions')];
  document.addEventListener('click', (event) => {
    for (const menu of menus) if (!menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', (event) => {
    const menu = event.key === 'Escape' && menus.find((item) => item.open);
    if (!menu) return;
    menu.open = false;
    menu.querySelector('summary').focus();
  });

  document.addEventListener('click', (event) => {
    event.target.closest('[data-close-dialog]')?.closest('dialog')?.close();
  });

  for (const button of document.querySelectorAll('[data-print]')) {
    button.hidden = false;
    button.addEventListener('click', () => print());
  }

  // data-copy="id" copies the value of that field. Without this script the field can still be selected.
  for (const button of document.querySelectorAll('[data-copy]')) {
    if (!navigator.clipboard) continue;
    button.hidden = false;
    button.addEventListener('click', async () => {
      const field = document.getElementById(button.dataset.copy);
      try { await navigator.clipboard.writeText(field.value); } catch { field.focus(); return; }
      button.querySelector('[role=status]').textContent = button.dataset.copied;
    });
  }

  for (const field of document.querySelectorAll('[data-select]')) field.addEventListener('focus', () => field.select());

  // On a narrow screen the current tab may be past the edge.
  document.querySelector('.section-tabs [aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });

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
