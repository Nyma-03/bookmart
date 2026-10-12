from decimal import Decimal

from django.db.models import DecimalField, F, Sum
from django.shortcuts import render

from accounts.decorators import admin_only, staff_required
from accounts.models import Profile, get_role
from clients.models import Client
from inventory.models import Book
from sales.models import Invoice, InvoiceItem, Payment
from sales.services import items_summary
from suppliers.models import Purchase, PurchaseItem, SupplierPayment, Supplier

from .utils import Period

ZERO = Decimal("0")


def _sum(qs, field):
    return qs.aggregate(s=Sum(field))["s"] or ZERO


@staff_required
def dashboard(request):
    admin = get_role(request.user) == Profile.ADMIN
    co = request.company
    period = Period(request, default="today")
    sales = period.filter(Invoice.objects.filter(company=co, status=Invoice.CONFIRMED).select_related("client"))
    payments = period.filter(Payment.objects.filter(company=co).select_related("client"))

    books = Book.objects.filter(company=co)
    stock_value = sum((b.stock_value for b in books), ZERO)
    low_books = [b for b in books if b.is_low and b.is_active]

    due_invoices = Invoice.objects.filter(company=co, status=Invoice.CONFIRMED, paid__lt=F("total")).select_related("client")
    owed = {}
    for i in due_invoices:
        owed.setdefault(i.client_id, [i.client, ZERO])[1] += i.due
    debtors = sorted(owed.values(), key=lambda r: r[1], reverse=True)

    ctx = {
        "period": period, "admin": admin,
        "sales_total": _sum(sales, "total"),
        "cash_total": _sum(sales.filter(payment_type="cash"), "total"),
        "credit_total": _sum(sales.filter(payment_type="credit"), "total"),
        "collected": _sum(payments, "amount"),
        "receivable": sum((d[1] for d in debtors), ZERO),
        "stock_value": stock_value, "stock_qty": sum(b.stock for b in books),
        "sales": sales[:8], "cash_sales": sales.filter(payment_type="cash")[:8],
        "credit_sales": sales.filter(payment_type="credit")[:8],
        "sales_count": sales.count(), "payments": payments[:8], "debtors": debtors[:8],
        "low_books": low_books[:10], "top_value": sorted(books, key=lambda b: b.stock_value, reverse=True)[:6],
        "clients": Client.objects.filter(company=co).order_by("-created_at")[:6], "clients_count": Client.objects.filter(company=co).count(),
        "new_signups": Client.objects.filter(company=co, self_registered=True).count(),
    }
    if admin:
        purchases = period.filter(Purchase.objects.filter(company=co, status=Purchase.CONFIRMED).select_related("supplier"))
        due_p = Purchase.objects.filter(company=co, status=Purchase.CONFIRMED, paid__lt=F("total")).select_related("supplier")
        owe = {}
        for p in due_p:
            owe.setdefault(p.supplier_id, [p.supplier, ZERO])[1] += p.due
        creditors = sorted(owe.values(), key=lambda r: r[1], reverse=True)
        ctx.update({
            "purchases_total": _sum(purchases, "total"), "purchases": purchases[:8],
            "payable": sum((c[1] for c in creditors), ZERO), "creditors": creditors[:8],
        })
    return render(request, "dashboard/dashboard.html", ctx)


@admin_only
def reports(request):
    co = request.company
    period = Period(request, default="30")
    sales = period.filter(Invoice.objects.filter(company=co, status=Invoice.CONFIRMED))
    items = InvoiceItem.objects.filter(invoice__in=sales)
    purchases = period.filter(Purchase.objects.filter(company=co, status=Purchase.CONFIRMED))
    payments = period.filter(Payment.objects.filter(company=co))
    sup_payments = period.filter(SupplierPayment.objects.filter(company=co))

    gross = sum((i.quantity * i.unit_price for i in items), ZERO)
    cogs = sum((i.quantity * i.unit_cost for i in items), ZERO)
    discount = _sum(sales, "discount")
    net = _sum(sales, "total")
    summary = {
        "count": sales.count(), "gross": gross, "discount": discount, "net": net,
        "cash": _sum(sales.filter(payment_type="cash"), "total"),
        "credit": _sum(sales.filter(payment_type="credit"), "total"),
        "cogs": cogs, "profit": net - cogs,
        "purchases": _sum(purchases, "total"), "purchase_count": purchases.count(),
        "collected": _sum(payments, "amount"), "paid_out": _sum(sup_payments, "amount"),
    }
    summary["net_cash"] = summary["collected"] - summary["paid_out"]

    sold = (items.values("book__title")
            .annotate(qty=Sum("quantity"), amount=Sum(F("quantity") * F("unit_price"), output_field=DecimalField()),
                      cost=Sum(F("quantity") * F("unit_cost"), output_field=DecimalField())).order_by("-amount"))
    sold = [dict(r, profit=r["amount"] - r["cost"]) for r in sold]
    bought = (PurchaseItem.objects.filter(purchase__in=purchases).values("book__title")
              .annotate(qty=Sum("quantity"), amount=Sum(F("quantity") * F("unit_cost"), output_field=DecimalField()))
              .order_by("-amount"))
    top_clients = (sales.values("client_id", "client__name")
                   .annotate(billed=Sum("total"), paid=Sum("paid")).order_by("-billed")[:10])
    top_clients = [dict(r, due=r["billed"] - r["paid"]) for r in top_clients]

    daily = list(sales.values("date").annotate(t=Sum("total")).order_by("date"))
    peak = max((d["t"] for d in daily), default=ZERO) or 1
    for d in daily:
        d["pct"] = int(d["t"] * 100 / peak)
    return render(request, "dashboard/reports.html", {
        "period": period, "s": summary, "sold": sold, "bought": bought, "top_clients": top_clients, "daily": daily,
    })
