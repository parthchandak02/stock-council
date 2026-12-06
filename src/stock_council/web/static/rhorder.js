// Robinhood (US pages): order panel on stock pages, and the Robinhood panel in Settings.
// Preview is read-only. Place re-checks everything on the server; it only reaches Robinhood when Settings
// has live orders switched on, and then it also needs the order PIN.
(function () {
  const B = window.B || '';
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const usd = v => v == null ? '–' : '$' + (+v).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  async function call(path, body) {
    try {
      const r = await fetch(B + path, body === undefined ? {} : {method: 'POST', headers: {'content-type': 'application/json'}, body: JSON.stringify(body)});
      return await r.json();
    } catch (e) { return {ok: false, error: 'Offline. Try again.'}; }
  }
  const STATE = {'dry run': ['split', 'Dry run'], queued: ['hold', 'Queued'], unconfirmed: ['hold', 'Sent'], confirmed: ['hold', 'Open'],
    partially_filled: ['hold', 'Part filled'], filled: ['buy', 'Filled'], cancelled: ['split', 'Cancelled'], rejected: ['sell', 'Rejected'],
    failed: ['sell', 'Failed'], unknown: ['sell', 'Check the app']};
  const OPEN = new Set(['queued', 'unconfirmed', 'confirmed', 'partially_filled', 'dry run']);
  function orderRow(o) {
    const [tone, word] = STATE[o.state] || ['split', o.state || '–'];
    const px = o.kind === 'limit' ? ' at ' + usd(o.price) : ' at market';
    const fill = o.avg_price ? ` · filled ${esc(o.filled_qty)} at ${usd(o.avg_price)}` : '';
    const day = o.created ? new Date(o.created).toLocaleDateString('en-US', {month: 'short', day: 'numeric'}) : '';
    const acts = OPEN.has(o.state) ? `<button type="button" class="btn ghost sm" data-cancel="${o.id}">${o.dry ? 'Remove dry run' : 'Cancel order'}</button>` : '';
    const ref = !o.dry && OPEN.has(o.state) ? `<button type="button" class="btn ghost sm" data-refresh="${o.id}">Refresh</button>` : '';
    return `<li class="rh-o"><span><span class="chip ${o.side}">${o.side === 'buy' ? 'Buy' : 'Sell'}</span> <span class="mono">${esc(o.qty)} ${esc(o.symbol)}${px}</span>
      <span class="chip ${tone}">${esc(word)}</span><span class="faint small"> ${esc(day)}${fill}</span>
      ${o.detail && o.state !== 'dry run' ? `<span class="faint small rh-detail">${esc(o.detail)}</span>` : ''}</span><span class="rh-acts">${ref}${acts}</span></li>`;
  }

  // ---------- order panel ----------
  const box = document.getElementById('rhorder');
  if (box) {
    const $ = s => box.querySelector(s);
    const sym = box.dataset.symbol, isin = box.dataset.isin;
    const sum = box.querySelector('.fold-sum');
    const msg = $('.rh-msg'), check = $('.rh-check'), conf = $('.rh-confirm');
    let preview = null, loaded = false, live = false;
    const order = () => ({symbol: sym, isin, side: box.querySelector('input[name=rh_side]:checked').value,
      kind: box.querySelector('input[name=rh_kind]:checked').value, qty: $('.rh-qty').value, price: $('.rh-price').value, tif: $('.rh-tif').value});
    function say(text, tone) { msg.className = 'rh-msg small ' + (tone || 'muted'); msg.textContent = text || ''; }
    function stale() { preview = null; check.hidden = true; conf.hidden = true; }
    function shape() {
      const o = order(), market = o.kind === 'market';
      $('.rh-price-f').hidden = market; $('.rh-tif-f').hidden = market;
      $('.rh-qty').step = market ? 'any' : '1';
      box.classList.toggle('selling', o.side === 'sell');
    }
    async function loadOrders() {
      const r = await call('/rh/orders?symbol=' + encodeURIComponent(sym));
      const list = (r.orders || []);
      $('.rh-log').hidden = !list.length;
      $('.rh-log ul').innerHTML = list.map(orderRow).join('');
    }
    async function load() {
      loaded = true;
      const s = await call('/rh/status');
      live = !!s.live;
      if (!s.ok || !s.logged_in) { sum.textContent = 'not logged in'; $('.rh-login').hidden = false; $('.rh-form').hidden = true; }
      else { sum.textContent = live ? 'Live orders' : 'Dry run'; $('.rh-login').hidden = true; $('.rh-form').hidden = false; }
      loadOrders();
    }
    box.addEventListener('toggle', () => { if (box.open && !loaded) load(); });
    if (box.open || location.hash === '#rhorder') { box.open = true; load(); }
    else call('/rh/status').then(s => { live = !!s.live; sum.textContent = !s.ok || !s.logged_in ? 'not logged in' : live ? 'Live orders' : 'Dry run'; });
    box.addEventListener('change', e => { if (e.target.closest('.rh-form') && !e.target.closest('.rh-confirm')) { shape(); stale(); } });
    box.addEventListener('input', e => { if (e.target.closest('.rh-grid')) stale(); });
    shape();

    $('.rh-preview-btn').addEventListener('click', async () => {
      say('Asking Robinhood…'); stale();
      const r = await call('/rh/preview', order());
      if (!r.ok) { say(r.error, 'bad'); if (r.login) load(); return; }
      preview = r; live = r.live; say('');
      const o = r.order;
      const facts = [
        ['Last', usd(r.last)], ['Bid / ask', `${usd(r.bid)} / ${usd(r.ask)}`],
        ['You hold', `${(+r.held).toLocaleString('en-US', {maximumFractionDigits: 6})} shares`],
        [o.side === 'buy' ? 'Buying power' : 'Can sell', o.side === 'buy' ? usd(r.buying_power) : `${(+r.available).toLocaleString('en-US', {maximumFractionDigits: 6})} shares`],
        ['About', usd(r.est_value)]];
      if (r.live) facts.push(['Today so far', `${usd(r.used_today)} of ${usd(r.cap)}`]);
      check.innerHTML = `<div class="preview"><p><b>${esc(r.phrase)}</b> · ${esc(r.name)} · ${o.kind === 'limit' ? 'limit ' + usd(o.price) + (o.tif === 'gtc' ? ', until cancelled' : ', today only') : 'market, today'}</p>
        <dl class="rh-facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl></div>
        ${r.problems.map(p => `<div class="note bad">${esc(p)}</div>`).join('')}
        ${r.warnings.map(p => `<div class="note warn">${esc(p)}</div>`).join('')}
        ${r.live ? '' : '<div class="note"><span><b>Dry run.</b> Placing only logs it here. Live orders are switched on in Settings.</span></div>'}`;
      check.hidden = false;
      if (!r.problems.length) {
        $('.rh-phrase').textContent = r.phrase; $('.rh-typed').value = ''; $('.rh-pin').value = '';
        $('.rh-pin-f').hidden = !r.live;
        $('.rh-place span').textContent = r.live ? 'Place order on Robinhood' : 'Log dry run';
        conf.hidden = false;
      }
    });
    $('.rh-place').addEventListener('click', async () => {
      if (!preview) return;
      const typed = $('.rh-typed').value.trim().toUpperCase().replace(/\s+/g, ' ');
      if (typed !== preview.phrase) { say(`Type ${preview.phrase} exactly.`, 'bad'); $('.rh-typed').focus(); return; }
      if (preview.live && !$('.rh-pin').value) { say('Enter the order PIN.', 'bad'); $('.rh-pin').focus(); return; }
      const btn = $('.rh-place'); btn.disabled = true; say(preview.live ? 'Sending to Robinhood…' : 'Checking…');
      const r = await call('/rh/place', {order: order(), confirm: typed, pin: $('.rh-pin').value});
      btn.disabled = false;
      if (!r.ok) { say(r.error, 'bad'); return; }
      say(r.dry ? `Dry run logged: ${r.phrase}. Nothing was sent.` : `Sent: ${r.phrase}. Robinhood says ${r.state}.`, 'good');
      stale(); $('.rh-qty').value = ''; loadOrders();
    });
    $('.rh-log').addEventListener('click', async e => {
      const c = e.target.closest('[data-cancel]'), f = e.target.closest('[data-refresh]');
      if (!c && !f) return;
      const id = (c || f).dataset.cancel || (c || f).dataset.refresh;
      (c || f).disabled = true;
      const r = await call(`/rh/orders/${id}/${c ? 'cancel' : 'refresh'}`, {});
      if (!r.ok) say(r.error, 'bad');
      loadOrders();
    });
  }

  // ---------- Settings panel ----------
  const set = document.getElementById('robinhood');
  if (set) {
    const $ = s => set.querySelector(s);
    const msg = $('.rh-msg');
    function say(text, tone) { msg.className = 'rh-msg small ' + (tone || 'muted'); msg.textContent = text || ''; }
    let polling = null;
    function paint(s) {
      const inState = s.login && s.login.state;
      $('.rh-in').hidden = !s.logged_in; $('.rh-out').hidden = !!s.logged_in;
      $('.rh-code-f').hidden = inState !== 'need_code';
      set.querySelector('.fold-sum').textContent = (s.logged_in ? 'logged in' : 'not logged in') + ' · ' + (s.live ? 'live' : 'dry run');
      $('.rh-live').checked = !!s.live; $('.rh-live').disabled = !!s.locked;
      $('.rh-cap').value = s.cap;
      $('.rh-used').textContent = `${usd(s.used_today)} placed today`;
      $('.rh-oldpin-f').hidden = !s.has_pin;
      $('.rh-pinstate').textContent = s.locked ? 'Locked after wrong PINs. Unlock on the server.' : s.has_pin ? 'Set' : 'Not set. Live orders need one.';
      if (inState === 'waiting') say('Waiting for you to tap Approve in the Robinhood app…');
      else if (inState === 'failed' || inState === 'need_code') say(s.login.msg, 'bad');
      else if (inState === 'ok' && s.logged_in) say('');
    }
    async function refresh() {
      const s = await call('/rh/status');
      if (s.ok) paint(s);
      if (s.login && s.login.state === 'waiting') { clearTimeout(polling); polling = setTimeout(refresh, 4000); }
      return s;
    }
    set.addEventListener('toggle', () => { if (set.open) refresh(); });
    if (location.hash === '#robinhood') set.open = true;
    refresh();
    $('.rh-login-btn').addEventListener('click', async () => {
      const r = await call('/rh/login', {username: $('.rh-user').value, password: $('.rh-pass').value, code: $('.rh-code').value});
      $('.rh-pass').value = '';
      if (!r.ok) { say(r.error, 'bad'); return; }
      say('Waiting for you to tap Approve in the Robinhood app…'); setTimeout(refresh, 3000);
    });
    $('.rh-logout').addEventListener('click', async () => { await call('/rh/logout', {}); refresh(); });
    async function save(body, okText) {
      const r = await call('/rh/settings', body);
      if (!r.ok) { say(r.error, 'bad'); refresh(); return false; }
      say(okText, 'good'); paint({...r, logged_in: !$('.rh-in').hidden});
      return true;
    }
    $('.rh-live').addEventListener('change', async e => {
      const on = e.target.checked;
      if (on && !$('.rh-pin-now').value) { e.target.checked = false; say('Enter your order PIN below the switch first.', 'bad'); $('.rh-pin-now').focus(); return; }
      await save({live: on, pin: $('.rh-pin-now').value}, on ? 'Live orders are on. Orders now go to Robinhood.' : 'Dry run. Nothing is sent to Robinhood.');
      $('.rh-pin-now').value = '';
    });
    $('.rh-cap').addEventListener('change', e => save({cap: e.target.value}, 'Daily limit saved.'));
    $('.rh-setpin').addEventListener('click', async () => {
      if (await save({new_pin: $('.rh-newpin').value, pin: $('.rh-oldpin').value}, 'PIN saved.')) { $('.rh-newpin').value = ''; $('.rh-oldpin').value = ''; }
    });
  }
})();
