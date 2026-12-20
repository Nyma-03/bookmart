"""Party ledger: every sale/purchase and every payment of one client or supplier, in date order, with a running
balance, like a bank statement. The closing balance always equals what the app shows as owed."""
from decimal import Decimal

from sales.models import Invoice, Payment
from suppliers.models import Purchase, SupplierPayment

ZERO = Decimal("0")


def _names(items, limit=3):
    parts = [f"{i.book.title} x{i.quantity}" for i in items[:limit]]
    if len(items) > limit:
        parts.append(f"+{len(items) - limit} more")
    return ", ".join(parts)


def _build(events, start, end):
    """events: dicts with date, order, pk, debit, credit, ref, text, kind, link (a (url name, pk) pair)."""
    events.sort(key=lambda e: (e["date"], e["order"], e["pk"]))
    balance = ZERO
    rows, debit_total, credit_total = [], ZERO, ZERO
    opening = ZERO
    for e in events:
        if start and e["date"] < start:
            opening += e["debit"] - e["credit"]
    balance = opening
    for e in events:
        if (start and e["date"] < start) or (end and e["date"] > end):
            continue
        balance += e["debit"] - e["credit"]
        debit_total += e["debit"]
        credit_total += e["credit"]
        rows.append(dict(e, balance=balance))
    dates = [e["date"] for e in events]
    return {"opening": opening, "rows": rows, "debit_total": debit_total, "credit_total": credit_total,
            "closing": balance, "first_date": min(dates) if dates else None, "last_date": max(dates) if dates else None,
            "has_opening_row": bool(start)}


def client_ledger(client, start=None, end=None):
    events = []
    invoices = (Invoice.objects.filter(company=client.company, client=client, status=Invoice.CONFIRMED)
                .prefetch_related("items__book"))
    for inv in invoices:
        kind = "Cash sale" if inv.payment_type == Invoice.CASH else "Credit sale"
        events.append({"date": inv.date, "order": 0, "pk": inv.pk, "debit": inv.total, "credit": ZERO, "ref": inv.number,
                       "text": f"{kind}: {_names(list(inv.items.all()))}", "link": ("invoice_detail", inv.pk)})
    for p in Payment.objects.filter(company=client.company, client=client):
        refund = p.amount < 0
        label = "Refund given" if refund else "Payment received"
        events.append({"date": p.date, "order": 1, "pk": p.pk, "debit": ZERO, "credit": p.amount, "ref": p.receipt_no,
                       "text": f"{label} ({p.get_method_display()}){' - ' + p.note if p.note else ''}",
                       "link": ("payment_detail", p.pk)})
    return _build(events, start, end)


def supplier_ledger(supplier, start=None, end=None):
    events = []
    purchases = (Purchase.objects.filter(company=supplier.company, supplier=supplier, status=Purchase.CONFIRMED)
                 .prefetch_related("items__book"))
    for p in purchases:
        events.append({"date": p.date, "order": 0, "pk": p.pk, "debit": p.total, "credit": ZERO, "ref": p.number,
                       "text": f"Purchase: {_names(list(p.items.all()))}", "link": ("purchase_detail", p.pk)})
    for p in SupplierPayment.objects.filter(company=supplier.company, supplier=supplier):
        refund = p.amount < 0
        label = "Refund received" if refund else "Payment made"
        events.append({"date": p.date, "order": 1, "pk": p.pk, "debit": ZERO, "credit": p.amount, "ref": p.voucher_no,
                       "text": f"{label} ({p.get_method_display()}){' - ' + p.note if p.note else ''}", "link": None})
    return _build(events, start, end)
