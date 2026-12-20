import json
import logging
import re
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import staff_required
from dashboard.ledger import supplier_ledger as build_supplier_ledger
from dashboard.utils import Period
from bookmart.lines import dec, parse_lines, js
from dashboard.utils import Period
from inventory.models import Book

from .forms import SupplierForm
from .models import Purchase, PurchaseItem, Supplier, SupplierPayment
from .services import (cancel_purchase, confirm_purchase, edit_confirmed_purchase, pay_supplier,
                       replace_items, supplier_balance)

METHODS = SupplierPayment.METHODS


@staff_required
def supplier_list(request):
    q = request.GET.get("q", "").strip()
    suppliers = Supplier.objects.filter(company=request.company)
    if q:
        suppliers = suppliers.filter(Q(name__icontains=q) | Q(phone__icontains=q))
    rows = [{"supplier": s, "total": s.total_purchased, "paid": s.total_paid, "due": s.balance} for s in suppliers]
    return render(request, "suppliers/supplier_list.html", {"rows": rows, "q": q})


@staff_required
def supplier_add(request):
    form = SupplierForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        s = form.save(commit=False)
        s.company = request.company
        s.save()
        messages.success(request, f"{s.name} added.")
        nxt = request.GET.get("next", "")
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(f"{nxt}{'&' if '?' in nxt else '?'}supplier={s.pk}")
        return redirect("supplier_detail", pk=s.pk)
    return render(request, "suppliers/supplier_form.html", {"form": form, "title": "Add a supplier"})


@staff_required
def supplier_edit(request, pk):
    s = get_object_or_404(Supplier, pk=pk, company=request.company)
    form = SupplierForm(request.POST or None, instance=s)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Supplier updated.")
        return redirect("supplier_detail", pk=pk)
    return render(request, "suppliers/supplier_form.html", {"form": form, "title": f"Edit {s.name}", "supplier": s})


@staff_required
def supplier_detail(request, pk):
    s = get_object_or_404(Supplier, pk=pk, company=request.company)
    period = Period(request, default="30")
    purchases = period.filter(s.purchases.filter(status=Purchase.CONFIRMED))
    agg = purchases.aggregate(t=Sum("total"), p=Sum("paid"))
    total, paid = agg["t"] or Decimal("0"), agg["p"] or Decimal("0")
    books = (PurchaseItem.objects.filter(purchase__in=purchases).values("book__title")
             .annotate(qty=Sum("quantity"),
                       amount=Sum(F("quantity") * F("unit_cost"), output_field=DecimalField())).order_by("-amount"))
    return render(request, "suppliers/supplier_detail.html", {
        "supplier": s, "period": period, "purchases": purchases, "total": total, "paid": paid, "due": total - paid,
        "books": books, "payments": period.filter(s.payments.all()), "balance": supplier_balance(s),
    })


@staff_required
def supplier_pay(request, pk):
    s = get_object_or_404(Supplier, pk=pk, company=request.company)
    due_purchases = s.purchases.filter(status=Purchase.CONFIRMED, paid__lt=F("total")).order_by("date", "id")
    chosen = None
    pid = request.POST.get("purchase") or request.GET.get("purchase")
    if pid and str(pid).isdigit():
        chosen = due_purchases.filter(pk=pid).first()
    if request.method == "POST":
        try:
            amount = dec(request.POST.get("amount"), None)
            if amount is None:
                raise ValidationError("Enter the amount paid.")
            pay = pay_supplier(s, amount, request.POST.get("date") or timezone.localdate(),
                               request.POST.get("method", "cash"), request.POST.get("note", "")[:200],
                               request.user, purchase=chosen)
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        else:
            messages.success(request, f"Payment {pay.voucher_no} recorded.")
            return redirect("supplier_detail", pk=pk)
    return render(request, "suppliers/pay_supplier.html", {
        "supplier": s, "balance": supplier_balance(s), "due_purchases": due_purchases, "chosen": chosen,
        "methods": METHODS, "today": timezone.localdate(),
    })


