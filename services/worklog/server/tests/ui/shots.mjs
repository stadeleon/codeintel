// Playwright (chromium) UI check of the day-close screens against the approved canvas
// (boards 1-5 and "Demo - unchanged" of the design mockup):
// structure, texts, layout rules and "no horizontal overflow" at 1440 / 834 / 390, light and dark; screenshots go to /out.
// Runs against serve_fixture.py (fixed clock, deterministic data); events are awaited, never slept on.
import {chromium} from 'playwright-core';
import fs from 'node:fs';

const BASE = process.env.BASE_URL, OUT = process.env.OUT_DIR || '/out';
const WIDTHS = [[1440, 1000], [834, 1100], [390, 844]], THEMES = ['light', 'dark'];
const failures = [];
let checks = 0;
const check = (cond, what) => { checks++; if (!cond) failures.push(what); };
const eq = (got, want, what) => check(JSON.stringify(got) === JSON.stringify(want), `${what}: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`);
const has = (text, part, what) => check(text.includes(part), `${what}: «${part}» not in «${text.slice(0, 200)}»`);

const browser = await chromium.launch();
fs.mkdirSync(OUT, {recursive: true});

async function page_(w, h, theme, project, hash = '') {
  const ctx = await browser.newContext({viewport: {width: w, height: h}, locale: 'uk-UA', timezoneId: 'America/New_York'});
  await ctx.addCookies([{name: 'codeintel_token', value: 'uitoken', url: BASE}, {name: 'worklog_project', value: project, url: BASE}]);
  await ctx.addInitScript(([t]) => { try { localStorage.setItem('wl-theme', t); localStorage.setItem('wl-tab', 'works'); } catch (e) {} }, [theme]);
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto(BASE + '/' + hash);
  return {ctx, page, errors};
}
const noOverflow = async (page, what) => {
  const o = await page.evaluate(() => ({doc: document.documentElement.scrollWidth, body: document.body.scrollWidth, w: window.innerWidth}));
  check(o.doc <= o.w && o.body <= o.w, `${what}: horizontal overflow ${JSON.stringify(o)}`);
};
const shot = (page, name) => page.screenshot({path: `${OUT}/${name}.png`, fullPage: true});
const txt = (page, sel) => page.locator(sel).first().innerText();
const box = (page, sel) => page.locator(sel).first().boundingBox();

