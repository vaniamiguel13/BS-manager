// Team calendar. Labels, locale and addresses come from the page's JSON block.
(() => {
  const config = JSON.parse(document.getElementById('calendar-config').textContent);
  const field = (id) => document.getElementById(id);
  const eventDialog = field('event-dialog');
  const detailDialog = field('detail-dialog');
  const loadError = field('calendar-error');
  const allDay = field('all-day');

  field('new-event').addEventListener('click', (event) => {
    event.preventDefault();
    eventDialog.showModal();
  });

  function describeWhen({ start, end, allDay: wholeDays }) {
    const format = new Intl.DateTimeFormat(document.documentElement.lang === 'en' ? 'en-GB' : 'pt-PT',
      wholeDays ? { dateStyle: 'full' } : { dateStyle: 'full', timeStyle: 'short', hour12: false });
    if (!end) return format.format(start);
    const last = new Date(end);
    if (wholeDays) last.setDate(last.getDate() - 1); // The feed's end day is exclusive.
    return format.formatRange(start, last);
  }

  const calendar = new FullCalendar.Calendar(field('calendar'), {
    locale: config.locale,
    buttonIcons: false,
    buttonText: config.buttons,
    firstDay: 1,
    height: 'auto',
    initialDate: config.date || undefined,
    initialView: window.innerWidth < 700 ? 'listMonth' : 'dayGridMonth',
    headerToolbar: { left: 'title', center: '', right: 'prev,next today dayGridMonth,timeGridWeek,listMonth' },
    dayMaxEvents: 3,
    // The link opens a list of that day, so it is announced as a button.
    moreLinkDidMount: ({ el }) => el.setAttribute('role', 'button'),
    fixedWeekCount: false,
    eventTimeFormat: { hour: '2-digit', minute: '2-digit', hour12: false },
    slotLabelFormat: { hour: '2-digit', minute: '2-digit', hour12: false },
    listDayFormat: { weekday: 'long', day: 'numeric', month: 'long' },
    listDaySideFormat: false,
    scrollTime: '08:00:00',
    nowIndicator: true,
    eventClassNames: (info) => (info.event.extendedProps.kind === 'feriado' ? ['calendar-holiday'] : []),
    events: config.eventsUrl,
    selectable: true,
    eventSourceFailure: () => { loadError.hidden = false; },
    eventSourceSuccess: () => { loadError.hidden = true; },
    select(info) {
      // Prefill the form with the selected interval.
      allDay.checked = info.allDay;
      allDay.dispatchEvent(new Event('sync'));
      if (info.allDay) {
        const end = new Date(info.endStr.slice(0, 10) + 'T00:00:00Z');
        end.setUTCDate(end.getUTCDate() - 1);
        field('ev-start-date').value = info.startStr;
        field('ev-end-date').value = end.toISOString().slice(0, 10);
      } else {
        field('ev-start').value = info.startStr.slice(0, 16);
        field('ev-end').value = info.endStr.slice(0, 16);
      }
      eventDialog.showModal();
    },
    eventClick({ event }) {
      if (event.display === 'background') return;
      const details = event.extendedProps;
      field('detail-title').textContent = event.title;
      field('detail-when').textContent = describeWhen(event);
      field('detail-author').hidden = !details.author;
      field('detail-author').textContent = details.author ? `${config.createdBy} ${details.author}` : '';
      field('detail-desc').textContent = details.description || '';
      const link = field('detail-link').querySelector('a');
      link.parentElement.hidden = !details.linkUrl;
      link.textContent = details.link || '';
      if (details.linkUrl) link.href = details.linkUrl;
      const editable = details.kind === 'evento' && details.canEdit;
      const remove = field('detail-delete');
      const edit = field('detail-edit');
      const open = field('detail-open');
      open.hidden = !details.pageUrl;
      if (details.pageUrl) open.href = details.pageUrl;
      edit.hidden = !editable;
      remove.hidden = !editable || details.repeats; // Its page tells one day apart from the whole series.
      if (editable) {
        field('detail-version').value = details.version;
        remove.action = config.deleteUrl.replace('/0/', `/${event.id}/`);
        edit.href = config.editUrl.replace('/0/', `/${event.id}/`);
      }
      detailDialog.showModal();
    },
  });
  calendar.render();
})();
