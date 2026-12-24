// Event form, in the calendar dialog and on its own page: show and require only the fields that apply.
(() => {
  const allDay = document.getElementById('all-day');
  const field = (id) => document.getElementById(id);

  function update() {
    document.querySelector('.timed').hidden = allDay.checked;
    document.querySelector('.allday').hidden = !allDay.checked;
    field('ev-start').required = !allDay.checked;
    field('ev-start-date').required = allDay.checked;
  }

  allDay.addEventListener('change', () => {
    // Keep the dates already chosen when switching to a whole-day event.
    for (const [timed, day] of [['ev-start', 'ev-start-date'], ['ev-end', 'ev-end-date']]) {
      if (allDay.checked && !field(day).value) field(day).value = field(timed).value.slice(0, 10);
    }
    update();
  });
  allDay.addEventListener('sync', update);
  const repeats = field('ev-repeats');
  const limit = () => { document.querySelector('.repeat-until').hidden = !repeats.value; };
  repeats.addEventListener('change', limit);
  limit();
  update();
})();