for (const [w, h] of WIDTHS) for (const theme of THEMES) {
  const tag = `${w}-${theme}`, narrow = w <= 520;

  // ---- 1. list of days
  {
    const {ctx, page, errors} = await page_(w, h, theme, 'sample', '#days');
    await page.waitForSelector(narrow ? '#daysCards li' : '#daysRows tr');
    eq(await page.locator(narrow ? '#daysCards li' : '#daysRows tr').count(), 11, `list ${tag}: 11 days 20.11-30.11`);
    check(await page.locator('#tabDays').isVisible(), `list ${tag}: tab «Дні» visible for sample`);
    eq(await txt(page, '#dh'), 'Закриті дні', `list ${tag}: heading`);
    has(await txt(page, '#daysSub'), 'з 20.11.2026 · день закривається о 06:00 наступного дня', `list ${tag}: subtitle`);
    const list = await page.locator(narrow ? '#daysCards' : '#daysRows').innerText();
    for (const s of ['мав закритись', 'перевідкрито', 'закрито', 'чекає 06:00 30.11', 'чекає 06:00 01.12', 'оцінка', 'порожній день', 'підсумок дня'])
      has(list, s, `list ${tag}`);
    if (!narrow) {
      const heads = (await page.locator('.dl-table thead th').allInnerTexts()).map((s) => s.trim());
      eq(heads, ['День', 'Стан', 'Фактичний час', 'За тікетами', 'Примітки', 'Стендап'], `list ${tag}: columns as in the canvas`);
      check(await page.locator('.dl-table').isVisible() && !(await page.locator('.dl-list').isVisible()), `list ${tag}: table, not cards`);
    } else check(await page.locator('.dl-list').isVisible() && !(await page.locator('.dl-table').isVisible()), `list ${tag}: cards, not table`);
    has(await txt(page, '#catchBox'), 'Наздогнати — 1 день', `list ${tag}: catch-up button`);
    has(await txt(page, '#catchBox'), '1 день мав закритись, але сервіс не працював: 27.11', `list ${tag}: catch-up note`);
    const sec = await box(page, 'section[aria-labelledby=dh]'), aside = await box(page, 'aside[aria-label="Стан закриття"]');
    if (w >= 1024) check(aside.x >= sec.x + sec.width - 1, `list ${tag}: two columns from 1024 px (aside right of the list)`);
    else check(aside.y >= sec.y + sec.height - 1, `list ${tag}: one column below 1024 px`);
    check((await box(page, '.dcw')).width <= 1240.5, `list ${tag}: content width ≤ 1240`);
    eq(await page.evaluate(() => document.documentElement.dataset.theme), theme, `list ${tag}: theme applied`);
    await noOverflow(page, `list ${tag}`);
    await shot(page, `1-days-${tag}`);
    eq(errors, [], `list ${tag}: no page errors`);
    await ctx.close();
  }

  // ---- 2. day 28 (closed, drift, open record), «⋯» menu, reopen dialog
  {
    const {ctx, page, errors} = await page_(w, h, theme, 'sample', '#day/2026-11-28');
    await page.waitForSelector('#dayView h2');
    eq(await txt(page, '#dayView h2'), 'Субота, 28 листопада 2026', `day ${tag}: heading`);
    has(await txt(page, '#dayView .dayhead'), 'закрито', `day ${tag}: state chip`);
    has(await txt(page, '#dayView .dayhead'), 'автоматично', `day ${tag}: closed automatically`);
    const kpis = await txt(page, '.kpis');
    for (const s of ['7 год 50 хв', '10 год 10 хв', '2 год 20 хв', 'фактичний час · 09:12 – 24:00', 'за тікетами разом', 'паралельно']) has(kpis, s, `day ${tag}: kpi`);
    has(await page.locator('#dayView').innerText(), 'За тікетами разом 10 год 10 хв — більше за фактичний час, бо 2 год 20 хв роботи йшли паралельно (кілька агентів)', `day ${tag}: parallel callout`);
    const drift = await page.locator('.callout.warn').first().innerText();
    has(drift, 'Дані змінились після закриття', `day ${tag}: drift title`);
    has(drift, 'SMP-36', `day ${tag}: drift names the ticket`);
    has(drift, 'без тікета', `day ${tag}: drift names the ticketless row`);
    has(drift, 'Перевідкрити, потім Закрити', `day ${tag}: drift remedy`);
    eq(await txt(page, '#tlh'), 'Шкала доби, 00–24', `day ${tag}: timeline heading`);
    eq(await page.locator('.tl .tlr').count(), 2 + 6, `day ${tag}: union + parallel + 6 ticket rows`);
    check(await page.locator('.tl .seg.o').count() >= 1, `day ${tag}: open-at-midnight segment drawn`);
    eq(await page.locator('.tl .ticks span').count(), narrow ? 5 : 9, `day ${tag}: ticks`);
    const legend = await txt(page, '.tl .legend');
    for (const s of ['фактичний час', 'паралельно', 'запис тікета', 'відкритий на кінець дня']) has(legend, s, `day ${tag}: legend`);
    const aside = await page.locator('aside[aria-label="Про день"]').innerText();
    has(aside, 'Робиться на кінець дня', `day ${tag}: doing card`);
    has(aside, 'запис #', `day ${tag}: doing card names the record`);
    has(aside, 'години правлено вручну (3 год)', `day ${tag}: override note`);
    has(aside, 'Підсумок дня', `day ${tag}: standup card`);
    has(await txt(page, 'table.plain tfoot'), 'За тікетами разом', `day ${tag}: table footer`);
    const tl = await box(page, '.tl'), cards = await box(page, '#dayView .dtwo');
    check(tl.width <= w, `day ${tag}: timeline fits`);
    if (w >= 1024) { const a = await box(page, 'aside[aria-label="Про день"]'), t = await box(page, '#dayView section.card'); check(a.x >= t.x + t.width - 1, `day ${tag}: table left, cards right`); }
    check(cards.width <= 1240.5, `day ${tag}: width ≤ 1240`);
    await noOverflow(page, `day ${tag}`);
    await shot(page, `2-day28-${tag}`);
    await page.locator('button[aria-label="Дії з днем"]').click();
    check(await page.locator('.menu').isVisible(), `day ${tag}: menu opens`);
    const menu = await page.locator('.menu').innerText();
    for (const s of ['Копіювати підсумок дня', 'Відкрити в «Стендапах»', 'Закрити день', 'уже закрито', 'Перевідкрити день…']) has(menu, s, `day ${tag}: menu`);
    check(await page.locator('.menu button:has-text("Закрити день")').isDisabled(), `day ${tag}: «Закрити день» disabled for a closed day`);
    const mb = await box(page, '.menu');
    check(mb.x >= 0 && mb.x + mb.width <= w + 0.5, `day ${tag}: menu inside the viewport`);
    await noOverflow(page, `day menu ${tag}`);
    await shot(page, `2-day28-menu-${tag}`);
    await page.locator('.menu button:has-text("Перевідкрити день…")').click();
    await page.waitForSelector('#dlgReopen[open]');
    eq(await txt(page, '#rt'), 'Перевідкрити день 28.11?', `reopen ${tag}: title`);
    const dlg = await page.locator('#dlgReopen').innerText();
    for (const s of ['поки день перевідкритий, автоматика його не закриває', 'Причина', "обов'язково", 'Скасувати', 'Перевідкрити день']) has(dlg, s, `reopen ${tag}`);
    check(await page.locator('#reopenOk').isDisabled(), `reopen ${tag}: confirm disabled while the reason is empty`);
    await page.fill('#reopenReason', 'x');
    check(await page.locator('#reopenOk').isEnabled(), `reopen ${tag}: enabled with a reason`);
    has(await txt(page, '#reopenMsg'), 'Перевідкрито буде вручну, з цією причиною й часом.', `reopen ${tag}: help`);
    await page.fill('#reopenReason', '');
    has(await txt(page, '#reopenMsg'), 'Вкажіть причину — без неї день не перевідкриється.', `reopen ${tag}: error text`);
    eq(await page.locator('#reopenMsg').getAttribute('role'), 'alert', `reopen ${tag}: error is an alert`);
    check(await page.locator('#reopenOk').isDisabled(), `reopen ${tag}: disabled again`);
    await shot(page, `3-reopen-empty-${tag}`);
    const db = await box(page, '#dlgReopen');
    check(db.x >= -0.5 && db.x + db.width <= w + 0.5, `reopen ${tag}: dialog inside the viewport`);
    if (narrow) {
      check(Math.abs(db.y + db.height - h) <= 2 && Math.abs(db.width - w) <= 1, `reopen ${tag}: bottom sheet (${JSON.stringify(db)})`);
      for (const id of ['#reopenOk', '#reopenCancel']) check((await box(page, id)).height >= 43.5, `reopen ${tag}: ${id} tap target ≥ 44`);
    } else check(db.width <= 560.5, `reopen ${tag}: dialog ≤ 560 wide`);
    await page.fill('#reopenReason', 'Робота #421 після закриття перепризначена на SMP-36 — оновити знімок.');
    await shot(page, `3-reopen-filled-${tag}`);
    await page.locator('#reopenCancel').click();
    check(!(await page.locator('#dlgReopen').evaluate((d) => d.open)), `reopen ${tag}: cancel closes`);
    eq(errors, [], `day ${tag}: no page errors`);
    await ctx.close();
  }

  // ---- 2b. reopened day 25: the primary «Закрити день» is visible in the banner (owner's decision 29.11)
  {
    const {ctx, page, errors} = await page_(w, h, theme, 'sample', '#day/2026-11-25');
    await page.waitForSelector('#dayView h2');
    has(await txt(page, '#dayView .dayhead'), 'перевідкрито', `reopened ${tag}: chip`);
    const callout = await page.locator('.callout.warn').first().innerText();
    has(callout, 'День перевідкрито — автоматика його не закриває', `reopened ${tag}: banner title`);
    has(callout, 'Причина: «пропущений запис за ніч на 25.11»', `reopened ${tag}: reason shown`);
    has(callout, 'Попередній знімок збережено.', `reopened ${tag}: previous snapshot note`);
    const b = page.locator('#btnCloseDay');
    check(await b.isVisible() && await b.isEnabled() && /primary/.test(await b.getAttribute('class')), `reopened ${tag}: «Закрити день» primary, visible`);
    const bb = await b.boundingBox();
    check(bb.x >= 0 && bb.x + bb.width <= w, `reopened ${tag}: button inside the viewport`);
    await page.locator('button[aria-label="Дії з днем"]').click();
    check(await page.locator('.menu button:has-text("Закрити день")').isEnabled(), `reopened ${tag}: «Закрити день» in the menu enabled`);
    eq(await page.locator('.menu >> text=Перевідкрити день…').count(), 0, `reopened ${tag}: no reopen item for a reopened day`);
    await page.keyboard.press('Escape');
    await noOverflow(page, `reopened ${tag}`);
    await shot(page, `2-day25-reopened-${tag}`);
    eq(errors, [], `reopened ${tag}: no page errors`);
    await ctx.close();
  }

  // ---- 4. standups tab: source badge, regenerate from the snapshot with confirmation
  {
    const {ctx, page, errors} = await page_(w, h, theme, 'sample');
    await page.waitForSelector('#tabStand');
    await page.locator('#tabStand').click();
    await page.waitForSelector('#standList li');
    const first = page.locator('#standList li').first();
    has(await first.innerText(), 'підсумок дня', `standups ${tag}: source badge`);
    check(await page.locator('#standList li .badge.day').count() >= 1, `standups ${tag}: day badge styled`);
    check(await page.locator('#standDayHint').isVisible(), `standups ${tag}: day hint shown for sample`);
    check(await page.locator('#btnSync').isHidden(), `standups ${tag}: Jira-only controls hidden`);
    await first.click();
    await page.waitForSelector('#standRegenDay:not([hidden])');
    eq((await txt(page, '#standRegenDay')).trim(), 'Перегенерувати зі знімка…', `standups ${tag}: regenerate button`);
    check(await page.locator('#standRegen').isHidden(), `standups ${tag}: no Jira regenerate for a day standup`);
    has(await page.locator('#standText').inputValue(), 'Підсумок дня:', `standups ${tag}: text from the snapshot`);
    await page.locator('#standRegenDay').click();
    await page.waitForSelector('#dlgRegen[open]');
    await shot(page, `4-standups-confirm-${tag}`);
    const rb = await box(page, '#dlgRegen');
    check(rb.x >= -0.5 && rb.x + rb.width <= w + 0.5, `standups ${tag}: confirm dialog inside the viewport`);
    await page.locator('#regenCancel').click();
    await noOverflow(page, `standups ${tag}`);
    await shot(page, `4-standups-${tag}`);
    eq(errors, [], `standups ${tag}: no page errors`);
    await ctx.close();
  }

  // ---- 5. banners on the works tab
  {
    const {ctx, page, errors} = await page_(w, h, theme, 'sample');
    await page.waitForSelector('#dayBanners .banner');
    const warn = await page.locator('#dayBanners .banner.warn').innerText(), bad = await page.locator('#dayBanners .banner.bad').innerText();
    has(warn, 'Перевідкрито 1 день: ср 25.11.', `banner ${tag}: reopened`);
    has(warn, 'Причина: «пропущений запис за ніч на 25.11».', `banner ${tag}: reason`);
    has(warn, 'Відкрити 25.11', `banner ${tag}: action`);
    has(bad, 'Закриття днів не вдалося.', `banner ${tag}: error title`);
    has(bad, 'database is locked', `banner ${tag}: error reason`);
    has(bad, 'До вкладки «Дні»', `banner ${tag}: error action`);
    eq(await page.locator('#dayBanners .banner.warn').getAttribute('role'), 'status', `banner ${tag}: warn role`);
    eq(await page.locator('#dayBanners .banner.bad').getAttribute('role'), 'alert', `banner ${tag}: error role`);
    await noOverflow(page, `banner ${tag}`);
    await shot(page, `5-banners-${tag}`);
    await page.locator('#dayBanners .banner.warn button').click();
    await page.waitForSelector('#dayView h2');
    eq(await page.evaluate(() => location.hash), '#day/2026-11-25', `banner ${tag}: action opens the day`);
    eq(errors, [], `banner ${tag}: no page errors`);
    await ctx.close();
  }
}

