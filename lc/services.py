from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from inventory.models import Book, StockMovement
from inventory.services import change_stock

from .models import DEFAULT_CHARGES, ChargeType, LCSetup, LetterOfCredit

CENT = Decimal("0.01")


def seed_default_charge_types(company):
    """Load the standard charge names once per company. Deleting them later never brings them back."""
    setup, _ = LCSetup.objects.get_or_create(company=company)
    if setup.defaults_loaded:
        return
    if not ChargeType.objects.filter(company=company).exists():
        ChargeType.objects.bulk_create([ChargeType(company=company, kind=k, name=n) for k, n in DEFAULT_CHARGES],
                                       ignore_conflicts=True)
    setup.defaults_loaded = True
    setup.save(update_fields=["defaults_loaded"])


@transaction.atomic
def close_lc(lc, user):
    """Closing an L/C is what puts its goods into stock, ready to sell.
    Cost price = what was typed for the item, else the whole L/C cost shared over the quantity.
    Selling price = what was typed, else the same as the cost. Stock keeps its average cost."""
    lc = LetterOfCredit.objects.select_for_update().get(pk=lc.pk)
    if lc.is_closed:
        raise ValidationError("This L/C is already closed.")
    items = list(lc.items.select_related("lc"))
    ref = f"L/C {lc.display_id} closed"
    for it in items:
        cost, sell = it.unit_cost, it.unit_sell
        book = Book.objects.select_for_update().filter(company=lc.company, title__iexact=it.product_name).first()
        if book is None:
            book = Book.objects.create(company=lc.company, title=it.product_name, cost_price=cost, sell_price=sell,
                                       stock=0, is_active=True)
        stock_before, cost_before = book.stock, book.cost_price
        change_stock(book.pk, it.quantity, StockMovement.PURCHASE, ref, user)
        value = stock_before * cost_before + it.quantity * cost
        Book.objects.filter(pk=book.pk).update(
            cost_price=(value / (stock_before + it.quantity)).quantize(CENT), sell_price=sell, is_active=True)
        it.book, it.stocked_cost = book, cost
        it.save(update_fields=["book", "stocked_cost"])
    lc.status, lc.closed_at, lc.closed_by = LetterOfCredit.CLOSED, timezone.now(), user
    lc.save()
    return lc, len(items)


@transaction.atomic
def reopen_lc(lc, user):
    """Undo a closing: the goods leave stock again. Refused when some of them were already sold."""
    lc = LetterOfCredit.objects.select_for_update().get(pk=lc.pk)
    if not lc.is_closed:
        raise ValidationError("This L/C is not closed.")
    ref = f"L/C {lc.display_id} reopened"
    for it in lc.items.select_related("book"):
        if it.book_id is None:
            continue
        book = Book.objects.select_for_update().get(pk=it.book_id)
        try:
            change_stock(book.pk, -it.quantity, StockMovement.PURCHASE, ref, user)
        except ValidationError:
            raise ValidationError(f"Can't reopen: only {book.stock} of '{book.title}' are left in stock, so some of "
                                  f"the {it.quantity} from this L/C were already sold.")
        remaining = book.stock - it.quantity
        if remaining > 0:
            value = max(book.stock * book.cost_price - it.quantity * (it.stocked_cost or 0), Decimal("0"))
            Book.objects.filter(pk=book.pk).update(cost_price=(value / remaining).quantize(CENT))
        it.book, it.stocked_cost = None, None
        it.save(update_fields=["book", "stocked_cost"])
    lc.status, lc.closed_at, lc.closed_by = LetterOfCredit.ACTIVE, None, None
    lc.save()
    return lc
