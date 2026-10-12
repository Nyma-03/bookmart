from django.contrib import messages
from django.shortcuts import get_object_or_404, render

from accounts.decorators import buyer_only
from dashboard.utils import Period
from sales.models import Invoice, Payment
from sales.services import client_balance, client_period_summary


def _client(request):
    return getattr(request.user, "client", None)


@buyer_only
def portal_home(request):
    client = _client(request)
    if client is None:
        return render(request, "portal/no_client.html")
    period = Period(request, default="30")
    s = client_period_summary(client, period)
    return render(request, "portal/home.html", {
        "client": client, "period": period, "s": s, "balance": client_balance(client),
        "lifetime_billed": client.total_billed, "lifetime_paid": client.total_paid,
        "order_count": client.invoices.filter(status=Invoice.CONFIRMED).count(),
    })


@buyer_only
def portal_invoice(request, pk):
    client = _client(request)
    invoice = get_object_or_404(Invoice, pk=pk, client=client, status=Invoice.CONFIRMED)  # only their own
    return render(request, "portal/invoice.html", {
        "invoice": invoice, "allocations": invoice.allocations.select_related("payment"), "client": client})


@buyer_only
def portal_payments(request):
    client = _client(request)
    period = Period(request, default="all")
    payments = period.filter(client.payments.all())
    return render(request, "portal/payments.html", {"payments": payments, "period": period, "client": client})


@buyer_only
def portal_receipt(request, pk):
    client = _client(request)
    payment = get_object_or_404(Payment, pk=pk, client=client)
    return render(request, "portal/receipt.html", {
        "payment": payment, "allocations": payment.allocations.select_related("invoice")})
