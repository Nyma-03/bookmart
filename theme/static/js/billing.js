/* Bill and purchase screens: click a book -> it lands on the bill, totals update live.
   Both get a finder for the client / supplier (name or phone) and "add new" for people and products.
   The server re-checks everything (stock, prices, totals) when the form is submitted. */
(function () {
  var form = document.getElementById('bill');
  if (!form) return;

  var isSale = form.dataset.kind === 'sale';
  var isLive = form.dataset.live === '1';          // editing a bill that is already confirmed
  var books = JSON.parse(document.getElementById('books-data').textContent);
  var state = JSON.parse(document.getElementById('state-data').textContent);
  var clientsEl = document.getElementById('clients-data');
  var clients = clientsEl ? JSON.parse(clientsEl.textContent) : [];
  var orig = state.orig || {};                      // qty this bill already took from stock (live edit)
  var byId = {};
  books.forEach(function (b) { byId[b.id] = b; });
  var csrf = (form.querySelector('[name=csrfmiddlewaretoken]') || {}).value || '';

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
  function show(el, on) { if (el) el.classList.toggle('hidden', !on); }

  function postJSON(url, data) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'X-Requested-With': 'XMLHttpRequest' },
      body: JSON.stringify(data)
    }).then(function (r) { return r.json().catch(function () { return { ok: false, error: 'Something went wrong. Please try again.' }; }); })
      .catch(function () { return { ok: false, error: 'No connection. Please try again.' }; });
  }

  /* ---- fill the header fields from the saved/posted state ---- */
  var noun = isSale ? 'client' : 'supplier';
  if (form.elements.date) form.elements.date.value = state.date || '';
  if (form.elements.note) form.elements.note.value = state.note || '';
  if (form.elements.paid) form.elements.paid.value = state.paid || 0;
  if (form.elements.discount) form.elements.discount.value = state.discount || 0;
  if (isSale && !isLive) {
    var pt = state.payment_type === 'credit' ? 'credit' : 'cash';
    $('pt-' + pt).checked = true;
  }

  /* ---- client finder (sales): search by name or phone, or add a new client right here ---- */
  var clientInput = $('client');
  function phoneKey(s) {
    var d = String(s || '').replace(/\D/g, '');
    return d.indexOf('880') === 0 ? '0' + d.slice(3) : d;
  }
  function selectClient(c) {
    clientInput.value = c ? c.id : '';
    show($('clientChosen'), !!c); show($('clientFinder'), !c); show($('clientNew'), false);
    if (c) $('clientChosenText').innerHTML = '<b>' + esc(c.name) + '</b>' + (c.phone ? ' <span class="muted">' + esc(c.phone) + '</span>' : '');
    else { $('clientSearch').value = ''; renderClients(); $('clientSearch').focus(); }
  }
  function renderClients() {
    var ul = $('clientList'), raw = $('clientSearch').value.trim(), q = raw.toLowerCase(), pk = phoneKey(raw);
    if (!raw) { ul.innerHTML = ''; show(ul, false); return; }
    var hits = clients.filter(function (c) {
      return c.name.toLowerCase().indexOf(q) > -1 || (pk.length >= 3 && phoneKey(c.phone).indexOf(pk) > -1);
    }).slice(0, 8);
    ul.innerHTML = '';
    hits.forEach(function (c) {
      var li = document.createElement('li');
      li.innerHTML = '<button type="button" data-id="' + c.id + '"><span class="t">' + esc(c.name) + '</span><span class="a">' + esc(c.phone || 'no phone') + '</span></button>';
      ul.appendChild(li);
    });
    var li = document.createElement('li');
    li.innerHTML = '<button type="button" class="add" data-add="1">+ Add &ldquo;' + esc(raw) + '&rdquo; as a new ' + noun + '</button>';
    ul.appendChild(li);
    show(ul, true);
  }
  function clientError(html) { var e = $('cn-err'); e.innerHTML = html; show(e, !!html); }
  if (clientInput) {
    var first = clients.filter(function (c) { return String(c.id) === String(state[noun]); })[0];
    selectClient(first || null);
    $('clientSearch').addEventListener('input', renderClients);
    $('clientSearch').addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      var b = $('clientList').querySelector('button'); if (b) b.click();
    });
    $('clientChange').addEventListener('click', function () { selectClient(null); });
    $('clientList').addEventListener('click', function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.dataset.add) {
        var raw = $('clientSearch').value.trim(), looksPhone = /^[\d+\s-]{5,}$/.test(raw);
        $('cn-name').value = looksPhone ? '' : raw; $('cn-phone').value = looksPhone ? raw : '';
        $('cn-email').value = ''; clientError('');
        show($('clientNew'), true); show($('clientList'), false);
        (looksPhone ? $('cn-name') : $('cn-phone')).focus();
      } else {
        selectClient(clients.filter(function (c) { return String(c.id) === b.dataset.id; })[0]);
      }
    });
    $('cn-cancel').addEventListener('click', function () { show($('clientNew'), false); renderClients(); });
    $('cn-save').addEventListener('click', function () {
      var btn = this; btn.disabled = true; clientError('');
      postJSON($('clientNew').dataset.url, { name: $('cn-name').value, phone: $('cn-phone').value, email: $('cn-email').value })
        .then(function (r) {
          btn.disabled = false;
          if (r.ok) { var person = r.client || r.supplier; clients.push(person); selectClient(person); return; }
          var msg = esc(r.error || 'Please check the details.');
          if (r.existing) {
            clients.push(r.existing);
            clientError(msg + ' <button type="button" class="btn sm" id="cn-use">Use ' + esc(r.existing.name) + '</button>');
            $('cn-use').addEventListener('click', function () { selectClient(r.existing); });
          } else clientError(msg);
        });
    });
    form.addEventListener('submit', function (e) {
      if (!clientInput.value) {
        e.preventDefault();
        show($('clientFinder'), true); $('clientSearch').focus();
        $('clientSearch').scrollIntoView({ block: 'center' });
      }
    });
  }

  /* ---- book picker ---- */
  var quick = $('bookNew');
  function renderPicker() {
    var raw = (search.value || '').trim(), q = raw.toLowerCase();
    var shown = books.filter(function (b) {
      return !q || b.title.toLowerCase().indexOf(q) > -1 || (b.author || '').toLowerCase().indexOf(q) > -1;
    });
    list.innerHTML = shown.length || quick ? '' : '<li class="empty">Nothing matches. Add it in Stock first.</li>';
    shown.forEach(function (b) {
      var li = document.createElement('li');
      var out = isSale && b.stock <= 0;
      li.innerHTML = '<button type="button" class="' + (out ? 'out' : '') + '" data-id="' + b.id + '">' +
        '<span class="t">' + esc(b.title) + '</span><span class="p">' + fmt(num(b.price)) + '</span>' +
        '<span class="a">' + esc(b.author || '') + '</span><span class="st">' + b.stock + ' in stock</span></button>';
      list.appendChild(li);
    });
    if (quick && raw) {
      var li2 = document.createElement('li');
      li2.innerHTML = '<button type="button" class="add" data-add="1">+ Add &ldquo;' + esc(raw) + '&rdquo; ' + (isSale ? 'as a new item' : 'to stock as a new item') + '</button>';
      list.appendChild(li2);
    }
  }
  function openQuick(name) {
    $('bn-title').value = name || ''; $('bn-detail').value = ''; $('bn-sell').value = '0';
    if ($('bn-cost')) $('bn-cost').value = '0';
    if ($('bn-stock')) $('bn-stock').value = '1';
    show($('bn-err'), false); show(quick, true);
    $('bn-' + (name ? 'sell' : 'title')).focus();
  }
  list.addEventListener('click', function (e) {
    var btn = e.target.closest('button[data-id], button[data-add]');
    if (!btn) return;
    if (btn.dataset.add) openQuick(search.value.trim()); else addBook(Number(btn.dataset.id));
  });
  search.addEventListener('input', renderPicker);
  search.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    var first = list.querySelector('button[data-id]');
    if (first) addBook(Number(first.dataset.id));
  });
  if (quick) {
    $('bookNewOpen').addEventListener('click', function () { openQuick(search.value.trim()); });
    $('bn-cancel').addEventListener('click', function () { show(quick, false); });
    $('bn-save').addEventListener('click', function () {
      var btn = this, err = $('bn-err'); btn.disabled = true; show(err, false);
      postJSON(quick.dataset.url, {
        title: $('bn-title').value, author: $('bn-detail').value, sell_price: $('bn-sell').value,
        cost_price: $('bn-cost') ? $('bn-cost').value : '0', stock: $('bn-stock') ? $('bn-stock').value : '0',
        mode: isSale ? 'sale' : 'purchase'
      }).then(function (r) {
        btn.disabled = false;
        if (!r.ok) { err.textContent = r.error || 'Please check the details.'; show(err, true); return; }
        books.push(r.book); byId[r.book.id] = r.book;
        show(quick, false); search.value = ''; renderPicker(); addBook(r.book.id);
      });
    });
  }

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

  var paidTouched = false;
  function update() {
    var subtotal = 0, used = {};
    lines.forEach(function (l) { used[l.book] = (used[l.book] || 0) + num(l.qty); });
    Array.prototype.forEach.call(tbody.children, function (tr, i) {
      var l = lines[i], b = byId[l.book], amt = num(l.qty) * num(l.price), over = tr.querySelector('.over');
      var avail = b.stock + (isLive ? (orig[b.id] || 0) : 0);   // a live bill may reuse what it already took
      subtotal += amt;
      tr.querySelector('.amt').textContent = fmt(amt);
      var short = isSale && used[l.book] > avail;
      tr.classList.toggle('warnrow', short);
      over.classList.toggle('hidden', !short);
      over.textContent = short ? 'Only ' + avail + ' available' : '';
    });
    noLines.classList.toggle('hidden', lines.length > 0);
    tbody.parentNode.classList.toggle('hidden', lines.length === 0);

    var discount = form.elements.discount ? num(form.elements.discount.value) : 0;
    var total = Math.max(subtotal - discount, 0);
    $('subtotal').textContent = fmt(subtotal);
    $('total').textContent = fmt(total);

    if (isLive) {
      var already = num(state.already_paid), diff = total - already, extra = 0;
      $('alreadyPaid').textContent = fmt(already);
      show($('extraBox'), diff > 0.004);
      show($('refundBox'), diff < -0.004);
      if (diff < -0.004) $('refundAmt').textContent = fmt(-diff);
      if (diff > 0.004) {
        if (isSale && state.payment_type !== 'credit' && !paidTouched) form.elements.paid.value = diff.toFixed(2);
        extra = Math.min(num(form.elements.paid.value), diff);
      }
      $('due').textContent = fmt(Math.max(diff - extra, 0));
      return;
    }
    var credit = !isSale || $('pt-credit').checked;
    var paid = credit ? Math.min(num(form.elements.paid && form.elements.paid.value), total) : total;
    $('due').textContent = fmt(total - paid);
    if (isSale) {
      show($('paidBox'), credit);
      show($('cashNote'), !credit);
    }
  }

  ['discount', 'paid'].forEach(function (n) {
    if (form.elements[n]) form.elements[n].addEventListener('input', update);
  });
  if (isLive && form.elements.paid) form.elements.paid.addEventListener('input', function () { paidTouched = true; });
  if (isLive) {
    form.addEventListener('submit', function () {
      if ($('extraBox').classList.contains('hidden')) form.elements.paid.value = 0;
    });
  }
  if (isSale && !isLive) {
    $('pt-cash').addEventListener('change', update);
    $('pt-credit').addEventListener('change', update);
  }
  form.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.tagName === 'INPUT' && e.target.type !== 'submit') e.preventDefault();
  });

  renderPicker();
  renderLines();
})();
