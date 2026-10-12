import json
from decimal import Decimal, InvalidOperation

from inventory.models import Book


def dec(value, default=None):
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_lines(post, company):
    """Reads book[] / qty[] / price[] from a bill form -> ([(Book, qty, price)], [errors], [raw rows to redisplay])."""
    ids, qtys, prices = post.getlist("book"), post.getlist("qty"), post.getlist("price")
    books = {str(b.pk): b for b in Book.objects.filter(company=company, pk__in=[i for i in ids if i.isdigit()])}
    lines, errors, raw = [], [], []
    for i, bid in enumerate(ids):
        if not bid:
            continue
        book = books.get(bid)
        q = dec(qtys[i] if i < len(qtys) else "")
        p = dec(prices[i] if i < len(prices) else "")
        raw.append({"book": bid, "qty": qtys[i] if i < len(qtys) else "", "price": prices[i] if i < len(prices) else ""})
        if book is None:
            errors.append("One of the books no longer exists.")
        elif q is None or q != q.to_integral_value() or q <= 0:
            errors.append(f"Quantity for '{book.title}' must be a whole number above zero.")
        elif p is None or p < 0:
            errors.append(f"Price for '{book.title}' is not valid.")
        else:
            lines.append((book, int(q), p))
    if not raw:
        errors.append("Add at least one book to the bill.")
    return lines, errors, raw


def js(obj):
    """JSON that is safe to drop inside a <script type="application/json"> tag."""
    return json.dumps(obj).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
