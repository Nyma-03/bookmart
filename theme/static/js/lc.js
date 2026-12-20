/* L/C screens: boxes that hide their list until you type, then suggest matches ("typeahead").
   Nothing is removed from the list; it just stays out of the way until it is needed. */
(function () {
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function data(id) { var el = document.getElementById(id); return el ? JSON.parse(el.textContent) : []; }

  /* input: the text box.  items(): [{label, ...}].  pick(item): called when one is chosen.
     add(text): optional, called for the "+ Add" row (shown when nothing matches exactly).
     showAll: when true the box opens with the whole list as soon as it is clicked, and typing narrows it down. */
  function typeahead(input, items, pick, add, showAll) {
    var wrap = input.parentNode;
    wrap.classList.add('ta');
    var ul = document.createElement('ul');
    ul.className = 'results hidden'; ul.setAttribute('role', 'listbox');
    wrap.appendChild(ul);
    function hide() { ul.classList.add('hidden'); }
    function render(everything) {
      var raw = input.value.trim(), q = everything === true ? '' : raw.toLowerCase();   // clicking always lists the lot
      if (!raw && !showAll) { ul.innerHTML = ''; hide(); return; }
      var hits = items().filter(function (it) { return it.label.toLowerCase().indexOf(q) > -1; });
      if (!showAll) hits = hits.slice(0, 8);
      var exact = items().some(function (it) { return it.label.toLowerCase() === raw.toLowerCase(); });
      ul.innerHTML = '';
      hits.forEach(function (it, i) {
        var li = document.createElement('li');
        li.innerHTML = '<button type="button" data-i="' + i + '"><span class="t">' + esc(it.label) + '</span></button>';
        li.firstChild.addEventListener('mousedown', function (e) { e.preventDefault(); pick(it); hide(); });
        ul.appendChild(li);
      });
      if (add && raw && !exact) {
        var li = document.createElement('li');
        li.innerHTML = '<button type="button" class="add">+ Add &ldquo;' + esc(raw) + '&rdquo; as new</button>';
        li.firstChild.addEventListener('mousedown', function (e) { e.preventDefault(); add(raw); hide(); });
        ul.appendChild(li);
      }
      ul.classList.toggle('hidden', !ul.children.length);
    }
    input.addEventListener('input', function () { render(); });
    if (showAll) {
      input.classList.add('pick-all');
      input.addEventListener('focus', function () { render(true); });
      input.addEventListener('click', function () { render(true); });
    }
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') hide();
      if (e.key === 'Enter' && !ul.classList.contains('hidden')) {
        var b = ul.querySelector('button'); if (b) { e.preventDefault(); b.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true })); }
      }
    });
    input.addEventListener('blur', function () { setTimeout(hide, 120); });
  }

  /* L/C type: suggestions while typing, free text allowed */
  var type = document.getElementById('id_lc_type');
  if (type) {
    var types = data('type-names').map(function (t) { return { label: t }; });
    typeahead(type, function () { return types; }, function (it) { type.value = it.label; }, null, true);
  }

  /* Product name: suggestions from the products already in stock; a new name is fine too (it is created on closing) */
  var product = document.getElementById('id_product_name');
  if (product) {
    var products = data('product-names').map(function (t) { return { label: t }; });
    typeahead(product, function () { return products; }, function (it) { product.value = it.label; }, null, true);
  }

  /* Charge on an L/C: pick from the list of charge names, or add a new name on the spot */
  var search = document.getElementById('chargeSearch'), hidden = document.getElementById('chargeId');
  if (search && hidden) {
    var charges = data('charge-names').map(function (c) { return { label: c.name, id: c.id }; });
    var form = search.closest('form'), csrf = (form.querySelector('[name=csrfmiddlewaretoken]') || {}).value || '';
    var err = document.getElementById('chargeErr');
    function choose(it) { search.value = it.label; hidden.value = it.id; search.classList.add('picked'); }
    typeahead(search, function () { return charges; }, choose, function (name) {
      fetch(search.dataset.url, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'X-Requested-With': 'XMLHttpRequest' },
        body: JSON.stringify({ name: name }) })
        .then(function (r) { return r.json(); })
        .then(function (r) {
          if (r.ok) { var it = { label: r.charge.name, id: r.charge.id }; charges.push(it); choose(it); err.classList.add('hidden'); }
          else { err.textContent = r.error || 'Could not add that charge.'; err.classList.remove('hidden'); }
        })
        .catch(function () { err.textContent = 'No connection. Please try again.'; err.classList.remove('hidden'); });
    }, true);
    search.addEventListener('input', function () { hidden.value = ''; search.classList.remove('picked'); });
    form.addEventListener('submit', function (e) {
      if (!hidden.value) {              // typed an exact name but did not click it: still accept it
        var hit = charges.filter(function (c) { return c.label.toLowerCase() === search.value.trim().toLowerCase(); })[0];
        if (hit) hidden.value = hit.id;
        else { e.preventDefault(); err.textContent = 'Start typing and pick a charge from the list.'; err.classList.remove('hidden'); search.focus(); }
      }
    });
  }
})();
