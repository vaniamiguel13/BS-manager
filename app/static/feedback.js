// Send feedback without leaving the page, so a half-filled form behind the dialog is not lost.
(() => {
  const dialog = document.getElementById('feedback-dialog');
  if (!dialog?.showModal) return; // The link opens the full page instead.
  const form = dialog.querySelector('form');
  const sent = dialog.querySelector('.feedback-sent');
  const problem = form.querySelector('.flash-error');
  const button = form.querySelector('.btn-primary');

  document.addEventListener('click', (event) => {
    const link = event.target.closest('[data-feedback]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    const menu = link.closest('details');
    if (menu) menu.open = false;
    if (form.hidden) {
      form.reset();
      form.hidden = false;
      sent.hidden = true;
    }
    dialog.showModal();
    form.elements.namedItem('body').focus();
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    problem.hidden = true;
    try {
      const response = await fetch(form.action, {
        method: 'POST', body: new FormData(form), headers: {'Accept': 'application/json'},
      });
      if (response.redirected) throw new Error(form.dataset.expired);
      if (response.status !== 201) {
        const answer = await response.json().catch(() => ({}));
        throw new Error(answer.error || form.dataset.failed);
      }
      form.hidden = true;
      sent.hidden = false;
      sent.querySelector('p').focus();
    } catch (error) {
      problem.textContent = error instanceof TypeError ? form.dataset.failed : error.message;
      problem.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
})();
