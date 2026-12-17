// node --test (node 22): pure logic of the "Days" tab (static/days.js): timeline layout, formats, drift text.
const test = require('node:test');
const assert = require('node:assert');
const D = require('../../static/days.js');

const H = 3600e6;   // one hour in microseconds
const TZ = 'Europe/Warsaw';

test('hm: minutes only, whole hours, zero-padded minutes, zero', () => {
  assert.strictEqual(D.hm(0), '0 хв');
  assert.strictEqual(D.hm(-5), '0 хв');
  assert.strictEqual(D.hm(NaN), '0 хв');
  assert.strictEqual(D.hm(1500), '25 хв');
  assert.strictEqual(D.hm(7200), '2 год');
  assert.strictEqual(D.hm(7500), '2 год 05 хв');
  assert.strictEqual(D.hm(25 * 3600 + 60), '25 год 01 хв');
  assert.strictEqual(D.hm(10), 'менше хвилини');
  assert.strictEqual(D.hm(3599), '1 год');
});

test('hm equals the server standup.hm (half-up) for every second, including exact half minutes', () => {
  const server = (s) => {
    if (s <= 0) return '0 хв';
    const m = Math.floor(s / 60 + 0.5);
    if (m === 0) return 'менше хвилини';
    const h = Math.floor(m / 60), mm = m % 60;
    return !h ? `${mm} хв` : mm ? `${h} год ${String(mm).padStart(2, '0')} хв` : `${h} год`;
  };
  for (let s = 0; s <= 6 * 3600; s += 7) assert.strictEqual(D.hm(s), server(s), String(s));
});

test('signedMin uses the true minus sign U+2212 and a plus', () => {
  assert.strictEqual(D.signedMin(1500), '+25 хв');
  assert.strictEqual(D.signedMin(-1500), '−25 хв');
  assert.strictEqual(D.signedMin(-7500), '−2 год 05 хв');
  assert.ok(D.signedMin(-60).startsWith('−'));
});

test('layout: percentages of the day, empty input', () => {
  assert.deepStrictEqual(D.layout([[0, H]], 86400).map(({left, width}) => ({left, width})), [{left: 0, width: 4.167}]);
  assert.deepStrictEqual(D.layout([[12 * H, 24 * H]], 86400).map(({left, width}) => ({left, width})), [{left: 50, width: 50}]);
  assert.deepStrictEqual(D.layout([], 86400), []);
  assert.deepStrictEqual(D.layout(null, 86400), []);
});

test('layout keeps a near-zero segment instead of dropping it', () => {
  const [s] = D.layout([[5 * H, 5 * H + 1]], 86400);
  assert.strictEqual(s.width, 0);
  assert.strictEqual(s.a, 5 * H);
});

test('layout of a 23 h day is relative to 23 h, of a 25 h day to 25 h', () => {
  assert.strictEqual(D.layout([[0, 23 * H]], 82800)[0].width, 100);
  assert.strictEqual(D.layout([[0, 25 * H]], 90000)[0].width, 100);
  assert.strictEqual(D.layout([[0, 12.5 * H]], 90000)[0].width, 50);
});

test('clock labels are local wall time of the project, not of the browser', () => {
  assert.strictEqual(D.clock('2026-11-27T23:00:00Z', 0, TZ, 86400), '00:00');
  assert.strictEqual(D.clock('2026-11-27T23:00:00Z', 10 * H, TZ, 86400), '10:00');
  assert.strictEqual(D.clock('2026-11-27T23:00:00Z', 24 * H, TZ, 86400), '24:00');
  assert.strictEqual(D.clock('2026-06-30T22:00:00Z', 0, TZ, 86400), '00:00');   // summer: UTC+2
  assert.strictEqual(D.clock('2026-11-27T23:00:00Z', 9 * H + 12 * 60e6, 'UTC', 86400), '08:12');
});

