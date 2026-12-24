// Dragging a card fills in and sends the same form as the button on the card.
(() => {
  const board = document.querySelector('[data-board]');
  let card = null;
  const clear = () => board.querySelectorAll('.is-target').forEach((column) => column.classList.remove('is-target'));
  board.addEventListener('dragstart', (event) => {
    card = event.target.closest('.board-card');
    if (!card) return;
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', '');
    card.classList.add('is-dragging');
  });
  board.addEventListener('dragend', () => { card?.classList.remove('is-dragging'); card = null; clear(); });
  board.addEventListener('dragover', (event) => {
    const column = event.target.closest('.board-column');
    if (!card || !column) return;
    event.preventDefault();
    if (!column.classList.contains('is-target')) { clear(); column.classList.add('is-target'); }
  });
  board.addEventListener('drop', (event) => {
    const column = event.target.closest('.board-column');
    if (!card || !column) return;
    event.preventDefault();
    if (column.contains(card)) return;
    const form = card.querySelector('.board-move form');
    form.elements[board.dataset.board].value = column.dataset.value;
    form.requestSubmit();
  });
})();