// ---- Demo: unchanged (no «Дні», no banners, same table)
for (const [w, h] of WIDTHS) for (const theme of THEMES) {
  const tag = `${w}-${theme}`;
  const {ctx, page, errors} = await page_(w, h, theme, 'demo');
  await page.waitForSelector('#rows tr');
  check(!(await page.locator('#tabDays').isVisible()), `demo ${tag}: no «Дні» tab`);
  eq(await page.locator('#dayBanners .banner').count(), 0, `demo ${tag}: no day banners`);
  check(await page.locator('#tabWorks').isVisible() && await page.locator('#tabStand').isVisible(), `demo ${tag}: works and standups tabs`);
  check(await page.locator('#standDayHint').isHidden(), `demo ${tag}: no day hint`);
  const heads = (await page.locator('table.works thead th').allInnerTexts()).map((s) => s.trim()).filter(Boolean);
  check(heads.includes('Робота') && heads.includes('Коли зроблено') && heads.includes('Год'), `demo ${tag}: works table columns ${JSON.stringify(heads)}`);
  await noOverflow(page, `demo ${tag}`);
  await shot(page, `demo-${tag}`);
  await page.goto(BASE + '/#days');
  await page.waitForSelector('#rows tr');
  check(await page.locator('#paneDays').isHidden(), `demo ${tag}: #days shows nothing`);
  eq(errors, [], `demo ${tag}: no page errors`);
  await ctx.close();
}

await browser.close();
fs.writeFileSync(`${OUT}/result.json`, JSON.stringify({checks, failures}, null, 1));
console.log(`UI checks: ${checks}, failures: ${failures.length}`);
for (const f of failures) console.log('FAIL', f);
process.exit(failures.length ? 1 : 0);
