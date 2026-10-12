from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum

from bookmart.money import allocate
from inventory.models import Book, StockMovement
from inventory.services import change_stock

from .models import Purchase, PurchaseItem, SupplierPayment, SupplierPaymentAllocation


def supplier_balance(supplier):
    agg = supplier.purchases.filter(status=Purchase.CONFIRMED).aggregate(t=Sum("total"), p=Sum("paid"))
    return (agg["t"] or Decimal("0")) - (agg["p"] or Decimal("0"))


def replace_items(purchase, lines):
    """lines = [(book, qty, unit_cost)]"""
    if purchase.status != Purchase.DRAFT:
        raise ValidationError("Only draft purchases can be changed.")
    purchase.items.all().delete()
    PurchaseItem.objects.bulk_create(
        [PurchaseItem(purchase=purchase, book=b, quantity=q, unit_cost=c) for b, q, c in lines])
    purchase.total = sum((q * c for _, q, c in lines), Decimal("0"))
    purchase.save()


@transaction.atomic
def confirm_purchase(purchase, paid, method, user):
    """Draft -> Confirmed: stock goes up, the book's cost price becomes the weighted average, unpaid part is payable."""
    purchase = Purchase.objects.select_for_update().get(pk=purchase.pk)
    if purchase.status != Purchase.DRAFT:
        raise ValidationError("This purchase is already confirmed.")
    items = list(purchase.items.select_related("book"))
    if not items:
        raise ValidationError("Add at least one book before confirming.")
    paid = Decimal(paid or 0)
    if paid < 0 or paid > purchase.total:
        raise ValidationError("Amount paid must be between 0 and the purchase total.")

    for item in items:
        book = Book.objects.select_for_update().get(pk=item.book_id)
        old_qty, old_cost = book.stock, book.cost_price
        new_qty = old_qty + item.quantity
        avg = ((old_qty * old_cost) + (item.quantity * item.unit_cost)) / new_qty
        change_stock(book.pk, item.quantity, StockMovement.PURCHASE, purchase.number, user)
        Book.objects.filter(pk=book.pk).update(cost_price=avg.quantize(Decimal("0.01")))

    purchase.status = Purchase.CONFIRMED
    purchase.paid = Decimal("0")
    purchase.save()
    if paid > 0:
        before = supplier_balance(purchase.supplier)  # includes this purchase, before the payment
        purchase.paid = paid
        purchase.save(update_fields=["paid"])
        pay = SupplierPayment.objects.create(company=purchase.company, supplier=purchase.supplier, amount=paid, date=purchase.date,
                                             method=method, note=f"Paid at purchase {purchase.number}",
                                             created_by=user, balance_before=before, balance_after=before - paid)
        SupplierPaymentAllocation.objects.create(payment=pay, purchase=purchase, amount=paid)
    return purchase


@transaction.atomic
def pay_supplier(supplier, amount, date, method, note, user, purchase=None):
    amount = Decimal(amount)
    if amount <= 0:
        raise ValidationError("Enter an amount greater than zero.")
    qs = (Purchase.objects.select_for_update()
          .filter(supplier=supplier, status=Purchase.CONFIRMED, paid__lt=F("total")).order_by("date", "id"))
    if purchase is not None:
        qs = qs.filter(pk=purchase.pk)
    try:
        parts = allocate(list(qs), amount)
    except ValueError:
        raise ValidationError("That is more than what is owed.")
    if not parts:
        raise ValidationError("Nothing is owed to this supplier.")
    before = supplier_balance(supplier)
    pay = SupplierPayment.objects.create(company=supplier.company, supplier=supplier, amount=amount, date=date, method=method, note=note,
                                         created_by=user, balance_before=before, balance_after=before - amount)
    for p, part in parts:
        SupplierPaymentAllocation.objects.create(payment=pay, purchase=p, amount=part)
        p.paid += part
        p.save(update_fields=["paid"])
    return pay
