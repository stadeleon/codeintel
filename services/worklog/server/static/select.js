/* Виділення рядків із Shift, як у Gmail: клік ставить «якір»; Shift+клік застосовує новий стан
   клікнутого прапорця (позначити чи зняти) до ВСІХ рядків між якорем і ним (включно), у порядку показу.
   Рядки, які не можна позначати (selectable → false), пропускаються. */
(function (root) {
  function rangeToggle(order, selected, anchor, clicked, checked, shift, selectable) {
    const out = new Set(selected);
    const can = selectable || (() => true);
    const i = anchor == null ? -1 : order.indexOf(anchor), j = order.indexOf(clicked);
    if (!shift || i < 0 || j < 0) {
      if (can(clicked)) { if (checked) out.add(clicked); else out.delete(clicked); }
      return out;
    }
    const a = Math.min(i, j), b = Math.max(i, j);
    for (let k = a; k <= b; k++) {
      const id = order[k];
      if (!can(id)) continue;
      if (checked) out.add(id); else out.delete(id);
    }
    return out;
  }
  const api = {rangeToggle};
  root.WLSelect = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
