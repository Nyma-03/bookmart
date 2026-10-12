from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, F, Sum
from django.utils import timezone

from bookmart.money import allocate
from inventory.models import Book, StockMovement
from inventory.services import change_stock

from .models import Invoice, InvoiceItem, Payment, PaymentAllocation

LINE = Sum(F("quantity") * F("unit_price"), output_field=DecimalField())


def client_balance(client):
    inv = client.invoices.filter(status=Invoice.CONFIRMED).aggregate(t=Sum("total"), p=Sum("paid"))
    return (inv["t"] or Decimal("0")) - (inv["p"] or Decimal("0"))


def replace_items(invoice, lines, discount):
    """lines = [(book, qty, unit_price)]. Rewrites a DRAFT invoice's items and total."""
    if invoice.status != Invoice.DRAFT:
        raise ValidationError("Only draft invoices can be changed.")
    invoice.items.all().delete()
    InvoiceItem.objects.bulk_create(
        [InvoiceItem(invoice=invoice, book=b, quantity=q, unit_price=p) for b, q, p in lines])
    subtotal = sum((q * p for _, q, p in lines), Decimal("0"))
    if discount < 0 or discount > subtotal:
        raise ValidationError("Discount can't be negative or more than the bill.")
    invoice.discount = discount
    invoice.total = subtotal - discount
    invoice.save()


@transaction.atomic
def confirm_invoice(invoice, paid, method, user):
    """Draft -> Confirmed: reduces stock, snapshots cost, records the payment, leaves the rest as receivable."""
    invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
    if invoice.status != Invoice.DRAFT:
        raise ValidationError("This invoice is already confirmed.")
    items = list(invoice.items.select_related("book"))
    if not items:
        raise ValidationError("Add at least one book before confirming.")
    if invoice.payment_type == Invoice.CASH:
        paid = invoice.total
    paid = Decimal(paid or 0)
    if paid < 0 or paid > invoice.total:
        raise ValidationError("Amount paid must be between 0 and the bill total.")

    for item in items:
        book = change_stock(item.book_id, -item.quantity, StockMovement.SALE, invoice.number, user)
        item.unit_cost = book.cost_price
        item.save(update_fields=["unit_cost"])

    invoice.status = Invoice.CONFIRMED
    invoice.confirmed_at = timezone.now()
    invoice.paid = Decimal("0")
    invoice.save()

    if paid > 0:
        balance_before = client_balance(invoice.client)  # includes this invoice, before the payment
        invoice.paid = paid
        invoice.save(update_fields=["paid"])
        pay = Payment.objects.create(company=invoice.company, client=invoice.client, amount=paid, date=invoice.date, method=method,
                                     note=f"Paid at sale {invoice.number}", created_by=user,
                                     balance_before=balance_before, balance_after=balance_before - paid)
        PaymentAllocation.objects.create(payment=pay, invoice=invoice, amount=paid)
    return invoice


@transaction.atomic
def receive_payment(client, amount, date, method, note, user, invoice=None):
    """Money coming in later. Goes to `invoice` if given, otherwise to the oldest dues first."""
    amount = Decimal(amount)
    if amount <= 0:
        raise ValidationError("Enter an amount greater than zero.")
    qs = (Invoice.objects.select_for_update()
          .filter(client=client, status=Invoice.CONFIRMED, paid__lt=F("total")).order_by("date", "id"))
    if invoice is not None:
        qs = qs.filter(pk=invoice.pk)
    try:
        parts = allocate(list(qs), amount)
    except ValueError:
        raise ValidationError("That is more than what is due.")
    if not parts:
        raise ValidationError("Nothing is due on this client.")
    balance_before = client_balance(client)
    pay = Payment.objects.create(company=client.company, client=client, amount=amount, date=date, method=method, note=note,
                                 created_by=user, balance_before=balance_before,
                                 balance_after=balance_before - amount)
    for inv, part in parts:
        PaymentAllocation.objects.create(payment=pay, invoice=inv, amount=part)
        inv.paid += part
        inv.save(update_fields=["paid"])
    return pay


def items_summary(invoices):
    """Books bought across the given (confirmed) invoices: title, qty, amount."""
    return (InvoiceItem.objects.filter(invoice__in=invoices)
            .values("book__title").annotate(qty=Sum("quantity"), amount=LINE).order_by("-amount"))


def client_period_summary(client, period):
    invoices = period.filter(client.invoices.filter(status=Invoice.CONFIRMED))
    agg = invoices.aggregate(billed=Sum("total"), paid=Sum("paid"))
    billed, paid = agg["billed"] or Decimal("0"), agg["paid"] or Decimal("0")
    qty = InvoiceItem.objects.filter(invoice__in=invoices).aggregate(q=Sum("quantity"))["q"] or 0
    return {
        "invoices": invoices.order_by("-date", "-id"),
        "billed": billed, "paid": paid, "due": billed - paid, "quantity": qty,
        "books": items_summary(invoices),
        "payments": period.filter(client.payments.all()).prefetch_related("allocations__invoice"),
    }
