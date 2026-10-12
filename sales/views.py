from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import staff_required
from bookmart.lines import dec, parse_lines, js
from clients.models import Client
from dashboard.utils import Period
from inventory.models import Book

from .models import Invoice, Payment
from .services import confirm_invoice, replace_items


@staff_required
def sales_list(request):
    period = Period(request, default="30")
    invoices = period.filter(Invoice.objects.filter(company=request.company).select_related("client"))
    f = {k: request.GET.get(k, "") for k in ("q", "client", "status", "type", "pay")}
    if f["q"]:
        invoices = invoices.filter(Q(number__icontains=f["q"]) | Q(client__name__icontains=f["q"]))
    if f["client"].isdigit():
        invoices = invoices.filter(client_id=f["client"])
    if f["status"] in ("draft", "confirmed"):
        invoices = invoices.filter(status=f["status"])
    if f["type"] in ("cash", "credit"):
        invoices = invoices.filter(payment_type=f["type"])
    invoices = list(invoices)
    if f["pay"] in ("paid", "partial", "unpaid"):
        invoices = [i for i in invoices if i.payment_status.lower() == f["pay"]]
    confirmed = [i for i in invoices if i.status == Invoice.CONFIRMED]
    totals = {
        "count": len(confirmed),
        "total": sum((i.total for i in confirmed), Decimal("0")),
        "paid": sum((i.paid for i in confirmed), Decimal("0")),
    }
    totals["due"] = totals["total"] - totals["paid"]
    return render(request, "sales/sales_list.html", {
        "invoices": invoices, "period": period, "f": f, "totals": totals,
        "clients": Client.objects.filter(company=request.company),
    })


def _book_payload(company):
    return js([{"id": b.pk, "title": b.title, "author": b.author, "price": str(b.sell_price),
                "stock": b.stock} for b in Book.objects.filter(company=company, is_active=True)])


def _invoice_form(request, invoice=None):
    editing = invoice is not None
    errors, raw = [], None
    if request.method == "POST":
        action = request.POST.get("action", "draft")
        client = Client.objects.filter(company=request.company, pk=request.POST.get("client") or 0).first()
        lines, errors, raw = parse_lines(request.POST, request.company)
        if client is None:
            errors.append("Choose a client for this bill.")
        discount = dec(request.POST.get("discount") or "0", None)
        if discount is None or discount < 0:
            errors.append("Discount is not valid.")
            discount = Decimal("0")
        paid = dec(request.POST.get("paid") or "0", Decimal("0"))
        date = request.POST.get("date") or timezone.localdate()
        ptype = request.POST.get("payment_type") if request.POST.get("payment_type") in ("cash", "credit") else "cash"
        if not errors:
            try:
                with transaction.atomic():
                    inv = invoice or Invoice(company=request.company, created_by=request.user)
                    inv.client, inv.date, inv.payment_type = client, date, ptype
                    inv.note = request.POST.get("note", "")[:200]
                    inv.save()
                    replace_items(inv, lines, discount)
                    if action == "confirm":
                        confirm_invoice(inv, paid, request.POST.get("method", "cash"), request.user)
            except ValidationError as e:
                errors = e.messages
            else:
                if action == "confirm":
                    messages.success(request, f"Sale confirmed - {inv.number}. Stock updated.")
                else:
                    messages.success(request, f"Draft {inv.number} saved. Nothing has changed in stock yet.")
                return redirect("invoice_detail", pk=inv.pk)
        for e in errors:
            messages.error(request, e)
        post = request.POST
        state = {"client": post.get("client", ""), "date": post.get("date", ""), "payment_type": ptype,
                 "discount": post.get("discount", "0"), "paid": post.get("paid", "0"),
                 "note": post.get("note", ""), "lines": raw}
    elif editing:
        state = {"client": invoice.client_id, "date": invoice.date.isoformat(), "payment_type": invoice.payment_type,
                 "discount": str(invoice.discount), "paid": "0", "note": invoice.note,
                 "lines": [{"book": i.book_id, "qty": i.quantity, "price": str(i.unit_price)} for i in invoice.items.all()]}
    else:
        state = {"client": request.GET.get("client", ""), "date": timezone.localdate().isoformat(),
                 "payment_type": "cash", "discount": "0", "paid": "0", "note": "", "lines": []}
    return render(request, "sales/invoice_form.html", {
        "invoice": invoice, "clients": Client.objects.filter(company=request.company), "books_json": _book_payload(request.company),
        "state_json": js(state), "state": state, "methods": Payment.METHODS,
    })


@staff_required
def create_sale(request):
    return _invoice_form(request)


@staff_required
def edit_invoice(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, company=request.company)
    if invoice.status != Invoice.DRAFT:
        messages.error(request, "A confirmed bill can't be edited. Use the client's payment page for money received.")
        return redirect("invoice_detail", pk=pk)
    return _invoice_form(request, invoice)


@staff_required
def invoice_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk, company=request.company)
    return render(request, "sales/invoice_detail.html", {
        "invoice": invoice, "methods": Payment.METHODS,
        "allocations": invoice.allocations.select_related("payment"),
    })


@staff_required
@require_POST
def confirm_draft(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, company=request.company)
    try:
        confirm_invoice(invoice, dec(request.POST.get("paid") or "0", Decimal("0")),
                        request.POST.get("method", "cash"), request.user)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        messages.success(request, f"Sale confirmed - {invoice.number}. Stock updated.")
    return redirect("invoice_detail", pk=pk)


@staff_required
@require_POST
def delete_draft(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, company=request.company, status=Invoice.DRAFT)
    invoice.delete()
    messages.success(request, "Draft deleted.")
    return redirect("sales_list")


@staff_required
def payment_list(request):
    period = Period(request, default="30")
    payments = period.filter(Payment.objects.filter(company=request.company).select_related("client"))
    cid = request.GET.get("client", "")
    if cid.isdigit():
        payments = payments.filter(client_id=cid)
    total = payments.aggregate(s=Sum("amount"))["s"] or 0
    return render(request, "sales/payment_list.html", {
        "payments": payments, "period": period, "total": total, "clients": Client.objects.filter(company=request.company), "cid": cid,
    })


@staff_required
def payment_detail(request, pk):
    payment = get_object_or_404(Payment.objects.select_related("client"), pk=pk, company=request.company)
    return render(request, "sales/payment_detail.html", {
        "payment": payment, "allocations": payment.allocations.select_related("invoice"),
    })
