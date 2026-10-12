import secrets
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required
from django.db.models import F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from clients.models import Client
from sales.models import Invoice, Payment
from suppliers.models import Purchase

from .decorators import admin_only, platform_only, staff_required
from .forms import BuyerRegisterForm, CompanyForm, EmployeeForm, NewCompanyForm, PlatformCompanyForm
from .models import Company, Profile, get_role

User = get_user_model()


def home(request):
    """Send each person to their own starting page."""
    role = get_role(request.user)
    if role is None:
        return redirect("login")
    return redirect({Profile.BUYER: "portal_home", Profile.PLATFORM: "platform_home"}.get(role, "dashboard"))


def join(request, slug):
    """Buyer self sign-up for ONE company (/join/<company-slug>/). A client record is created automatically."""
    company = get_object_or_404(Company, slug=slug, is_active=True)
    if request.user.is_authenticated:
        return redirect("home")
    form = BuyerRegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        user = form.save(commit=False)
        user.first_name, user.email = d["name"][:30], d["email"]
        user.save()
        user.profile.role, user.profile.phone, user.profile.company = Profile.BUYER, d["phone"], company
        user.profile.save()
        Client.objects.create(company=company, name=d["name"], phone=d["phone"], email=d["email"], address=d["address"],
                              user=user, self_registered=True)
        login(request, user)
        messages.success(request, "Welcome! Your account is ready. The shop will add your purchases here.")
        return redirect("portal_home")
    return render(request, "accounts/register.html", {"form": form, "company": company})


# ---------- team (employees) ----------
@admin_only
def team(request):
    members = User.objects.filter(profile__company=request.company, profile__role=Profile.EMPLOYEE).select_related("profile")
    return render(request, "accounts/team.html", {"members": members})


@admin_only
def team_add(request):
    form = EmployeeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        user = form.save(commit=False)
        user.first_name = d["name"][:30]
        user.save()
        user.profile.role, user.profile.phone, user.profile.company = Profile.EMPLOYEE, d["phone"], request.company
        user.profile.save()
        messages.success(request, f"Employee {user.username} added. They can sign in now.")
        return redirect("team")
    return render(request, "accounts/team_form.html", {"form": form})


@admin_only
@require_POST
def team_toggle(request, pk):
    user = get_object_or_404(User, pk=pk, profile__company=request.company, profile__role=Profile.EMPLOYEE)
    user.is_active = not user.is_active
    user.save(update_fields=["is_active"])
    messages.success(request, f"{user.username} is now {'active' if user.is_active else 'switched off'}.")
    return redirect("team")


@admin_only
@require_POST
def team_reset(request, pk):
    user = get_object_or_404(User, pk=pk, profile__company=request.company, profile__role=Profile.EMPLOYEE)
    password = secrets.token_urlsafe(6)
    user.set_password(password)
    user.save()
    messages.success(request, f"New password for {user.username}: {password}   (copy it now, it will not be shown again).")
    return redirect("team")


# ---------- accounts receivable / payable ----------
@staff_required
def account_dashboard(request):
    return redirect("receivable")


@staff_required
def receivable(request):
    invoices = (Invoice.objects.filter(company=request.company, status=Invoice.CONFIRMED, paid__lt=F("total"))
                .select_related("client").order_by("date", "id"))
    today = timezone.localdate()
    by_client = {}
    for inv in invoices:
        row = by_client.setdefault(inv.client_id, {"client": inv.client, "billed": Decimal("0"), "paid": Decimal("0"),
                                                   "due": Decimal("0"), "oldest": inv.date, "invoices": 0})
        row["billed"] += inv.total
        row["paid"] += inv.paid
        row["due"] += inv.due
        row["invoices"] += 1
    rows = sorted(by_client.values(), key=lambda r: r["due"], reverse=True)
    for r in rows:
        r["days"] = (today - r["oldest"]).days
    unpaid = [{"inv": i, "days": (today - i.date).days} for i in invoices]
    return render(request, "accounts/receivable.html", {
        "rows": rows, "unpaid": unpaid, "total_due": sum((r["due"] for r in rows), Decimal("0")), "tab": "receivable"})


