// Feedback sheet: words, a picture of the screen you were on (you can draw on it), photos, a voice note,
// plus the page and device details. Everything posts to /feedback (the India app keeps one list for both markets).
(function () {
  const $ = id => document.getElementById(id);
  const dlg = $('fb'), btn = $('fb-btn');
  if (!dlg || !btn) return;
  const store = {
    get(k) { try { return localStorage.getItem(k) || ''; } catch (e) { return ''; } },
    set(k, v) { try { v ? localStorage.setItem(k, v) : localStorage.removeItem(k); } catch (e) {} },
  };
  const ICON = (n, s) => `<svg class="ic" width="${s}" height="${s}" aria-hidden="true"><use href="/static/icons.svg?v=2#${n}${s <= 16 ? '-b' : ''}"/></svg>`;

  // Recent script errors on this page, sent along (the most useful context for "it's broken").
  const errors = [];
  addEventListener('error', e => { errors.push(String(e.message || e.error || 'error').slice(0, 300) + (e.filename ? ` @ ${e.filename.split('/').pop()}:${e.lineno}` : '')); errors.splice(0, errors.length - 5); });
  addEventListener('unhandledrejection', e => { errors.push('promise: ' + String(e.reason && e.reason.message || e.reason).slice(0, 300)); errors.splice(0, errors.length - 5); });

  const text = $('fb-text'), who = $('fb-who'), att = $('fb-att'), err = $('fb-err'), send = $('fb-send');
  let items = [];          // {kind: 'screen'|'photo', blob, url, el}
  let voice = null;        // {blob, url}
  let shooting = null;     // the screen capture in progress
  let rec = null;

  function say(msg) { err.textContent = msg || ''; err.hidden = !msg; }

  // ---------- screen capture (the page as drawn, not a system screenshot: works on iPhone too) ----------
  let lib = null;
  function loadLib() {
    if (window.modernScreenshot) return Promise.resolve(window.modernScreenshot);
    return lib = lib || new Promise((ok, no) => {
      const s = document.createElement('script');
      s.src = '/static/vendor/modern-screenshot-4.7.0.js';
      s.onload = () => ok(window.modernScreenshot); s.onerror = no;
      document.head.appendChild(s);
    });
  }
  function timeout(p, ms) { return Promise.race([p, new Promise((_, no) => setTimeout(() => no(new Error('timeout')), ms))]); }

  // The Google Fonts stylesheet can't be read across origins, and a page picture can't load fonts by link:
  // fetch the Latin font files once and hand them over inline, so the picture keeps the site's look.
  let fontCss = null;
  async function fonts() {
    if (fontCss !== null) return fontCss;
    fontCss = '';
    try {
      const l = document.querySelector('link[rel=stylesheet][href*="fonts.googleapis"]');
      const css = await (await fetch(l.href)).text();
      const faces = css.split('/* ').filter(b => b.startsWith('latin */') && !/Tiro/.test(b));
      const out = await Promise.all(faces.map(async b => {
        const m = b.match(/url\((https:[^)]+)\)/);
        if (!m) return '';
        const blob = await (await fetch(m[1])).blob();
        const data = await new Promise(ok => { const r = new FileReader(); r.onload = () => ok(r.result); r.readAsDataURL(blob); });
        return b.slice(b.indexOf('@font-face')).replace(m[1], data);
      }));
      fontCss = out.join('\n');
    } catch (e) { fontCss = ''; }
    return fontCss;
  }

  // The whole page is drawn (fixed and sticky bars where they belong), then cut to the part that was on screen.
  async function captureScreen() {
    const [ms, css] = await Promise.all([loadLib(), fonts()]);
    const w = document.documentElement.clientWidth, vh = innerHeight, y = scrollY;
    const full = document.documentElement.scrollHeight;
    // iPhones refuse canvases over ~16 M pixels: lower the scale on long pages
    const scale = Math.max(0.5, Math.min(devicePixelRatio || 1, 2, Math.sqrt(14e6 / (w * full))));
    const skip = new Set([dlg, $('fb-toast'), $('upd')]);
    const page = await ms.domToCanvas(document.documentElement, {
      width: w, height: full, scale, backgroundColor: getComputedStyle(document.body).backgroundColor,
      // bars pinned to the window (bottom tabs) would land mid-page in a whole-page picture: left out
      filter: n => !skip.has(n) && !(n.nodeType === 1 && getComputedStyle(n).position === 'fixed'),
      font: css ? {cssText: css} : false, timeout: 8000,
    });
    const c = document.createElement('canvas');
    c.width = Math.round(w * scale); c.height = Math.round(Math.min(vh, full - y) * scale);
    c.getContext('2d').drawImage(page, 0, Math.round(y * scale), c.width, c.height, 0, 0, c.width, c.height);
    return await new Promise(ok => c.toBlob(ok, 'image/jpeg', 0.85));
  }

  function startShot() {
    $('fb-shot').hidden = true;
    const tile = addTile({kind: 'screen', pending: true});
    shooting = timeout(captureScreen(), 15000).then(blob => {
      if (!blob) throw new Error('empty');
      fill(tile, blob);
    }).catch(() => { removeItem(tile); $('fb-shot').hidden = false; }).finally(() => { shooting = null; });
  }

  // ---------- attachments ----------
  function addTile(it) {
    const el = document.createElement('div');
    el.className = 'fb-tile pic' + (it.pending ? ' wait' : '');
    el.innerHTML = `<button type="button" class="fb-pic" aria-label="${it.kind === 'screen' ? 'Picture of this screen' : 'Photo'}: tap to draw on it">${it.pending ? ICON('spin', 20).replace('class="ic"', 'class="ic spin"') : ''}</button>`
      + `<button type="button" class="fb-del" aria-label="Remove">${ICON('x', 14)}</button>`
      + `<span class="fb-cap">${it.kind === 'screen' ? 'This screen' : 'Photo'}</span>`;
    it.el = el;
    att.insertBefore(el, $('fb-shot'));
    items.push(it);
    el.querySelector('.fb-del').onclick = () => { removeItem(it); if (it.kind === 'screen') $('fb-shot').hidden = false; };
    el.querySelector('.fb-pic').onclick = () => it.blob && draw(it);
    if (it.blob) fill(it, it.blob);
    return it;
  }
  function fill(it, blob) {
    if (it.url) URL.revokeObjectURL(it.url);
    it.blob = blob; it.url = URL.createObjectURL(blob); it.pending = false;
    it.el.classList.remove('wait');
    it.el.querySelector('.fb-pic').innerHTML = `<img src="${it.url}" alt="">`;
  }
  function removeItem(it) {
    items = items.filter(x => x !== it);
    if (it.url) URL.revokeObjectURL(it.url);
    it.el && it.el.remove();
  }

  async function shrink(file) {   // phone photos are 3 to 12 MB; 1600 px JPEG is plenty to see a problem
    try {
      const img = await createImageBitmap(file);
      const k = Math.min(1, 1600 / Math.max(img.width, img.height));
      const c = document.createElement('canvas');
      c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      return await new Promise(ok => c.toBlob(b => ok(b || file), 'image/jpeg', 0.85));
    } catch (e) { return file; }
  }
  $('fb-photo').addEventListener('change', async e => {
    for (const f of [...e.target.files].slice(0, 6)) {
      if (items.length >= 6) { say('Up to 6 pictures.'); break; }
      addTile({kind: 'photo', blob: await shrink(f)});
    }
    e.target.value = '';
  });
  $('fb-shot').onclick = startShot;

  // ---------- draw on a picture ----------
  const pad = $('fb-draw'), cv = $('fb-cv'), cx = cv.getContext('2d');
  let editing = null, strokes = [], base = null;
  function draw(it) {
    editing = it; strokes = [];
    base = new Image();
    base.onload = () => {
      const k = Math.min(1, 1600 / Math.max(base.width, base.height));
      cv.width = Math.round(base.width * k); cv.height = Math.round(base.height * k);
      paint(); $('fb-form').hidden = true; pad.hidden = false;
    };
    base.src = it.url;
  }
  function paint() {
    cx.drawImage(base, 0, 0, cv.width, cv.height);
    cx.lineCap = cx.lineJoin = 'round'; cx.strokeStyle = '#e5484d'; cx.lineWidth = Math.max(4, cv.width / 110);
    for (const s of strokes) { cx.beginPath(); s.forEach(([x, y], i) => i ? cx.lineTo(x, y) : cx.moveTo(x, y)); cx.stroke(); }
  }
  function pt(e) { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * cv.width / r.width, (e.clientY - r.top) * cv.height / r.height]; }
  cv.addEventListener('pointerdown', e => { cv.setPointerCapture(e.pointerId); strokes.push([pt(e)]); paint(); });
  cv.addEventListener('pointermove', e => { if (e.buttons || e.pointerType === 'touch') { const s = strokes[strokes.length - 1]; if (s && cv.hasPointerCapture(e.pointerId)) { s.push(pt(e)); paint(); } } });
  $('fb-undo').onclick = () => { strokes.pop(); paint(); };
  function closeDraw(keep) {
    pad.hidden = true; $('fb-form').hidden = false;
    const it = editing;
    if (keep && strokes.length && it) cv.toBlob(b => b && fill(it, b), 'image/jpeg', 0.88);
    editing = null;
  }
  $('fb-done').onclick = () => closeDraw(true);

  // ---------- voice note ----------
  const vbox = $('fb-voice'), audio = $('fb-audio');
  function voiceUI(state) {   // 'rec' | 'done' | 'none'
    vbox.hidden = state === 'none';
    $('fb-rec').hidden = $('fb-stop').hidden = state !== 'rec';
    audio.hidden = $('fb-voice-rm').hidden = state !== 'done';
    $('fb-mic').hidden = state !== 'none';
  }
  $('fb-mic').onclick = async () => {
    say('');
    if (!navigator.mediaDevices || !window.MediaRecorder) return say("This browser can't record. Use the keyboard's microphone to dictate instead.");
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({audio: true}); }
    catch (e) { return say('Microphone not allowed. Allow it in the browser settings, or use the keyboard microphone to dictate.'); }
    const type = ['audio/mp4', 'audio/webm;codecs=opus', 'audio/webm', 'audio/ogg'].find(t => MediaRecorder.isTypeSupported(t)) || '';
    const mr = new MediaRecorder(stream, type ? {mimeType: type} : undefined);
    const chunks = [], t0 = Date.now();
    mr.ondataavailable = e => e.data.size && chunks.push(e.data);
    mr.onstop = () => {
      stream.getTracks().forEach(t => t.stop());
      clearInterval(rec.tick); rec = null;
      const blob = new Blob(chunks, {type: (mr.mimeType || type || 'audio/mp4').split(';')[0]});
      if (!blob.size) return voiceUI('none');
      voice = {blob, url: URL.createObjectURL(blob)};
      audio.src = voice.url; voiceUI('done');
    };
    mr.start(1000);
    rec = {mr, tick: setInterval(() => {
      const s = Math.floor((Date.now() - t0) / 1000);
      $('fb-time').textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
      if (s >= 300) mr.stop();            // 5 minutes at most
    }, 250)};
    $('fb-time').textContent = '0:00';
    voiceUI('rec');
  };
  $('fb-stop').onclick = () => rec && rec.mr.stop();
  $('fb-voice-rm').onclick = () => { if (voice) URL.revokeObjectURL(voice.url); voice = null; audio.removeAttribute('src'); voiceUI('none'); };

  // ---------- open / close / send ----------
  btn.addEventListener('click', () => {
    text.value = store.get('fb.draft');
    who.value = store.get('fb.who');
    say('');
    const fresh = !items.some(i => i.kind === 'screen');
    dlg.showModal();
    if (matchMedia('(min-width:720px)').matches) text.focus();
    if (fresh) startShot();        // after the sheet is up, the sheet itself is left out of the picture
  });
  text.addEventListener('input', () => store.set('fb.draft', text.value));
  who.addEventListener('input', () => store.set('fb.who', who.value.trim()));
  $('fb-x').onclick = () => dlg.close();
  dlg.addEventListener('click', e => { if (e.target === dlg) dlg.close(); });   // tap outside the sheet
  dlg.addEventListener('close', () => { if (rec) rec.mr.stop(); if (!pad.hidden) closeDraw(false); });

  function reset() {
    items.slice().forEach(removeItem);
    if (voice) URL.revokeObjectURL(voice.url);
    voice = null; audio.removeAttribute('src'); voiceUI('none');
    text.value = ''; store.set('fb.draft', '');
    $('fb-shot').hidden = true;
  }

  $('fb-form').addEventListener('submit', async e => {
    e.preventDefault();
    if (rec) { rec.mr.stop(); await new Promise(r => setTimeout(r, 300)); }
    if (!text.value.trim() && !voice) { say('Write a few words or record a voice note.'); text.focus(); return; }
    send.disabled = true; send.lastChild.textContent = 'Sending…';
    try {
      if (shooting) await shooting.catch(() => {});
      const fd = new FormData();
      fd.append('text', text.value.trim());
      fd.append('who', who.value.trim());
      fd.append('page', location.href);
      fd.append('title', document.title);
      fd.append('market', (window.B || '') === '/us' ? 'us' : 'in');
      fd.append('context', JSON.stringify({
        viewport: `${innerWidth}x${innerHeight}`, screen: `${screen.width}x${screen.height}`, dpr: devicePixelRatio,
        scroll: Math.round(scrollY), ua: navigator.userAgent, lang: navigator.language,
        tz: Intl.DateTimeFormat().resolvedOptions().timeZone, dark: matchMedia('(prefers-color-scheme: dark)').matches,
        app: matchMedia('(display-mode: standalone)').matches || !!navigator.standalone,
        build: (document.querySelector('meta[name=build]') || {}).content, referrer: document.referrer, errors,
      }));
      items.filter(i => i.blob).forEach((i, n) => fd.append(i.kind, i.blob, `${i.kind}-${n + 1}.jpg`));
      if (voice) fd.append('voice', voice.blob, 'voice.' + (voice.blob.type.includes('webm') ? 'webm' : voice.blob.type.includes('ogg') ? 'ogg' : 'm4a'));
      const r = await fetch('/feedback', {method: 'POST', body: fd});
      const j = await r.json().catch(() => ({}));
      if (!r.ok || !j.ok) throw new Error(j.error || `The site answered ${r.status}`);
      reset(); dlg.close();
      const t = $('fb-toast'); t.hidden = false; setTimeout(() => { t.hidden = true; }, 3500);
    } catch (x) {
      say(`Not sent: ${x.message || x}. Your words are kept; try again.`);
    } finally {
      send.disabled = false; send.lastChild.textContent = 'Send feedback';
    }
  });
})();
