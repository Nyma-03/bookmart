from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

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


def _refund_supplier(purchase, amount, method, user, note):
    """Money coming back from a supplier: a negative payment + negative allocation, so totals stay true."""
    before = supplier_balance(purchase.supplier)
    pay = SupplierPayment.objects.create(company=purchase.company, supplier=purchase.supplier, amount=-amount,
                                         date=timezone.localdate(), method=method, note=note, created_by=user,
                                         balance_before=before, balance_after=before)
    SupplierPaymentAllocation.objects.create(payment=pay, purchase=purchase, amount=-amount)
    purchase.paid -= amount
    purchase.save(update_fields=["paid"])
    pay.balance_after = supplier_balance(purchase.supplier)
    pay.save(update_fields=["balance_after"])
    return pay


def _adjust_stock_and_cost(purchase, old_lines, new_lines, user, ref):
    """Move stock by the difference between old and new received quantities, and correct each book's
    average cost price by the difference in purchase value. old/new lines = [(book_id, qty, unit_cost)].
    The cost correction is an approximation (it assumes the average applies to the stock now on hand)."""
    def totals(lines):
        q, v = {}, {}
        for book_id, qty, cost in lines:
            q[book_id] = q.get(book_id, 0) + qty
            v[book_id] = v.get(book_id, Decimal("0")) + qty * cost
        return q, v
    oq, ov = totals(old_lines)
    nq, nv = totals(new_lines)
    for book_id in sorted(set(oq) | set(nq)):
        delta = nq.get(book_id, 0) - oq.get(book_id, 0)
        book = Book.objects.select_for_update().get(pk=book_id)
        value_now = book.stock * book.cost_price
        new_stock = book.stock + delta
        try:
            if delta:
                change_stock(book_id, delta, StockMovement.PURCHASE, ref, user)
        except ValidationError:
            raise ValidationError(
                f"Can't reduce '{book.title}' by {-delta}: only {book.stock} are in stock now, "
                f"so some of what this purchase brought in has already been sold.")
        if new_stock > 0:
            value = max(value_now - ov.get(book_id, Decimal("0")) + nv.get(book_id, Decimal("0")), Decimal("0"))
            Book.objects.filter(pk=book_id).update(cost_price=(value / new_stock).quantize(Decimal("0.01")))


@transaction.atomic
def edit_confirmed_purchase(purchase, date, lines, note, user, extra_paid=Decimal("0"), method="cash",
                            refund_method="cash"):
    """Change an already-confirmed purchase. lines = [(book, qty, unit_cost)]. Stock and cost prices follow,
    the payable is recalculated, money paid in excess comes back as a refund, extra money paid now is recorded."""
    purchase = Purchase.objects.select_for_update().select_related("supplier", "company").get(pk=purchase.pk)
    if purchase.status != Purchase.CONFIRMED:
        raise ValidationError("Only a confirmed purchase can be edited here.")
    if not lines:
        raise ValidationError("A purchase needs at least one item. To remove the whole purchase, delete it instead.")
    extra_paid = Decimal(extra_paid or 0)
    if extra_paid < 0:
        raise ValidationError("Payment can't be negative.")
    old = [(i.book_id, i.quantity, i.unit_cost) for i in purchase.items.all()]
    new = [(b.pk, q, c) for b, q, c in lines]
    _adjust_stock_and_cost(purchase, old, new, user, f"{purchase.number} (edited)")

    purchase.items.all().delete()
    PurchaseItem.objects.bulk_create([PurchaseItem(purchase=purchase, book=b, quantity=q, unit_cost=c) for b, q, c in lines])
    purchase.date, purchase.note = date, note
    purchase.total = sum((q * c for _, q, c in lines), Decimal("0"))
    purchase.edited_at, purchase.edited_by = timezone.now(), user
    purchase.save()

    if purchase.paid > purchase.total:
        _refund_supplier(purchase, purchase.paid - purchase.total, refund_method, user,
                         f"Refund after editing {purchase.number}")
    if extra_paid > 0:
        if extra_paid > purchase.total - purchase.paid:
            raise ValidationError("That payment is more than what is still owed on this purchase.")
        pay_supplier(purchase.supplier, extra_paid, timezone.localdate(), method,
                     f"Paid when editing {purchase.number}", user, purchase=purchase)
    purchase.refresh_from_db()
    return purchase


@transaction.atomic
def cancel_purchase(purchase, user, refund_method="cash"):
    """'Delete' a confirmed purchase: the received stock comes back out (refused if some was already sold),
    money paid to the supplier is recorded as refunded, and the purchase stays on record as Cancelled."""
    purchase = Purchase.objects.select_for_update().select_related("supplier", "company").get(pk=purchase.pk)
    if purchase.status != Purchase.CONFIRMED:
        raise ValidationError("Only a confirmed purchase can be deleted this way.")
    old = [(i.book_id, i.quantity, i.unit_cost) for i in purchase.items.all()]
    _adjust_stock_and_cost(purchase, old, [], user, f"{purchase.number} (deleted)")
    refunded = purchase.paid
    if refunded > 0:
        _refund_supplier(purchase, refunded, refund_method, user, f"Refund - {purchase.number} deleted")
    purchase.status = Purchase.CANCELLED
    purchase.edited_at, purchase.edited_by = timezone.now(), user
    purchase.save()
    last = purchase.allocations.select_related("payment").order_by("-id").first()
    if refunded > 0 and last:
        last.payment.balance_after = supplier_balance(purchase.supplier)
        last.payment.save(update_fields=["balance_after"])
    return purchase, refunded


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