test('clock on the spring-forward day skips the missing hour (23 h day)', () => {
  const start = '2026-03-28T23:00:00Z';
  assert.strictEqual(D.clock(start, 1 * H, TZ, 82800), '01:00');
  assert.strictEqual(D.clock(start, 2 * H, TZ, 82800), '03:00');
  assert.strictEqual(D.clock(start, 3 * H, TZ, 82800), '04:00');
  assert.strictEqual(D.clock(start, 22 * H, TZ, 82800), '23:00');
  assert.strictEqual(D.clock(start, 23 * H, TZ, 82800), '24:00');
});

test('clock on the fall-back day repeats the 02:00 hour (25 h day)', () => {
  const start = '2026-10-24T22:00:00Z';
  assert.strictEqual(D.clock(start, 2 * H, TZ, 90000), '02:00');
  assert.strictEqual(D.clock(start, 3 * H, TZ, 90000), '02:00');
  assert.strictEqual(D.clock(start, 4 * H, TZ, 90000), '03:00');
  assert.strictEqual(D.clock(start, 24 * H, TZ, 90000), '23:00');
  assert.strictEqual(D.clock(start, 25 * H, TZ, 90000), '24:00');
});

test('rangeLabel and rangesLabel', () => {
  const snap = {start_utc: '2026-11-27T23:00:00Z', tz: TZ, day_seconds: 86400};
  assert.strictEqual(D.rangeLabel(snap, 9 * H, 11.5 * H), '09:00–11:30');
  assert.strictEqual(D.rangesLabel(snap, [[9 * H, 10 * H], [21 * H, 24 * H]]), '09:00–10:00, 21:00–24:00');
  assert.strictEqual(D.rangesLabel(snap, []), '—');
  assert.strictEqual(D.rangesLabel(snap, undefined), '—');
});

test('ticks: every 3 hours, every 6 on a narrow screen', () => {
  assert.deepStrictEqual(D.ticks(false), ['00', '03', '06', '09', '12', '15', '18', '21', '24']);
  assert.deepStrictEqual(D.ticks(true), ['00', '06', '12', '18', '24']);
});

const snap = () => ({
  day: '2026-11-28', tz: TZ, start_utc: '2026-11-27T23:00:00Z', day_seconds: 86400,
  segments: [[10 * H, 13 * H]], parallel_segments: [[11 * H, 12 * H]],
  tickets: [
    {key: 'SMP-01', sec: 7200, works: [1], batch: false, segments: [[10 * H, 12 * H]], open_segments: []},
    {key: 'SMP-02', sec: 7200, works: [2], batch: false, segments: [[11 * H, 13 * H]], open_segments: [[12 * H, 13 * H]]},
    {key: null, sec: 600, works: [3], batch: false, segments: [[10 * H, 10.1666667 * H]], open_segments: []},
  ],
});

test('timeline: union row, parallel row and one row per ticket, parallel ones visible one under the other', () => {
  const t = D.timeline(snap(), {'SMP-01': 'Перша'});
  assert.deepStrictEqual(t.union.map((s) => s.title), ['10:00–13:00']);
  assert.deepStrictEqual(t.parallel.map((s) => s.title), ['11:00–12:00']);
  assert.deepStrictEqual(t.rows.map((r) => r.key), ['SMP-01', 'SMP-02', 'Без тікета']);
  assert.strictEqual(t.rows[0].title, 'Перша');
  assert.strictEqual(t.rows[1].title, '');
  assert.strictEqual(t.rows[2].title, '');
  assert.strictEqual(t.unionAria, 'Фактичний час: 10:00–13:00');
  assert.strictEqual(t.parallelAria, 'Паралельно: 11:00–12:00');
  assert.strictEqual(t.rows[0].aria, 'SMP-01: 10:00–12:00');
  assert.strictEqual(t.rows[1].aria, 'SMP-02: 11:00–13:00 (запис відкритий)');
});

