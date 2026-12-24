// Buttons that write @name where the cursor is. Typing it by hand works too.
(() => {
  for (const row of document.querySelectorAll('[data-mentions]')) {
    const text = document.getElementById(row.dataset.mentions);
    row.hidden = false;
    row.addEventListener('click', (event) => {
      const name = event.target.closest('button')?.dataset.name;
      if (!name) return;
      const before = text.value.slice(0, text.selectionStart);
      text.setRangeText(`${before && !/\s$/.test(before) ? ' ' : ''}@${name} `, text.selectionStart, text.selectionEnd, 'end');
      text.focus();
    });
  }
})();
