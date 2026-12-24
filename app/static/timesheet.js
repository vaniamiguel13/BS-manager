// Totals of the week while typing. The server shows the saved totals and checks every value again.
(() => {
  const table = document.querySelector('[data-timesheet] table');
  const hours = (text) => {
    const found = /^(?=[.,]?\d)(\d{0,4})(?:[.,](\d{1,4}))?$|^(\d{1,4})[:h]([0-5]\d)?$|^(\d{1,4}) ?m(?:in)?$/.exec(text.trim().toLowerCase());
    if (!found) return 0;
    if (found[5]) return found[5] / 60;
    if (found[3]) return Number(found[3]) + (found[4] || 0) / 60;
    return Number(`${found[1] || 0}.${found[2] || 0}`);
  };
  const show = (value) => {
    const minutes = Math.round(value * 60);
    return `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, '0')}`;
  };
  const update = () => {
    const days = Array(8).fill(0);
    for (const row of table.tBodies[0].rows) {
      let total = 0;
      row.querySelectorAll('.week-cell').forEach((cell, day) => {
        const value = hours(cell.querySelector('input:not([type=hidden])')?.value ?? cell.querySelector('[data-hours]').dataset.hours);
        total += value;
        days[day] += value;
      });
      days[7] += total;
      row.querySelector('[data-total]').textContent = show(total);
    }
    table.tFoot.querySelectorAll('td').forEach((cell, day) => { cell.textContent = show(days[day]); });
  };
  table.addEventListener('input', update);
  update();
})();