test('timeline marks a segment as open only when an open segment ends exactly where it ends and lies inside it', () => {
  const t = D.timeline(snap(), {});
  assert.deepStrictEqual(t.rows[0].segs.map((s) => s.open), [false]);
  const s2 = snap();
  s2.tickets[1].open_segments = [[11 * H, 13 * H]];
  assert.deepStrictEqual(D.timeline(s2, {}).rows[1].segs.map((s) => s.open), [true]);
});

test('timeline of an empty day has no rows and a dash label', () => {
  const t = D.timeline({tz: TZ, start_utc: '2026-11-27T23:00:00Z', day_seconds: 86400, tickets: [], segments: [], parallel_segments: []}, {});
  assert.deepStrictEqual([t.union, t.parallel, t.rows], [[], [], []]);
  assert.strictEqual(t.unionAria, 'Фактичний час: —');
});

test('driftText lists changed tickets, changed works, calendar change and the remedy', () => {
  const text = D.driftText({calendar_sec: [7200, 10800], works_changed: [5, 7],
    tickets: [{key: 'SMP-04', snapshot_sec: 3600, live_sec: 0}, {key: null, snapshot_sec: 0, live_sec: 1500}]});
  assert.ok(text.includes('Зараз: SMP-04 — 0 хв (−1 год), без тікета — 25 хв (+25 хв).'), text);
  assert.ok(text.includes('Змінено опис або тікети робіт: #5, #7.'), text);
  assert.ok(text.includes('Фактичний час: 2 год → 3 год.'), text);
  assert.ok(text.endsWith('Перевідкрити, потім Закрити.'), text);
  assert.strictEqual(D.driftText(null), '');
});

test('driftText omits the calendar sentence when the calendar time is the same', () => {
  const text = D.driftText({calendar_sec: [60, 60], works_changed: [], tickets: []});
  assert.ok(!text.includes('Фактичний час'));
  assert.ok(!text.includes('Зараз:'));
});

test('listRow: states, labels and the parallel highlight', () => {
  const base = {day: '2026-11-28', state: 'closed', calendar_sec: 7200, tickets_sum_sec: 18000, parallel_sec: 10800, notes: 2,
    standup_id: 9, estimate: false};
  const r = D.listRow(base, '06:00');
  assert.deepStrictEqual([r.date, r.st, r.stCls, r.cal, r.sum, r.par, r.over, r.notes, r.standupId, r.noStandup],
    ['28.11', 'закрито', 'c-closed', '2 год', '5 год', '3 год', true, '2', 9, '']);
  assert.match(r.wd, /^сб/);
  const p = D.listRow({...base, state: 'pending', standup_id: null, parallel_sec: 0, notes: 0}, '06:00');
  assert.deepStrictEqual([p.st, p.over, p.par, p.notes, p.noStandup], ['чекає 06:00 29.11', false, '', '—', 'після закриття']);
  const e = D.listRow({...base, state: 'closed', calendar_sec: 0, tickets_sum_sec: 0, parallel_sec: 0, standup_id: null, estimate: true}, '06:00');
  assert.deepStrictEqual([e.cal, e.sum, e.noStandup, e.estimate], ['0', '0', 'порожній день', true]);
  assert.strictEqual(D.listRow({...base, state: 'reopened'}, '06:00').st, 'перевідкрито');
  assert.strictEqual(D.listRow({...base, state: 'due'}, '06:00').st, 'мав закритись');
  assert.strictEqual(D.listRow({...base, state: 'mystery'}, '06:00').stCls, 'c-pending');
});

test('listRow label of the next day rolls over month and year ends', () => {
  const mk = (day) => D.listRow({day, state: 'pending', calendar_sec: 0, tickets_sum_sec: 0, parallel_sec: 0, notes: 0}, '06:00').st;
  assert.strictEqual(mk('2026-11-30'), 'чекає 06:00 01.12');
  assert.strictEqual(mk('2026-12-31'), 'чекає 06:00 01.01');
  assert.strictEqual(mk('2028-02-28'), 'чекає 06:00 29.02');
});

