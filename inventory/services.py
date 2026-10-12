from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Book, StockMovement


@transaction.atomic
def change_stock(book_id, delta, reason, reference="", user=None):
    """The ONE place where stock changes. Locks the row, refuses to go below zero, logs the movement."""
    book = Book.objects.select_for_update().get(pk=book_id)
    new_qty = book.stock + delta
    if new_qty < 0:
        raise ValidationError(f"Not enough stock for '{book.title}' (have {book.stock}, need {-delta}).")
    book.stock = new_qty
    book.save(update_fields=["stock"])
    if delta:
        StockMovement.objects.create(book=book, change=delta, balance_after=new_qty,
                                     reason=reason, reference=reference, created_by=user)
    return book
