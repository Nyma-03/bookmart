import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.db import transaction
from django.db.models import ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import staff_required
from accounts.models import Profile, get_role

from .forms import BookForm
from .models import Book, StockMovement
from .services import change_stock


@staff_required
def stock_list(request):
    can_see_cost = get_role(request.user) == Profile.ADMIN
    books = Book.objects.filter(company=request.company)
    q = request.GET.get("q", "").strip()
    if q:
        books = books.filter(Q(title__icontains=q) | Q(author__icontains=q))
    if request.GET.get("low"):
        books = books.filter(stock__lte=F("low_stock_level"))
    value = ExpressionWrapper(F("cost_price") * F("stock"), output_field=DecimalField())
    totals = books.aggregate(qty=Sum("stock"), value=Sum(value))
    return render(request, "inventory/stock_list.html", {
        "books": books, "q": q, "low": request.GET.get("low"), "can_see_cost": can_see_cost,
        "total_qty": totals["qty"] or 0, "total_value": totals["value"] or 0,
    })


@staff_required
def add_book(request):
    can_see_cost = get_role(request.user) == Profile.ADMIN
    form = BookForm(request.POST or None, company=request.company, can_see_cost=can_see_cost)
    if request.method == "POST" and form.is_valid():
        book = form.save(commit=False)
        book.company = request.company
        qty = book.stock
        book.stock = 0
        book.save()
        if qty:
            change_stock(book.pk, qty, StockMovement.OPENING, "Opening stock", request.user)
        messages.success(request, f"'{book.title}' added with {qty} in stock.")
        return redirect("stock_list")
    return render(request, "inventory/book_form.html", {"form": form, "title": "Add new " + request.company.item_singular.lower()})


@staff_required
@require_POST
def book_quick_add(request):
    """Add a product from the bill screen without leaving it. Returns JSON."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = {}
    purchase_mode = data.get("mode") == "purchase"   # on a purchase the stock arrives when the purchase is confirmed
    can_see_cost = purchase_mode or get_role(request.user) == Profile.ADMIN   # whoever records a purchase enters its cost
    data = {k: str(data.get(k, "") or "").strip() for k in ("title", "author", "sell_price", "cost_price", "stock")}
    if purchase_mode:
        data["stock"] = "0"
    data["low_stock_level"], data["is_active"] = "10", "on"
    for k in ("sell_price", "cost_price", "stock"):
        data[k] = data[k] or "0"
    form = BookForm(data, company=request.company, can_see_cost=can_see_cost)
    if not form.is_valid():
        field, errs = next(iter(form.errors.items()))
        label = form.fields[field].label or field
        return JsonResponse({"ok": False, "error": f"{label}: {errs[0]}"})
    book = form.save(commit=False)
    book.company = request.company
    qty = book.stock
    book.stock = 0
    book.save()
    if qty:
        book = change_stock(book.pk, qty, StockMovement.OPENING, "Opening stock", request.user)
    book.refresh_from_db()  # prices exactly as stored, e.g. 9.00
    return JsonResponse({"ok": True, "book": {"id": book.pk, "title": book.title, "author": book.author,
                                               "price": str(book.cost_price if purchase_mode else book.sell_price),
                                               "stock": book.stock}})


@staff_required
def edit_book(request, pk):
    book = get_object_or_404(Book, pk=pk, company=request.company)
    can_see_cost = get_role(request.user) == Profile.ADMIN
    old_stock = book.stock
    form = BookForm(request.POST or None, instance=book, company=request.company, can_see_cost=can_see_cost)
    if request.method == "POST" and form.is_valid():
        new_stock = form.cleaned_data["stock"]
        book = form.save(commit=False)
        book.stock = old_stock  # stock changes go through the movement log
        book.save()
        if new_stock != old_stock:
            change_stock(book.pk, new_stock - old_stock, StockMovement.ADJUST, "Edited by hand", request.user)
        messages.success(request, f"'{book.title}' updated.")
        return redirect("stock_list")
    return render(request, "inventory/book_form.html", {"form": form, "title": f"Edit {book.title}", "book": book,
                                                       "movements": book.movements.all()[:15]})


@staff_required
@require_POST
def stock_bulk_save(request):
    """Save quantity / selling price (and cost price for the owner) edited straight in the stock table."""
    admin = get_role(request.user) == Profile.ADMIN
    changed, problems = 0, []
    for book in Book.objects.filter(company=request.company):
        i = book.pk
        try:
            qty = request.POST.get(f"stock_{i}")
            sell = request.POST.get(f"sell_{i}")
            cost = request.POST.get(f"cost_{i}") if admin else None
            new_qty = book.stock if qty in (None, "") else int(qty)
            new_sell = book.sell_price if sell in (None, "") else Decimal(sell)
            new_cost = book.cost_price if cost in (None, "") else Decimal(cost)
            if new_qty < 0 or new_sell < 0 or new_cost < 0:
                raise ValueError
        except (ValueError, InvalidOperation):
            problems.append(book.title)
            continue
        if new_sell != book.sell_price or new_cost != book.cost_price:
            Book.objects.filter(pk=i).update(sell_price=new_sell, cost_price=new_cost)
            changed += 1
        if new_qty != book.stock:
            change_stock(i, new_qty - book.stock, StockMovement.ADJUST, "Edited in stock list", request.user)
            changed += 1
    if problems:
        messages.error(request, "Not saved (check the numbers): " + ", ".join(problems))
    if changed:
        messages.success(request, f"Saved {changed} change{'s' if changed != 1 else ''}.")
    elif not problems:
        messages.success(request, "Nothing was changed.")
    return redirect(request.META.get("HTTP_REFERER") or "stock_list")


@staff_required
@require_POST
def delete_book(request, pk):
    """Remove a product that was never used. Anything with sales, purchases or an L/C behind it is kept for the records."""
    from lc.models import LCItem
    book = get_object_or_404(Book, pk=pk, company=request.company)
    title = book.title
    blocked = (f"'{title}' has been used on a bill, a purchase or an L/C, so it can't be deleted. "
               "Open More and untick Active to hide it from billing instead.")
    if LCItem.objects.filter(book=book).exists():
        messages.error(request, blocked)
        return redirect("stock_list")
    try:
        with transaction.atomic():
            book.delete()                                   # its stock history goes with it
    except ProtectedError:
        messages.error(request, blocked)
    else:
        messages.success(request, f"'{title}' deleted.")
    return redirect("stock_list")