@admin_only
def payable(request):
    purchases = (Purchase.objects.filter(company=request.company, status=Purchase.CONFIRMED, paid__lt=F("total"))
                 .select_related("supplier").order_by("date", "id"))
    today = timezone.localdate()
    by_sup = {}
    for p in purchases:
        row = by_sup.setdefault(p.supplier_id, {"supplier": p.supplier, "total": Decimal("0"), "paid": Decimal("0"),
                                                "due": Decimal("0"), "oldest": p.date, "purchases": 0})
        row["total"] += p.total
        row["paid"] += p.paid
        row["due"] += p.due
        row["purchases"] += 1
    rows = sorted(by_sup.values(), key=lambda r: r["due"], reverse=True)
    for r in rows:
        r["days"] = (today - r["oldest"]).days
    unpaid = [{"p": p, "days": (today - p.date).days} for p in purchases]
    return render(request, "accounts/payable.html", {
        "rows": rows, "unpaid": unpaid, "total_due": sum((r["due"] for r in rows), Decimal("0")), "tab": "payable"})


# ---------- company settings (owner) ----------
@admin_only
def company_settings(request):
    form = CompanyForm(request.POST or None, request.FILES or None, instance=request.company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Company details saved.")
        return redirect("company_settings")
    join_url = request.build_absolute_uri(f"/join/{request.company.slug}/")
    return render(request, "accounts/company_settings.html", {"form": form, "join_url": join_url})


# ---------- platform operator (you) ----------
def _owner_of(company):
    return User.objects.filter(profile__company=company, profile__role=Profile.ADMIN).order_by("id").first()


@platform_only
def platform_home(request):
    rows = []
    for c in Company.objects.all():
        rows.append({
            "company": c, "owner": _owner_of(c),
            "staff": Profile.objects.filter(company=c, role=Profile.EMPLOYEE).count(),
            "buyers": Profile.objects.filter(company=c, role=Profile.BUYER).count(),
            "invoices": Invoice.objects.filter(company=c, status=Invoice.CONFIRMED).count(),
            "last": Invoice.objects.filter(company=c).order_by("-created_at").values_list("created_at", flat=True).first(),
        })
    active = sum(1 for r in rows if r["company"].is_active)
    return render(request, "accounts/platform_home.html", {"rows": rows, "active": active, "blocked": len(rows) - active})


@platform_only
def platform_company_add(request):
    form = NewCompanyForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        company = form.save()
        password = secrets.token_urlsafe(6)
        owner = User.objects.create_user(d["owner_username"], password=password, first_name=d["owner_name"][:30])
        owner.profile.role, owner.profile.company, owner.profile.phone = Profile.ADMIN, company, d["owner_phone"]
        owner.profile.save()
        messages.success(request, f"{company.name} created. Owner login - username: {owner.username}   password: {password}   "
                                  f"(copy it now, it will not be shown again). Buyer sign-up link: /join/{company.slug}/")
        return redirect("platform_home")
    return render(request, "accounts/platform_company_form.html", {"form": form, "title": "Add a company", "new": True})


@platform_only
def platform_company_edit(request, pk):
    company = get_object_or_404(Company, pk=pk)
    form = PlatformCompanyForm(request.POST or None, request.FILES or None, instance=company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{company.name} updated.")
        return redirect("platform_home")
    return render(request, "accounts/platform_company_form.html", {"form": form, "title": f"Edit {company.name}", "company_obj": company})


@platform_only
@require_POST
def platform_company_block(request, pk):
    company = get_object_or_404(Company, pk=pk)
    if company.is_active:
        company.is_active, company.blocked_reason = False, request.POST.get("reason", "")[:200]
        msg = f"{company.name} is blocked. Its people are signed out and cannot sign in. Nothing is deleted."
    else:
        company.is_active, company.blocked_reason = True, ""
        msg = f"{company.name} is active again."
    company.save()
    messages.success(request, msg)
    return redirect("platform_home")


@platform_only
@require_POST
def platform_company_reset(request, pk):
    company = get_object_or_404(Company, pk=pk)
    owner = _owner_of(company)
    if owner is None:
        messages.error(request, "This company has no owner login.")
    else:
        password = secrets.token_urlsafe(6)
        owner.set_password(password)
        owner.save()
        messages.success(request, f"New password for {owner.username} ({company.name}): {password}   (copy it now).")
    return redirect("platform_home")