test('commitsWord follows Ukrainian plural rules', () => {
  assert.deepStrictEqual([1, 2, 3, 4, 5, 11, 12, 14, 21, 22, 25, 101, 111].map(D.commitsWord),
    ['1 коміт', '2 коміти', '3 коміти', '4 коміти', '5 комітів', '11 комітів', '12 комітів', '14 комітів', '21 коміт',
      '22 коміти', '25 комітів', '101 коміт', '111 комітів']);
});

test('ticketRows: time, works with an open marker, commit counts, drift per ticket', () => {
  const s = {titles: {'SMP-01': 'Перша'}, works: [{id: 1, open_at_midnight: true}, {id: 2, open_at_midnight: false}],
    commits: [{tickets: ['SMP-01']}, {tickets: ['SMP-01']}, {tickets: []}],
    tickets: [{key: 'SMP-01', sec: 7500, works: [1, 2]}, {key: 'SMP-02', sec: 60, works: [2]}, {key: null, sec: 60, works: [2]}]};
  const rows = D.ticketRows(s, {tickets: [{key: 'SMP-01', snapshot_sec: 7500, live_sec: 9000}]});
  assert.deepStrictEqual(rows.map((r) => [r.key, r.title, r.val, r.works, r.commits, r.drift]), [
    ['SMP-01', 'Перша', '2 год 05 хв', '#1 (відкритий), #2', '2 коміти', 'зараз 2 год 30 хв (+25 хв)'],
    ['SMP-02', '', '1 хв', '#2', 'без комітів', ''],
    ['Без тікета', '', '1 хв', '#2', 'без комітів', '']]);
  assert.strictEqual(D.ticketRows({...s, commits: null}, null)[0].commits, 'коміти недоступні');
});

test('notes: override, estimate, git failure and commits without recorded time (capped at six groups)', () => {
  const s = {flags: [{kind: 'override', work_id: 377, override_min: 180}, {kind: 'estimate', work_id: 301}],
    commits_error: 'репозиторій не читається', tickets: [{key: 'SMP-01'}],
    commits: [{sha: 'abcdef0123', subject: 'docs(SMP-40): x', tickets: ['SMP-40']}, {sha: '1234567890', subject: 'chore', tickets: []},
      {sha: 'ffffffffff', subject: 'feat(SMP-01): has time', tickets: ['SMP-01']}]};
  assert.deepStrictEqual(D.notes(s), [
    'Робота #377: години правлено вручну (3 год) — у дні враховано фактичні інтервали.',
    'Робота #301 — оцінка з дат комітів (seed).',
    'Коміти недоступні: репозиторій не читається.',
    'Коміти без записаного часу: SMP-40 — 1 (abcdef0 docs(SMP-40): x).',
    'Коміти без записаного часу: інше — 1 (1234567 chore).']);
  const many = {flags: [], tickets: [], commits: Array.from({length: 9}, (_, i) => ({sha: 'a'.repeat(10), subject: 's', tickets: ['SMP-' + String(i + 10)]}))};
  const n = D.notes(many);
  assert.strictEqual(n.length, 7);
  assert.strictEqual(n[6], 'Коміти без записаного часу: ще 3 груп.');
  assert.deepStrictEqual(D.notes({}), []);
});

test('notes cuts a long commit subject to 80 characters with an ellipsis', () => {
  const n = D.notes({tickets: [], commits: [{sha: 'abcdef0123', subject: 'x'.repeat(200), tickets: ['SMP-40']}]});
  assert.ok(n[0].includes('x'.repeat(79) + '…)'), n[0]);
});

test('openWorks: records open at the end of the day with the start time and whether it started that day', () => {
  const s = {day: '2026-11-28', works: [
    {id: 2, tickets: ['SMP-35'], open_at_midnight: true, open_from: '2026-11-28T21:30'},
    {id: 3, tickets: [], open_at_midnight: true, open_from: '2026-11-27T22:00'},
    {id: 4, tickets: ['SMP-01'], open_at_midnight: false}]};
  assert.deepStrictEqual(D.openWorks(s), [
    {id: 2, tickets: 'SMP-35', since: '21:30', sameDay: true},
    {id: 3, tickets: 'Без тікета', since: '22:00', sameDay: false}]);
});

