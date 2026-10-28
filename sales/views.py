import logging
import smtplib
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import admin_only, staff_required
from bookmart.lines import dec, parse_lines, js
from accounts.models import Profile, get_role
from clients.models import Client
from dashboard.utils import Period
from inventory.models import Book

from .models import Invoice, Payment
from .messaging import bill_subject, build_bill_message, email_link, message_links, send_bill_email
from .services import cancel_invoice, confirm_invoice, edit_confirmed_invoice, replace_items

logger = logging.getLogger(__name__)


@staff_required
def sales_list(request):
    period = Period(request, default="30")
    invoices = period.filter(Invoice.objects.filter(company=request.company).select_related("client"))
    f = {k: request.GET.get(k, "") for k in ("q", "client", "status", "type", "pay")}
    if f["q"]:
        invoices = invoices.filter(Q(number__icontains=f["q"]) | Q(client__name__icontains=f["q"]) | Q(client__phone__icontains=f["q"]))
    if f["client"].isdigit():
        invoices = invoices.filter(client_id=f["client"])
    if f["status"] in ("draft", "confirmed", "cancelled"):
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


def _client_payload(company):
    return js([{"id": c.pk, "name": c.name, "phone": c.phone, "email": c.email}
               for c in Client.objects.filter(company=company)])


def _invoice_form(request, invoice=None):
    editing = invoice is not None
    live = editing and invoice.status == Invoice.CONFIRMED  # editing a bill that is already confirmed
    errors, raw = [], None
    if request.method == "POST":
        action = request.POST.get("action", "draft")
        if live:
            action = "save_live"
        client = invoice.client if live else Client.objects.filter(
            company=request.company, pk=request.POST.get("client") or 0).first()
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
        if not errors and live:
            try:
                inv = edit_confirmed_invoice(
                    invoice, date, lines, discount, request.POST.get("note", "")[:200], request.user,
                    extra_paid=dec(request.POST.get("paid") or "0", Decimal("0")),
                    method=request.POST.get("method", "cash"), refund_method=request.POST.get("refund_method", "cash"))
            except ValidationError as e:
                errors = e.messages
            else:
                messages.success(request, f"Bill {inv.number} updated. Stock and balances were adjusted.")
                return redirect("invoice_detail", pk=inv.pk)
        elif not errors:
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
        state = {"client": invoice.client_id if live else post.get("client", ""), "date": post.get("date", ""),
                 "payment_type": invoice.payment_type if live else ptype,
                 "discount": post.get("discount", "0"), "paid": post.get("paid", "0"),
                 "note": post.get("note", ""), "lines": raw}
        if live:
            state["already_paid"] = str(invoice.paid)
    elif editing:
        state = {"client": invoice.client_id, "date": invoice.date.isoformat(), "payment_type": invoice.payment_type,
                 "discount": str(invoice.discount), "paid": "0", "note": invoice.note,
                 "lines": [{"book": i.book_id, "qty": i.quantity, "price": str(i.unit_price)} for i in invoice.items.all()]}
        if live:
            state["already_paid"] = str(invoice.paid)
    else:
        state = {"client": request.GET.get("client", ""), "date": timezone.localdate().isoformat(),
                 "payment_type": "cash", "discount": "0", "paid": "0", "note": "", "lines": []}
    if live:  # what this bill already took from stock is available to it again
        state["orig"] = {str(i.book_id): i.quantity for i in invoice.items.all()}
    return render(request, "sales/invoice_form.html", {
        "invoice": invoice, "live": live, "clients": Client.objects.filter(company=request.company),
        "clients_json": _client_payload(request.company), "books_json": _book_payload(request.company),
        "state_json": js(state), "state": state, "methods": Payment.METHODS,
        "can_see_cost": get_role(request.user) == Profile.ADMIN,
    })


@staff_required
def create_sale(request):
    return _invoice_form(request)


@staff_required
def edit_invoice(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, company=request.company)
    if invoice.status == Invoice.CANCELLED:
        messages.error(request, "This bill was deleted, so it can't be edited.")
        return redirect("invoice_detail", pk=pk)
    return _invoice_form(request, invoice)


@staff_required
def invoice_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("client"), pk=pk, company=request.company)
    ctx = {
        "invoice": invoice, "methods": Payment.METHODS,
        "allocations": invoice.allocations.select_related("payment"),
        "is_owner": get_role(request.user) == Profile.ADMIN,
    }
    if invoice.status == Invoice.CONFIRMED:
        text = build_bill_message(invoice)
        wa, sms = message_links(invoice.client.phone, text)
        subject = bill_subject(invoice)
        ctx.update(bill_message=text, wa_link=wa, sms_link=sms, email_subject=subject,
                   mail_link=email_link(invoice.client.email, subject, text),
                   email_enabled=settings.EMAIL_ENABLED and bool(invoice.client.email))
    return render(request, "sales/invoice_detail.html", ctx)


@staff_required
@require_POST
def invoice_email(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("client", "company"), pk=pk, company=request.company)
    to = invoice.client.email
    if invoice.status != Invoice.CONFIRMED:
        messages.error(request, "Only a confirmed bill can be emailed.")
    elif not settings.EMAIL_ENABLED:
        messages.error(request, "Automatic email isn't set up yet. Use the email-app button instead.")
    elif not to:
        messages.error(request, f"{invoice.client.name} has no email address. Add one on the client page.")
    else:
        body = (request.POST.get("body") or "").strip()[:3000] or build_bill_message(invoice)
        try:
            send_bill_email(invoice, body)
        except (OSError, smtplib.SMTPException):
            logger.exception("Could not email bill %s", invoice.pk)
            messages.error(request, "The email could not be sent right now. Please try again, or use the email-app button.")
        else:
            messages.success(request, f"Bill {invoice.number} emailed to {to}.")
    return redirect("invoice_detail", pk=pk)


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


@admin_only
@require_POST
def delete_invoice(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, company=request.company)
    try:
        inv, refunded = cancel_invoice(invoice, request.user, request.POST.get("refund_method", "cash"))
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        extra = f" Refund of {refunded:,.2f} recorded." if refunded > 0 else ""
        messages.success(request, f"Bill {inv.number} deleted. Items are back in stock.{extra}")
    return redirect("invoice_detail", pk=pk)


@staff_required
def invoice_receipt(request, pk):
    """Narrow receipt for thermal printers (58 mm or 80 mm roll)."""
    invoice = get_object_or_404(Invoice.objects.select_related("client", "company"), pk=pk, company=request.company)
    if invoice.status == Invoice.DRAFT:
        messages.error(request, "Confirm the bill before printing a receipt.")
        return redirect("invoice_detail", pk=pk)
    width = 58 if request.GET.get("w") == "58" else 80
    return render(request, "sales/receipt_thermal.html", {
        "invoice": invoice, "items": invoice.items.select_related("book"), "width": width,
        "auto": request.GET.get("auto") == "1",
    })
