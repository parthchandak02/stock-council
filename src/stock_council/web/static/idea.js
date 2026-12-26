// Study an idea: the box, "show all", and the tick bar with its cost. Listeners sit on the document, because
// live.js swaps the page's content in when a study finishes.
(function () {
  const q = document.getElementById('idea-q'), form = document.getElementById('ideaform');
  q?.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(document.getElementById('idea-btn')); } });
  document.getElementById('idea-sector')?.addEventListener('change', e => { if (e.target.value) q.value = e.target.value; });
  form?.addEventListener('submit', e => {
    if (e.submitter?.name !== 'chip' && q.value.trim().length < 2) { e.preventDefault(); q.focus(); }
  });

  function count() {
    const f = document.getElementById('ideapicks'), btn = document.getElementById('askideas');
    if (!f || !btn) return;
    const boxes = [...f.querySelectorAll('input[name=pick]')], n = boxes.filter(b => b.checked).length, cap = +f.dataset.cap;
    boxes.forEach(b => { b.disabled = !b.checked && n >= cap; });
    btn.disabled = !n;
    document.getElementById('askbar').classList.toggle('on', n > 0);
    document.getElementById('asknote').textContent = n
      ? `${n} chosen${n >= cap ? ' (the most)' : ''} · about $${(n * +f.dataset.each).toFixed(2)}` : `Tick up to ${cap} for the AI council`;
  }
  document.addEventListener('change', e => { if (e.target.name === 'pick') count(); });
  document.addEventListener('click', e => {
    const b = e.target.closest('.ishow');
    if (b) { b.previousElementSibling.classList.add('all'); b.remove(); }
  });
  // one press, one paid run: the button stays off after it is pressed
  document.addEventListener('submit', e => {
    if (e.target.id === 'ideapicks') setTimeout(() => { document.getElementById('askideas').disabled = true; });
  });
  document.addEventListener('live:updated', count);
  window.addEventListener('pageshow', count);      // the browser's Back button keeps ticks
})();
