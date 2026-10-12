/* Bill and purchase screens: click a book -> it lands on the bill, totals update live.
   The server re-checks everything (stock, prices, totals) when the form is submitted. */
(function () {
  var form = document.getElementById('bill');
  if (!form) return;

  var isSale = form.dataset.kind === 'sale';
  var books = JSON.parse(document.getElementById('books-data').textContent);
  var state = JSON.parse(document.getElementById('state-data').textContent);
  var byId = {};
  books.forEach(function (b) { byId[b.id] = b; });

  var $ = function (id) { return document.getElementById(id); };
  var tbody = $('lines'), noLines = $('noLines'), list = $('bookList'), search = $('bookSearch');
  var lines = (state.lines || []).filter(function (l) { return byId[l.book]; })
    .map(function (l) { return { book: Number(l.book), qty: l.qty, price: l.price }; });

  function group(whole) {
    if (whole.length <= 3) return whole;
    return whole.slice(0, -3).replace(/\B(?=(\d\d)+$)/g, ',') + ',' + whole.slice(-3);
  }
  function fmt(n) {
    var neg = n < 0, s = Math.abs(n).toFixed(2).split('.');
    return (neg ? '-' : '') + '৳' + group(s[0]) + '.' + s[1];
  }
  function num(v) { var n = parseFloat(v); return isNaN(n) ? 0 : n; }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }

  /* ---- fill the header fields from the saved/posted state ---- */
  var partner = form.elements[isSale ? 'client' : 'supplier'];
  if (partner) partner.value = state[isSale ? 'client' : 'supplier'] || '';
  if (form.elements.date) form.elements.date.value = state.date || '';
  if (form.elements.note) form.elements.note.value = state.note || '';
  if (form.elements.paid) form.elements.paid.value = state.paid || 0;
  if (form.elements.discount) form.elements.discount.value = state.discount || 0;
  if (isSale) {
    var pt = state.payment_type === 'credit' ? 'credit' : 'cash';
    $('pt-' + pt).checked = true;
  }

  /* ---- book picker ---- */
  function renderPicker() {
    var q = (search.value || '').trim().toLowerCase();
    var shown = books.filter(function (b) {
      return !q || b.title.toLowerCase().indexOf(q) > -1 || (b.author || '').toLowerCase().indexOf(q) > -1;
    });
    list.innerHTML = shown.length ? '' : '<li class="empty">Nothing matches. Add it in Stock first.</li>';
    shown.forEach(function (b) {
      var li = document.createElement('li');
      var out = isSale && b.stock <= 0;
      li.innerHTML = '<button type="button" class="' + (out ? 'out' : '') + '" data-id="' + b.id + '">' +
        '<span class="t">' + esc(b.title) + '</span><span class="p">' + fmt(num(b.price)) + '</span>' +
        '<span class="a">' + esc(b.author || '') + '</span><span class="st">' + b.stock + ' in stock</span></button>';
      list.appendChild(li);
    });
  }
  list.addEventListener('click', function (e) {
    var btn = e.target.closest('button[data-id]');
    if (btn) addBook(Number(btn.dataset.id));
  });
  search.addEventListener('input', renderPicker);
  search.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    var first = list.querySelector('button[data-id]');
    if (first) addBook(Number(first.dataset.id));
  });

  function addBook(id) {
    var existing = lines.filter(function (l) { return l.book === id; })[0];
    if (existing) existing.qty = String(num(existing.qty) + 1);
    else lines.push({ book: id, qty: '1', price: byId[id].price });
    renderLines();
  }

  /* ---- bill lines ---- */
  function renderLines() {
    tbody.innerHTML = '';
    lines.forEach(function (l, i) {
      var b = byId[l.book], tr = document.createElement('tr');
      tr.innerHTML =
        '<td>' + esc(b.title) + '<span class="over hidden"></span><input type="hidden" name="book" value="' + b.id + '"></td>' +
        '<td><input type="number" name="qty" min="1" step="1" value="' + esc(l.qty) + '" aria-label="Quantity"></td>' +
        '<td><input type="number" name="price" min="0" step="0.01" value="' + esc(l.price) + '" aria-label="Price"></td>' +
        '<td class="r amt"></td>' +
        '<td><button type="button" class="x" aria-label="Remove ' + esc(b.title) + '">&times;</button></td>';
      tr.querySelector('[name=qty]').addEventListener('input', function (e) { l.qty = e.target.value; update(); });
      tr.querySelector('[name=price]').addEventListener('input', function (e) { l.price = e.target.value; update(); });
      tr.querySelector('.x').addEventListener('click', function () { lines.splice(i, 1); renderLines(); });
      tr.addEventListener('keydown', function (e) { if (e.key === 'Enter') e.preventDefault(); });
      tbody.appendChild(tr);
    });
    update();
  }

  function update() {
    var subtotal = 0, used = {};
    lines.forEach(function (l) { used[l.book] = (used[l.book] || 0) + num(l.qty); });
    Array.prototype.forEach.call(tbody.children, function (tr, i) {
      var l = lines[i], b = byId[l.book], amt = num(l.qty) * num(l.price), over = tr.querySelector('.over');
      subtotal += amt;
      tr.querySelector('.amt').textContent = fmt(amt);
      var short = isSale && used[l.book] > b.stock;
      tr.classList.toggle('warnrow', short);
      over.classList.toggle('hidden', !short);
      over.textContent = short ? 'Only ' + b.stock + ' in stock' : '';
    });
    noLines.classList.toggle('hidden', lines.length > 0);
    tbody.parentNode.classList.toggle('hidden', lines.length === 0);

    var discount = form.elements.discount ? num(form.elements.discount.value) : 0;
    var total = Math.max(subtotal - discount, 0);
    var credit = !isSale || $('pt-credit').checked;
    var paid = credit ? Math.min(num(form.elements.paid && form.elements.paid.value), total) : total;
    $('subtotal').textContent = fmt(subtotal);
    $('total').textContent = fmt(total);
    $('due').textContent = fmt(total - paid);
    if (isSale) {
      $('paidBox').classList.toggle('hidden', !credit);
      $('cashNote').classList.toggle('hidden', credit);
    }
  }

  ['discount', 'paid'].forEach(function (n) {
    if (form.elements[n]) form.elements[n].addEventListener('input', update);
  });
  if (isSale) {
    $('pt-cash').addEventListener('change', update);
    $('pt-credit').addEventListener('change', update);
  }
  form.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.tagName === 'INPUT' && e.target.type !== 'submit') e.preventDefault();
  });

  renderPicker();
  renderLines();
})();
