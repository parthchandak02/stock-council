// Screener: add/remove rules, pick stocks for the council, sort the results by any column.
(function () {
  const list = document.getElementById('rulelist'), tpl = document.getElementById('ruletpl');
  document.getElementById('addrule')?.addEventListener('click', () => {
    list.insertAdjacentHTML('beforeend', tpl.innerHTML);
    window.ui && window.ui.enhance(list.lastElementChild);
    list.lastElementChild.querySelector('input').focus();
    marks();
  });

  // ---- what differs from the screen as saved: changed parts in yellow, removed rules listed ----
  let base = [];
  try { base = JSON.parse(document.getElementById('baserules')?.textContent || '[]'); } catch (e) {}
  const label = m => (tpl?.content.querySelector(`select[name=m] option[value="${m}"]`)?.textContent || m).trim();
  const same = (a, b) => String(a) === String(b) || (!isNaN(parseFloat(a)) && parseFloat(a) === parseFloat(b));
  function marks() {
    if (!list || !document.getElementById('baserules')) return;
    const left = base.map((r, i) => ({r, i})), rows = [...list.querySelectorAll('.rule')];
    const cur = rows.map(el => ({el, m: el.querySelector('select[name=m]').value, o: el.querySelector('select[name=o]').value,
      v: (el.querySelector('select.vs')?.value) || el.querySelector('.numv')?.value || ''}));
    const take = f => { const j = left.findIndex(f); return j < 0 ? null : left.splice(j, 1)[0].r; };
    // exact matches first, then the same measure and side (value changed), then the same measure (side changed)
    const hit = new Map();
    cur.forEach(c => { const b = take(x => x.r[0] === c.m && x.r[1] === c.o && same(x.r[2], c.v)); if (b) hit.set(c, 'same'); });
    cur.forEach(c => { if (hit.has(c)) return; const b = take(x => x.r[0] === c.m && x.r[1] === c.o); if (b) hit.set(c, 'val'); });
    cur.forEach(c => { if (hit.has(c)) return; const b = take(x => x.r[0] === c.m); if (b) hit.set(c, same(b[2], c.v) ? 'op' : 'opval'); });
    cur.forEach(c => {
      const h = hit.get(c) || 'new', cl = c.el.classList;
      cl.toggle('chg', h !== 'same'); cl.toggle('c-new', h === 'new');
      cl.toggle('c-op', h === 'op' || h === 'opval'); cl.toggle('c-val', h === 'val' || h === 'opval');
    });
    const rm = document.getElementById('removed');
    if (rm) {
      const gone = left.map(({r}) => `${label(r[0])} ${r[1] === '>' ? 'above' : 'below'} ${typeof r[2] === 'string' ? label(r[2].slice(1)) : r[2]}`);
      rm.hidden = !gone.length;
      rm.replaceChildren(...(gone.length ? ['Removed ', ...gone.map(t => { const x = document.createElement('s'); x.textContent = t; return x; })] : []));
    }
  }
  list?.addEventListener('input', marks); list?.addEventListener('change', marks);
  list?.addEventListener('click', e => { if (e.target.closest('.rm')) setTimeout(marks); });
  marks();
  // Each rule's value is a number or another measure ("@key"), kept in the hidden v field.
  function sync(rule) {
    const num = rule.querySelector('.numv'), vs = rule.querySelector('select.vs'), hid = rule.querySelector('input[name=v]');
    if (!num) return;
    const measure = vs.value !== '';
    num.classList.toggle('hide', measure); vs.classList.toggle('on', measure);
    const w = vs.closest('.sel'); if (w) w.classList.toggle('on', measure);
    num.required = !measure;
    hid.value = measure ? vs.value : num.value;
  }
  list?.addEventListener('input', e => { const r = e.target.closest('.rule'); if (r) sync(r); });
  list?.addEventListener('change', e => { const r = e.target.closest('.rule'); if (r) sync(r); });
  document.getElementById('rules')?.addEventListener('submit', () => list.querySelectorAll('.rule').forEach(sync));
  list?.addEventListener('click', e => {
    const b = e.target.closest('.rm'); if (b) b.closest('.rule').remove();
  });

  // ---- edits stick: every change is saved on the server (for everyone) as you type ----
  const rulesForm = document.getElementById('rules'), from = rulesForm?.querySelector('input[name=from]')?.value;
  function ruleParams() {
    list.querySelectorAll('.rule').forEach(sync);
    const fd = new URLSearchParams();
    list.querySelectorAll('.rule').forEach(r => {
      fd.append('m', r.querySelector('select[name=m]').value);
      fd.append('o', r.querySelector('select[name=o]').value);
      fd.append('v', r.querySelector('input[name=v]').value);
    });
    return fd;
  }
  let dt;
  function draft() {
    clearTimeout(dt);
    dt = setTimeout(async () => {
      const fd = ruleParams(); fd.append('from', from);
      try {
        const r = await fetch((window.B || '') + '/screener/draft', {method: 'POST', body: fd});
        const d = await r.json();
        const el = document.getElementById('editstate');
        if (el && d.ok) el.innerHTML = d.edited ? '<span class="chip warn">Edited · saved</span>' : 'all must match';
      } catch (e) {}
    }, 500);
  }
  if (from && list) {
    list.addEventListener('input', draft); list.addEventListener('change', draft);
    list.addEventListener('click', e => { if (e.target.closest('.rm')) draft(); });
    document.getElementById('addrule')?.addEventListener('click', draft);
  }

  // ---- Save: opens the save panel; the save form carries the current rules ----
  const saveBtn = document.getElementById('savebtn'), box = document.getElementById('savebox'), saveForm = document.getElementById('saveform');
  saveBtn?.addEventListener('click', () => {
    box.hidden = !box.hidden; saveBtn.setAttribute('aria-expanded', String(!box.hidden));
    if (!box.hidden) (box.querySelector('input[name=name]'))?.focus();
  });
  saveForm?.addEventListener('submit', e => {
    const name = document.querySelector('input[name=name][form=saveform]');
    if (e.submitter?.id === 'saveas' && !name.value.trim()) { e.preventDefault(); name.focus(); name.placeholder = 'Type a name first'; return; }
    saveForm.querySelectorAll('.rp').forEach(x => x.remove());
    for (const [k, v] of ruleParams()) saveForm.insertAdjacentHTML('beforeend', `<input type="hidden" class="rp" name="${k}" value="${String(v).replace(/"/g, '&quot;')}">`);
  });

  const form = document.getElementById('pickform'), btn = document.getElementById('askbtn'), all = document.getElementById('pickall');
  const picks = () => [...form.querySelectorAll('tbody input[name=pick]')];   // in the order shown (sorting moves rows)
  function picked() {
    const boxes = picks(), n = boxes.filter(b => b.checked).length;
    boxes.forEach(b => { b.disabled = !b.checked && n >= 10; });
    btn.disabled = n === 0;
    btn.querySelector('span').textContent = n ? `Ask the council (${n})` : 'Ask the council';
    if (all) { const cap = Math.min(10, boxes.length); all.checked = n > 0 && n >= cap; all.indeterminate = n > 0 && n < cap; }
  }
  all?.addEventListener('change', () => {
    const on = all.checked;
    picks().forEach((b, i) => { b.checked = on && i < 10; });
    picked();
  });
  form?.addEventListener('change', e => { if (e.target !== all) picked(); });

  const table = document.getElementById('results');
  table?.querySelectorAll('th[data-k]').forEach((th, i) => {
    th.addEventListener('click', () => {
      const col = i + 1, desc = th.dataset.dir !== 'desc';
      table.querySelectorAll('th').forEach(t => delete t.dataset.dir);
      th.dataset.dir = desc ? 'desc' : 'asc';
      const rows = [...table.tBodies[0].rows];
      rows.sort((a, b) => {
        const x = a.cells[col].dataset.v, y = b.cells[col].dataset.v;
        if (x === '' || y === '') return x === '' ? 1 : -1;
        const nx = parseFloat(x), ny = parseFloat(y);
        const c = isNaN(nx) || isNaN(ny) ? x.localeCompare(y) : nx - ny;
        return desc ? -c : c;
      });
      rows.forEach(r => table.tBodies[0].appendChild(r));
    });
  });
})();

// Phone: the screen list is a sideways strip; bring the open screen into view (without moving the page).
(function () {
  const list = document.querySelector('.scrlist'), on = list && list.querySelector('.scr.on');
  if (!on || list.scrollWidth <= list.clientWidth) return;
  const row = on.closest('.scrrow') || on;
  list.scrollLeft = Math.max(0, row.offsetLeft - list.offsetLeft - 8);
})();
