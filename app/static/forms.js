// Optional help for longer forms. Every field works without it.
(() => {
  // data-when="stage=ganho,perdido" shows a block only while that field has one of the values.
  for (const block of document.querySelectorAll('[data-when]')) {
    const [name, values] = block.dataset.when.split('=');
    const source = block.closest('form').elements[name];
    const update = () => { block.hidden = !values.split(',').includes(source.value); };
    source.addEventListener('change', update);
    update();
  }

  // Refuse a file that is too large before sending it, so the rest of the form is not lost.
  for (const input of document.querySelectorAll('input[type=file][data-max-size]')) {
    input.addEventListener('change', () => {
      const file = input.files[0];
      input.setCustomValidity(file && file.size > Number(input.dataset.maxSize) ? input.dataset.tooLarge : '');
      input.reportValidity();
    });
  }
})();
