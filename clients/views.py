import json
import re
import secrets

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db.models import F, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import admin_only, staff_required
from accounts.models import Profile
from bookmart.lines import dec
from dashboard.ledger import client_ledger as build_client_ledger
from dashboard.utils import Period
from sales.models import Invoice, Payment
from sales.services import client_balance, client_period_summary, receive_payment

from .forms import ClientForm
from .models import Client

User = get_user_model()


@staff_required
def client_list(request):
    q = request.GET.get("q", "").strip()
    clients = Client.objects.filter(company=request.company)
    if q:
        clients = clients.filter(Q(name__icontains=q) | Q(phone__icontains=q))
    confirmed = Q(invoices__status="confirmed")
    clients = clients.annotate(billed=Sum("invoices__total", filter=confirmed),
                               paid_sum=Sum("invoices__paid", filter=confirmed))
    rows = []
    for c in clients:
        billed, paid = c.billed or 0, c.paid_sum or 0
        rows.append({"client": c, "billed": billed, "paid": paid, "due": billed - paid})
    if request.GET.get("owing"):
        rows = [r for r in rows if r["due"] > 0]
    return render(request, "clients/client_list.html", {"rows": rows, "q": q, "owing": request.GET.get("owing")})


@staff_required
def client_add(request):
    form = ClientForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        client = form.save(commit=False)
        client.company = request.company
        client.save()
        messages.success(request, f"{client.name} added.")
        nxt = request.GET.get("next", "")
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(f"{nxt}{'&' if '?' in nxt else '?'}client={client.pk}")
        return redirect("client_detail", pk=client.pk)
    return render(request, "clients/client_form.html", {"form": form, "title": "Add a client"})


def _phone_key(raw):
    d = re.sub(r"\D", "", raw or "")
    return "0" + d[3:] if d.startswith("880") else d


@staff_required
@require_POST
def client_quick_add(request):
    """Add a client from the bill screen without leaving it. Returns JSON."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = {}
    form = ClientForm({k: str(data.get(k, "") or "").strip() for k in ("name", "phone", "email")})
    if not form.is_valid():
        first = next(iter(form.errors.values()))[0]
        return JsonResponse({"ok": False, "error": first})
    key = _phone_key(form.cleaned_data["phone"])
    if key:
        for c in Client.objects.filter(company=request.company).exclude(phone=""):
            if _phone_key(c.phone) == key:
                return JsonResponse({"ok": False, "error": f"This phone number already belongs to {c.name}.",
                                     "existing": {"id": c.pk, "name": c.name, "phone": c.phone, "email": c.email}})
    client = form.save(commit=False)
    client.company = request.company
    client.save()
    return JsonResponse({"ok": True, "client": {"id": client.pk, "name": client.name, "phone": client.phone, "email": client.email}})


@staff_required
def client_edit(request, pk):
    client = get_object_or_404(Client, pk=pk, company=request.company)
    form = ClientForm(request.POST or None, instance=client)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Client updated.")
        return redirect("client_detail", pk=pk)
    return render(request, "clients/client_form.html", {"form": form, "title": f"Edit {client.name}", "client": client})


@staff_required
def client_detail(request, pk):
    client = get_object_or_404(Client, pk=pk, company=request.company)
    period = Period(request, default="30")
    summary = client_period_summary(client, period)
    return render(request, "clients/client_detail.html", {
        "client": client, "period": period, "s": summary,
        "balance": client_balance(client),
        "lifetime_billed": client.total_billed, "lifetime_paid": client.total_paid,
    })


@staff_required
def client_receive(request, pk):
    client = get_object_or_404(Client, pk=pk, company=request.company)
    balance = client_balance(client)
    due_invoices = client.invoices.filter(status=Invoice.CONFIRMED, paid__lt=F("total")).order_by("date", "id")
    chosen = None
    inv_id = request.POST.get("invoice") or request.GET.get("invoice")
    if inv_id and str(inv_id).isdigit():
        chosen = due_invoices.filter(pk=inv_id).first()
    if request.method == "POST":
        amount = dec(request.POST.get("amount"), None)
        try:
            if amount is None:
                raise ValidationError("Enter the amount received.")
            date = request.POST.get("date") or timezone.localdate()
            pay = receive_payment(client, amount, date, request.POST.get("method", "cash"),
                                  request.POST.get("note", "")[:200], request.user, invoice=chosen)
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
        else:
            messages.success(request, f"Payment {pay.receipt_no} recorded.")
            return redirect("payment_detail", pk=pay.pk)
    return render(request, "clients/receive_payment.html", {
        "client": client, "balance": balance, "due_invoices": due_invoices, "chosen": chosen,
        "methods": Payment.METHODS, "today": timezone.localdate(),
    })


@admin_only
def client_login(request, pk):
    """Create or reset the buyer's portal login. The password is shown once."""
    client = get_object_or_404(Client, pk=pk, company=request.company)
    if request.method != "POST":
        return redirect("client_detail", pk=pk)
    password = secrets.token_urlsafe(6)
    if client.user_id:
        user = client.user
        user.set_password(password)
        user.save()
    else:
        base = (client.phone or client.name).lower().replace(" ", "")[:20] or "buyer"
        username, n = base, 1
        while User.objects.filter(username=username).exists():
            n += 1
            username = f"{base}{n}"
        user = User.objects.create_user(username=username, password=password, email=client.email,
                                        first_name=client.name[:30])
        user.profile.role = Profile.BUYER
        user.profile.company = request.company
        user.profile.save()
        client.user = user
        client.save(update_fields=["user"])
    messages.success(request, f"Portal login ready - username: {user.username}   password: {password}   "
                              f"(copy it now, it will not be shown again).")
    return redirect("client_detail", pk=pk)


@staff_required
def client_ledger(request, pk):
    """Everything this client bought and paid, date by date (print it or save it as a PDF)."""
    client = get_object_or_404(Client, pk=pk, company=request.company)
    period = Period(request, default="all")
    return render(request, "clients/ledger.html", {
        "client": client, "period": period, "ledger": build_client_ledger(client, period.start, period.end)})
