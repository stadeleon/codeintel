/* Вкладка «Дні»: чиста логіка без DOM (розкладка шкали доби, формати, тексти розбіжностей).
   Дані — з GET /api/days і GET /api/days/{day}: знімок (algo 1) або живий перерахунок; час у знімку — цілі мікросекунди
   від початку доби (start_utc), секунди — з точністю до мілісекунд. Підписи часу — у поясі проєкту (tz). */
(function (root) {
  const US_PER_SEC = 1e6;

  /* «0 хв», «25 хв», «2 год», «2 год 05 хв» — так само, як у стендапі дня на сервері (standup.hm).
     Хвилини — найближча ціла, пів хвилини вгору (half-up): Math.round і на сервері math.floor(x + 0.5), а не round() Python (до парного). */
  function hm(sec) {
    if (!(sec > 0)) return '0 хв';
    const m = Math.round(sec / 60);
    if (m === 0) return 'менше хвилини';
    const h = Math.floor(m / 60), mm = m % 60;
    if (!h) return `${mm} хв`;
    return mm ? `${h} год ${String(mm).padStart(2, '0')} хв` : `${h} год`;
  }

  /* Зсув у хв із знаком для різниці: «+25 хв», «−25 хв» (мінус U+2212). */
  function signedMin(deltaSec) {
    const m = Math.sign(deltaSec) * Math.round(Math.abs(deltaSec) / 60);
    return (m < 0 ? '−' : '+') + hm(Math.abs(m) * 60);
  }

  /* Відрізки [a, b] (мкс від початку доби) → {left, width} у відсотках доби; нульову довжину не губимо (min-width — у CSS). */
  function layout(segs, daySec) {
    const total = daySec * US_PER_SEC;
    return (segs || []).map(([a, b]) => ({
      left: Math.round((a / total) * 100000) / 1000,
      width: Math.round(((b - a) / total) * 100000) / 1000,
      a, b,
    }));
  }

  /* HH:MM місцевого часу для зсуву від початку доби; зсув = довжина доби → «24:00». */
  function clock(startUtc, offsetUs, tz, daySec) {
    if (offsetUs >= daySec * US_PER_SEC) return '24:00';
    const t = new Date(Date.parse(startUtc) + Math.round(offsetUs / 1000));
    return new Intl.DateTimeFormat('uk-UA', {hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: tz}).format(t);
  }

  function rangeLabel(snap, a, b) {
    return `${clock(snap.start_utc, a, snap.tz, snap.day_seconds)}–${clock(snap.start_utc, b, snap.tz, snap.day_seconds)}`;
  }

  function rangesLabel(snap, segs) {
    return (segs || []).map(([a, b]) => rangeLabel(snap, a, b)).join(', ') || '—';
  }

  /* Ticks шкали: 00…24 кожні 3 год, на вузькому екрані — кожні 6 год. */
  function ticks(narrow) {
    const step = narrow ? 6 : 3, out = [];
    for (let h = 0; h <= 24; h += step) out.push(String(h).padStart(2, '0'));
    return out;
  }

  /* Рядки шкали: фактичний час, паралельно, потім тікети (ключ null → «Без тікета»). */
  function timeline(snap, titles) {
    const sec = snap.day_seconds;
    const rows = (snap.tickets || []).map((t) => {
      const segs = layout(t.segments, sec).map((s) => ({...s, open: isOpenPart(t.open_segments, s),
        title: rangeLabel(snap, s.a, s.b)}));
      return {key: t.key || 'Без тікета', title: (t.key && titles && titles[t.key]) || '', sec: t.sec, segs,
        aria: `${t.key || 'Без тікета'}: ${rangesLabel(snap, t.segments)}${(t.open_segments || []).length ? ' (запис відкритий)' : ''}`};
    });
    return {
      union: layout(snap.segments, sec).map((s) => ({...s, title: rangeLabel(snap, s.a, s.b)})),
      unionAria: `Фактичний час: ${rangesLabel(snap, snap.segments)}`,
      parallel: layout(snap.parallel_segments, sec).map((s) => ({...s, title: rangeLabel(snap, s.a, s.b)})),
      parallelAria: `Паралельно: ${rangesLabel(snap, snap.parallel_segments)}`,
      rows,
    };
  }

  function isOpenPart(openSegs, s) {
    return (openSegs || []).some(([a, b]) => s.a <= a && b === s.b);
  }

  /* Текст «Дані змінились після закриття» з відповіді day_get.diff. */
  function driftText(diff, titlesOfKeys) {
    if (!diff) return '';
    const parts = (diff.tickets || []).map((t) => `${t.key || 'без тікета'} — ${hm(t.live_sec)} (${signedMin(t.live_sec - t.snapshot_sec)})`);
    const out = [];
    if (parts.length) out.push(`Зараз: ${parts.join(', ')}.`);
    if ((diff.works_changed || []).length) out.push(`Змінено опис або тікети робіт: ${diff.works_changed.map((id) => '#' + id).join(', ')}.`);
    if (diff.calendar_sec && diff.calendar_sec[0] !== diff.calendar_sec[1])
      out.push(`Фактичний час: ${hm(diff.calendar_sec[0])} → ${hm(diff.calendar_sec[1])}.`);
    out.push('Знімок і підсумок дня лишились як були. Щоб оновити — «⋯» → Перевідкрити, потім Закрити.');
    return out.join(' ');
  }

  const STATE = {
    closed: {label: 'закрито', cls: 'c-closed'},
    reopened: {label: 'перевідкрито', cls: 'c-reopened'},
    pending: {label: 'чекає закриття', cls: 'c-pending'},
    due: {label: 'мав закритись', cls: 'c-due'},
  };

  /* Підписи рядка переліку. now — для підпису «чекає 06:00 30.11». */
  function listRow(d, closeAt) {
    const st = STATE[d.state] || STATE.pending;
    const [y, m, dd] = d.day.split('-');
    const next = new Date(Date.UTC(+y, +m - 1, +dd + 1));
    const nd = `${String(next.getUTCDate()).padStart(2, '0')}.${String(next.getUTCMonth() + 1).padStart(2, '0')}`;
    const wd = new Intl.DateTimeFormat('uk-UA', {weekday: 'short', timeZone: 'UTC'}).format(new Date(Date.UTC(+y, +m - 1, +dd)));
    let noStandup = '';
    if (!d.standup_id) noStandup = d.state === 'closed' ? 'порожній день' : 'після закриття';
    return {
      day: d.day, date: `${dd}.${m}`, wd, state: d.state, st: d.state === 'pending' ? `чекає ${closeAt} ${nd}` : st.label,
      stCls: st.cls, estimate: !!d.estimate,
      cal: d.calendar_sec > 0 ? hm(d.calendar_sec) : '0', sum: d.tickets_sum_sec > 0 ? hm(d.tickets_sum_sec) : '0',
      par: d.parallel_sec > 0 ? hm(d.parallel_sec) : '', over: d.parallel_sec > 0,
      notes: d.notes ? String(d.notes) : '—', standupId: d.standup_id, noStandup,
    };
  }

  /* Тікет у таблиці дня: роботи (#id, «відкритий»), коміти. */
  function ticketRows(snap, diff) {
    const works = Object.fromEntries((snap.works || []).map((w) => [w.id, w]));
    const driftBy = Object.fromEntries(((diff && diff.tickets) || []).map((t) => [t.key, t]));
    return (snap.tickets || []).map((t) => {
      const n = (snap.commits || []).filter((c) => t.key && c.tickets.includes(t.key)).length;
      const dr = driftBy[t.key];
      return {
        key: t.key || 'Без тікета', title: (t.key && (snap.titles || {})[t.key]) || '',
        val: hm(t.sec), sec: t.sec,
        works: t.works.map((id) => '#' + id + (works[id] && works[id].open_at_midnight ? ' (відкритий)' : '')).join(', '),
        commits: snap.commits == null ? 'коміти недоступні' : n ? commitsWord(n) : 'без комітів',
        drift: dr ? `зараз ${hm(dr.live_sec)} (${signedMin(dr.live_sec - dr.snapshot_sec)})` : '',
      };
    });
  }

  function commitsWord(n) {
    const w = n % 10 === 1 && n % 100 !== 11 ? 'коміт' : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100) ? 'коміти' : 'комітів';
    return `${n} ${w}`;
  }

  /* Примітки дня: ручні години, оцінка, збій git, коміти без записаного часу. */
  function notes(snap) {
    const out = [];
    for (const f of snap.flags || []) {
      if (f.kind === 'override') out.push(`Робота #${f.work_id}: години правлено вручну (${hm(f.override_min * 60)}) — у дні враховано фактичні інтервали.`);
      else if (f.kind === 'estimate') out.push(`Робота #${f.work_id} — оцінка з дат комітів (seed).`);
    }
    if (snap.commits_error) out.push(`Коміти недоступні: ${snap.commits_error}.`);
    const timed = new Set((snap.tickets || []).map((t) => t.key));
    const loose = {};
    for (const c of snap.commits || []) for (const k of (c.tickets.length ? c.tickets : ['інше'])) if (!timed.has(k)) (loose[k] = loose[k] || []).push(c);
    const keys = Object.keys(loose).sort((a, b) => (a === 'інше') - (b === 'інше') || a.localeCompare(b));
    const sub = (c) => (c.subject.length > 80 ? c.subject.slice(0, 79) + '…' : c.subject);
    for (const k of keys.slice(0, 6)) out.push(`Коміти без записаного часу: ${k} — ${loose[k].length} (${loose[k][0].sha.slice(0, 7)} ${sub(loose[k][0])}).`);
    if (keys.length > 6) out.push(`Коміти без записаного часу: ще ${keys.length - 6} груп.`);
    return out;
  }

  /* Відкриті на кінець дня записи: «KEY-35 — запис #412 з 21:59». */
  function openWorks(snap) {
    return (snap.works || []).filter((w) => w.open_at_midnight).map((w) => ({
      id: w.id, tickets: w.tickets.join(', ') || 'Без тікета', since: w.open_from ? w.open_from.slice(11) : '',
      sameDay: !w.open_from || w.open_from.slice(0, 10) === snap.day,
    }));
  }

  function longDate(day) {
    const [y, m, d] = day.split('-').map(Number);
    const t = new Date(Date.UTC(y, m - 1, d));
    const wd = new Intl.DateTimeFormat('uk-UA', {weekday: 'long', timeZone: 'UTC'}).format(t);   // називний відмінок
    const rest = new Intl.DateTimeFormat('uk-UA', {day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC'}).format(t).replace(/ р\.$/, '');
    return wd.charAt(0).toUpperCase() + wd.slice(1) + ', ' + rest;
  }

  const api = {hm, signedMin, layout, clock, rangeLabel, rangesLabel, ticks, timeline, driftText, listRow, ticketRows,
    commitsWord, notes, openWorks, longDate, STATE};
  root.WLDays = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
