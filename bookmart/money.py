from decimal import Decimal

ZERO = Decimal("0.00")


def allocate(documents, amount):
    """Spread `amount` over documents (anything with a .due), oldest first.
    Returns [(document, part)] and leaves nothing unallocated or raises ValueError."""
    left = Decimal(amount)
    parts = []
    for doc in documents:
        if left <= 0:
            break
        part = min(doc.due, left)
        if part > 0:
            parts.append((doc, part))
            left -= part
    if left > 0:
        raise ValueError("Amount is more than the total due.")
    return parts