test('longDate: capitalised weekday in the nominative, date without the year suffix', () => {
  assert.strictEqual(D.longDate('2026-11-28'), 'Субота, 28 листопада 2026');
  assert.strictEqual(D.longDate('2026-11-30'), 'Понеділок, 30 листопада 2026');
});

test('the module is exposed both as CommonJS and as a window/global object', () => {
  assert.strictEqual(globalThis.WLDays, D);
  assert.deepStrictEqual(Object.keys(D.STATE), ['closed', 'reopened', 'pending', 'due']);
});

test('hm rounds half minutes up, like the server (Python round() would go to even)', () => {
  assert.strictEqual(D.hm(30), '1 хв');
  assert.strictEqual(D.hm(90), '2 хв');
  assert.strictEqual(D.hm(150), '3 хв');
  assert.strictEqual(D.hm(210), '4 хв');
  assert.strictEqual(D.hm(29.999), 'менше хвилини');
  assert.strictEqual(D.hm(3570), '1 год');
  assert.strictEqual(D.hm(3630), '1 год 01 хв');
});

test('signedMin rounds the magnitude half-up, symmetric for plus and minus', () => {
  for (const s of [30, 90, 150, 210, 3570, 3630, 7530]) {
    const up = D.signedMin(s), down = D.signedMin(-s);
    assert.ok(up.startsWith('+'), up);
    assert.ok(down.startsWith('−'), down);
    assert.strictEqual(up.slice(1), down.slice(1), `${s}: magnitude differs between + and −`);
    assert.strictEqual(up.slice(1), D.hm(s), `${s}: magnitude equals hm`);
  }
  assert.strictEqual(D.signedMin(-90), '−2 хв');
  assert.strictEqual(D.signedMin(-30), '−1 хв');
  assert.strictEqual(D.signedMin(30), '+1 хв');
  assert.ok(D.signedMin(-29).endsWith('0 хв'));
  assert.ok(D.signedMin(0).endsWith('0 хв'));
});

// shared vectors: the same file is checked against the server's standup.hm in test_dayclose_fixes.py
const HM_CASES = require('../testdata/hm-cases.json');

test('hm equals the shared server vectors at every boundary (89.999 s, 90 s, 3569.999 s, ...)', () => {
  for (const [sec, want] of HM_CASES) assert.strictEqual(D.hm(sec), want, String(sec));
});

test('listRow formats the seconds of /api/days with hm: the list row equals the standup text at boundaries', () => {
  const row = (calendar_sec, extra = {}) => D.listRow({day: '2026-11-28', state: 'closed', calendar_sec, tickets_sum_sec: calendar_sec,
    parallel_sec: 0, notes: 0, standup_id: 1, estimate: false, ...extra}, '06:00');
  for (const [sec, want] of HM_CASES) {
    if (sec > 0) assert.strictEqual(row(sec).cal, want, `cal ${sec}`);
    if (sec > 0) assert.strictEqual(row(sec).sum, want, `sum ${sec}`);
  }
  assert.strictEqual(row(89.999).cal, '1 хв');
  assert.strictEqual(row(90).cal, '2 хв');
  assert.strictEqual(row(0).cal, '0');
  assert.strictEqual(row(100, {parallel_sec: 89.999}).par, '1 хв');
  assert.strictEqual(row(100, {parallel_sec: 89.999}).over, true);
  assert.strictEqual(row(100, {parallel_sec: 0}).par, '');
});

test('listRow ignores the old *_min fields: only seconds are read', () => {
  const r = D.listRow({day: '2026-11-28', state: 'closed', calendar_min: 120, tickets_sum_min: 300, parallel_min: 180, notes: 0}, '06:00');
  assert.deepStrictEqual([r.cal, r.sum, r.par, r.over], ['0', '0', '', false]);
});