# ---------------- purchases ----------------
@staff_required
def purchase_list(request):
    period = Period(request, default="30")
    purchases = period.filter(Purchase.objects.filter(company=request.company).select_related("supplier"))
    sid = request.GET.get("supplier", "")
    if sid.isdigit():
        purchases = purchases.filter(supplier_id=sid)
    purchases = list(purchases)
    confirmed = [p for p in purchases if p.status == Purchase.CONFIRMED]
    total = sum((p.total for p in confirmed), Decimal("0"))
    paid = sum((p.paid for p in confirmed), Decimal("0"))
    return render(request, "suppliers/purchase_list.html", {
        "purchases": purchases, "period": period, "total": total, "paid": paid, "due": total - paid,
        "suppliers": Supplier.objects.filter(company=request.company), "sid": sid,
    })


def _supplier_payload(company):
    return js([{"id": s.pk, "name": s.name, "phone": s.phone, "email": s.email}
               for s in Supplier.objects.filter(company=company)])


def _purchase_form(request, purchase=None):
    errors, raw = [], None
    live = purchase is not None and purchase.status == Purchase.CONFIRMED  # editing a confirmed purchase
    if request.method == "POST":
        action = request.POST.get("action", "draft")
        if live:
            action = "save_live"
        supplier = purchase.supplier if live else Supplier.objects.filter(
            company=request.company, pk=request.POST.get("supplier") or 0).first()
        lines, errors, raw = parse_lines(request.POST, request.company)
        if supplier is None:
            errors.append("Choose the supplier.")
        paid = dec(request.POST.get("paid") or "0", Decimal("0"))
        date = request.POST.get("date") or timezone.localdate()
        if not errors and live:
            try:
                p = edit_confirmed_purchase(
                    purchase, date, lines, request.POST.get("note", "")[:200], request.user,
                    extra_paid=paid, method=request.POST.get("method", "cash"),
                    refund_method=request.POST.get("refund_method", "cash"))
            except ValidationError as e:
                errors = e.messages
            else:
                messages.success(request, f"Purchase {p.number} updated. Stock, cost prices and what you owe were adjusted.")
                return redirect("purchase_detail", pk=p.pk)
        elif not errors:
            try:
                with transaction.atomic():
                    p = purchase or Purchase(company=request.company, created_by=request.user)
                    p.supplier, p.date, p.note = supplier, date, request.POST.get("note", "")[:200]
                    p.save()
                    replace_items(p, lines)
                    if action == "confirm":
                        confirm_purchase(p, paid, request.POST.get("method", "cash"), request.user)
            except ValidationError as e:
                errors = e.messages
            else:
                if action == "confirm":
                    messages.success(request, f"Purchase confirmed - {p.number}. Stock increased.")
                else:
                    messages.success(request, f"Draft {p.number} saved. Stock is unchanged until you confirm.")
                return redirect("purchase_detail", pk=p.pk)
        for e in errors:
            messages.error(request, e)
        state = {"supplier": purchase.supplier_id if live else request.POST.get("supplier", ""),
                 "date": request.POST.get("date", ""),
                 "paid": request.POST.get("paid", "0"), "note": request.POST.get("note", ""), "lines": raw}
        if live:
            state["already_paid"] = str(purchase.paid)
    elif purchase:
        state = {"supplier": purchase.supplier_id, "date": purchase.date.isoformat(), "paid": "0", "note": purchase.note,
                 "lines": [{"book": i.book_id, "qty": i.quantity, "price": str(i.unit_cost)} for i in purchase.items.all()]}
        if live:
            state["already_paid"] = str(purchase.paid)
    else:
        state = {"supplier": request.GET.get("supplier", ""), "date": timezone.localdate().isoformat(),
                 "paid": "0", "note": "", "lines": []}
    books = [{"id": b.pk, "title": b.title, "author": b.author, "price": str(b.cost_price), "stock": b.stock}
             for b in Book.objects.filter(company=request.company, is_active=True)]
    return render(request, "suppliers/purchase_form.html", {
        "purchase": purchase, "live": live, "suppliers": Supplier.objects.filter(company=request.company),
        "suppliers_json": _supplier_payload(request.company), "books_json": js(books),
        "state_json": js(state), "state": state, "methods": METHODS, "can_see_cost": True,
    })


