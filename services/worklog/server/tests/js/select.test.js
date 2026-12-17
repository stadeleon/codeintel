// node --test (node 22): логіка Shift-діапазону сторінки (static/select.js)
const test = require('node:test');
const assert = require('node:assert');
const {rangeToggle} = require('../../static/select.js');

const order = [10, 11, 12, 13, 14, 15];
const ids = (s) => [...s].sort((a, b) => a - b);

test('single click without shift toggles only the clicked row', () => {
  assert.deepStrictEqual(ids(rangeToggle(order, new Set(), 11, 14, true, false)), [14]);
});

test('shift-click selects every row between anchor and clicked, both directions', () => {
  assert.deepStrictEqual(ids(rangeToggle(order, new Set([11]), 11, 14, true, true)), [11, 12, 13, 14]);
  assert.deepStrictEqual(ids(rangeToggle(order, new Set([14]), 14, 11, true, true)), [11, 12, 13, 14]);
});

test('shift-click with unchecked state clears the range, keeps the rest', () => {
  const sel = new Set([10, 11, 12, 13, 14, 15]);
  assert.deepStrictEqual(ids(rangeToggle(order, sel, 11, 13, false, true)), [10, 14, 15]);
});

test('non-selectable rows inside the range are skipped', () => {
  const can = (id) => id !== 12;
  assert.deepStrictEqual(ids(rangeToggle(order, new Set(), 10, 13, true, true, can)), [10, 11, 13]);
});

test('anchor missing from the current order falls back to a single toggle', () => {
  assert.deepStrictEqual(ids(rangeToggle(order, new Set(), 99, 12, true, true)), [12]);
  assert.deepStrictEqual(ids(rangeToggle(order, new Set(), null, 12, true, true)), [12]);
});
