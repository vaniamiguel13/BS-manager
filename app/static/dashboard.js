// A dashboard left open past midnight still shows yesterday and would log work on that date.
// Refresh it, unless something has been typed.
(() => {
  const { day, timezone } = document.querySelector('.dashboard-top').dataset;
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' });
  const untouched = () => Array.from(document.querySelectorAll('main input:not([type=hidden])'), (input) => input.value).join('') === '';
  const refresh = () => { if (!document.hidden && today.format(new Date()) !== day && untouched()) location.reload(); };
  document.addEventListener('visibilitychange', refresh);
  setInterval(refresh, 60000);
})();