@staff_required
def purchase_create(request):
    return _purchase_form(request)


@staff_required
def purchase_edit(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk, company=request.company)
    if purchase.status == Purchase.CANCELLED:
        messages.error(request, "This purchase was deleted, so it can't be edited.")
        return redirect("purchase_detail", pk=pk)
    return _purchase_form(request, purchase)


@staff_required
def purchase_detail(request, pk):
    purchase = get_object_or_404(Purchase.objects.select_related("supplier"), pk=pk, company=request.company)
    return render(request, "suppliers/purchase_detail.html", {"purchase": purchase, "methods": METHODS})


@staff_required
@require_POST
def purchase_confirm(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk, company=request.company)
    try:
        confirm_purchase(purchase, dec(request.POST.get("paid") or "0", Decimal("0")),
                         request.POST.get("method", "cash"), request.user)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        messages.success(request, f"Purchase confirmed - {purchase.number}. Stock increased.")
    return redirect("purchase_detail", pk=pk)


@staff_required
@require_POST
def purchase_delete(request, pk):
    get_object_or_404(Purchase, pk=pk, company=request.company, status=Purchase.DRAFT).delete()
    messages.success(request, "Draft deleted.")
    return redirect("purchase_list")


@staff_required
@require_POST
def purchase_cancel(request, pk):
    purchase = get_object_or_404(Purchase, pk=pk, company=request.company)
    try:
        p, refunded = cancel_purchase(purchase, request.user, request.POST.get("refund_method", "cash"))
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        extra = f" Refund of {refunded:,.2f} from the supplier recorded." if refunded > 0 else ""
        messages.success(request, f"Purchase {p.number} deleted. The stock it added was taken back out.{extra}")
    return redirect("purchase_detail", pk=pk)


@staff_required
def purchase_receipt(request, pk):
    """Narrow voucher for thermal printers (58 mm or 80 mm roll)."""
    purchase = get_object_or_404(Purchase.objects.select_related("supplier", "company"), pk=pk, company=request.company)
    if purchase.status == Purchase.DRAFT:
        messages.error(request, "Confirm the purchase before printing a voucher.")
        return redirect("purchase_detail", pk=pk)
    return render(request, "suppliers/receipt_thermal.html", {
        "purchase": purchase, "items": purchase.items.select_related("book"),
        "width": 58 if request.GET.get("w") == "58" else 80})


def _phone_key(raw):
    d = re.sub(r"\D", "", raw or "")
    return "0" + d[3:] if d.startswith("880") else d


@staff_required
@require_POST
def supplier_quick_add(request):
    """Add a supplier from the purchase screen without leaving it. Returns JSON."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = {}
    form = SupplierForm({k: str(data.get(k, "") or "").strip() for k in ("name", "phone", "email")})
    if not form.is_valid():
        return JsonResponse({"ok": False, "error": next(iter(form.errors.values()))[0]})
    key = _phone_key(form.cleaned_data["phone"])
    if key:
        for s in Supplier.objects.filter(company=request.company).exclude(phone=""):
            if _phone_key(s.phone) == key:
                return JsonResponse({"ok": False, "error": f"This phone number already belongs to {s.name}.",
                                     "existing": {"id": s.pk, "name": s.name, "phone": s.phone, "email": s.email}})
    supplier = form.save(commit=False)
    supplier.company = request.company
    supplier.save()
    return JsonResponse({"ok": True, "supplier": {"id": supplier.pk, "name": supplier.name,
                                                  "phone": supplier.phone, "email": supplier.email}})


@staff_required
def supplier_ledger(request, pk):
    """Everything bought from this supplier and paid to them, date by date (print it or save it as a PDF)."""
    supplier = get_object_or_404(Supplier, pk=pk, company=request.company)
    period = Period(request, default="all")
    return render(request, "suppliers/ledger.html", {
        "supplier": supplier, "period": period, "ledger": build_supplier_ledger(supplier, period.start, period.end)})
