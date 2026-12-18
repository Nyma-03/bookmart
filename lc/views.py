import csv
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import DecimalField, Max, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import admin_only
from accounts.models import Company
from dashboard.utils import Period

from .forms import ChargeForm, ChargeTypeForm, LCForm
from .models import DEFAULT_CHARGES, ChargeType, LCCharge, LetterOfCredit

ZERO = Value(Decimal("0"), output_field=DecimalField())


def _filtered(request, default_period="all"):
    """LCs for this company narrowed by the filter bar (shared by the list and the report)."""
    g = request.GET
    f = {"q": g.get("q", "").strip(), "type": g.get("type", ""), "status": g.get("status", "")}
    period = Period(request, default=default_period)
    lcs = LetterOfCredit.objects.filter(company=request.company)
    if f["q"]:
        lcs = lcs.filter(Q(lc_no__icontains=f["q"]) | Q(bank_name__icontains=f["q"]) | Q(importer_name__icontains=f["q"])
                         | Q(pi_no__icontains=f["q"]) | Q(beneficiary__icontains=f["q"]) | Q(mc_no__icontains=f["q"]))
    if f["type"] in (LetterOfCredit.IMPORT, LetterOfCredit.EXPORT):
        lcs = lcs.filter(lc_type=f["type"])
    if f["status"] in (LetterOfCredit.ACTIVE, LetterOfCredit.CLOSED):
        lcs = lcs.filter(status=f["status"])
    if period.start:
        lcs = lcs.filter(lc_date__gte=period.start)
    if period.end:
        lcs = lcs.filter(lc_date__lte=period.end)
    return lcs, f, period


def _rows(lcs):
    lcs = lcs.annotate(
        bank_sum=Coalesce(Sum("charges__amount", filter=Q(charges__charge_type__kind=ChargeType.BANK)), ZERO),
        lc_sum=Coalesce(Sum("charges__amount", filter=Q(charges__charge_type__kind=ChargeType.LC)), ZERO))
    rows = []
    for lc in lcs:
        rows.append({"lc": lc, "bank": lc.bank_sum, "other": lc.lc_sum,
                     "charges": lc.bank_sum + lc.lc_sum, "cost": lc.lc_bdt + lc.bank_sum + lc.lc_sum})
    return rows


def _totals(rows):
    z = Decimal("0")
    return {"usd": sum((r["lc"].lc_usd for r in rows), z), "bdt": sum((r["lc"].lc_bdt for r in rows), z),
            "bank": sum((r["bank"] for r in rows), z), "other": sum((r["other"] for r in rows), z),
            "charges": sum((r["charges"] for r in rows), z), "cost": sum((r["cost"] for r in rows), z),
            "count": len(rows)}


@admin_only
def lc_list(request):
    lcs, f, period = _filtered(request)
    rows = _rows(lcs)
    return render(request, "lc/lc_list.html", {
        "rows": rows, "totals": _totals(rows), "f": f, "period": period,
        "types": LetterOfCredit.TYPES, "statuses": LetterOfCredit.STATUS})


@admin_only
def lc_add(request):
    form = LCForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            Company.objects.select_for_update().get(pk=request.company.pk)   # two people can't get the same ID
            last = LetterOfCredit.objects.filter(company=request.company).aggregate(m=Max("number"))["m"] or 0
            lc = form.save(commit=False)
            lc.company, lc.number, lc.created_by = request.company, last + 1, request.user
            lc.save()
        messages.success(request, f"L/C {lc.lc_no} saved with ID {lc.display_id}. You can now add its charges.")
        return redirect("lc_detail", pk=lc.pk)
    next_id = (LetterOfCredit.objects.filter(company=request.company).aggregate(m=Max("number"))["m"] or 0) + 1
    return render(request, "lc/lc_form.html", {"form": form, "title": "New L/C", "lc_id": f"{next_id:05d}"})


@admin_only
def lc_edit(request, pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk, company=request.company)
    form = LCForm(request.POST or None, instance=lc, company=request.company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"L/C {lc.lc_no} updated.")
        return redirect("lc_detail", pk=lc.pk)
    return render(request, "lc/lc_form.html", {"form": form, "title": f"Edit L/C {lc.lc_no}", "lc_id": lc.display_id, "lc": lc})


@admin_only
def lc_detail(request, pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk, company=request.company)
    _seed_charge_types(request.company)
    form = ChargeForm(company=request.company)
    return render(request, "lc/lc_detail.html", {
        "lc": lc, "charges": lc.charges.select_related("charge_type"), "form": form,
        "bank": lc.bank_charges, "other": lc.lc_charges, "total_charges": lc.total_charges, "total_cost": lc.total_cost})


@admin_only
@require_POST
def lc_delete(request, pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk, company=request.company)
    name = lc.lc_no
    lc.delete()                                   # its charges go with it
    messages.success(request, f"L/C {name} and its charges were deleted.")
    return redirect("lc_list")


@admin_only
@require_POST
def lc_charge_add(request, pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk, company=request.company)
    form = ChargeForm(request.POST, company=request.company)
    if form.is_valid():
        charge = form.save(commit=False)
        charge.lc, charge.created_by = lc, request.user
        charge.save()
        messages.success(request, f"{charge.charge_type.name} added.")
        return redirect("lc_detail", pk=lc.pk)
    return render(request, "lc/lc_detail.html", {
        "lc": lc, "charges": lc.charges.select_related("charge_type"), "form": form,
        "bank": lc.bank_charges, "other": lc.lc_charges, "total_charges": lc.total_charges, "total_cost": lc.total_cost})


@admin_only
@require_POST
def lc_charge_delete(request, pk, charge_pk):
    lc = get_object_or_404(LetterOfCredit, pk=pk, company=request.company)
    get_object_or_404(LCCharge, pk=charge_pk, lc=lc).delete()
    messages.success(request, "Charge removed.")
    return redirect("lc_detail", pk=lc.pk)


# ---- L/C charges information (the list of charge names) ----

def _seed_charge_types(company):
    """First visit only: load the standard charge names. Charges can be switched off but not deleted,
    so the list is never re-filled behind the owner's back."""
    if not ChargeType.objects.filter(company=company).exists():
        ChargeType.objects.bulk_create([ChargeType(company=company, kind=k, name=n) for k, n in DEFAULT_CHARGES],
                                       ignore_conflicts=True)


@admin_only
def charge_type_list(request):
    _seed_charge_types(request.company)
    types = ChargeType.objects.filter(company=request.company)
    return render(request, "lc/charge_types.html", {"types": types})


@admin_only
def charge_type_add(request):
    form = ChargeTypeForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        ct = form.save(commit=False)
        ct.company = request.company
        ct.save()
        messages.success(request, f"{ct.name} added.")
        return redirect("charge_type_list")
    return render(request, "lc/charge_type_form.html", {"form": form, "title": "New charge"})


@admin_only
def charge_type_edit(request, pk):
    ct = get_object_or_404(ChargeType, pk=pk, company=request.company)
    form = ChargeTypeForm(request.POST or None, instance=ct, company=request.company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{ct.name} updated.")
        return redirect("charge_type_list")
    return render(request, "lc/charge_type_form.html", {"form": form, "title": f"Edit {ct.name}"})


# ---- L/C report ----

@admin_only
def lc_report(request):
    lcs, f, period = _filtered(request)
    rows = _rows(lcs)
    totals = _totals(rows)
    by_charge = (LCCharge.objects.filter(lc__in=lcs).values("charge_type__kind", "charge_type__name")
                 .annotate(total=Sum("amount")).order_by("charge_type__kind", "charge_type__name"))
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="lc-report.csv"'
        resp.write("\ufeff")                       # so Excel shows taka and accents correctly
        w = csv.writer(resp)
        w.writerow(["L/C ID", "Type", "L/C no", "L/C date", "Bank", "Importer", "PI no", "Beneficiary", "USD",
                    "Rate", "L/C BDT", "Bank charges", "L/C charges", "Total charges", "Total cost", "Status"])
        for r in rows:
            lc = r["lc"]
            w.writerow([lc.display_id, lc.get_lc_type_display(), lc.lc_no, lc.lc_date.isoformat(), lc.bank_name,
                        lc.importer_name, lc.pi_no, lc.beneficiary, lc.lc_usd, lc.exchange_rate, lc.lc_bdt,
                        r["bank"], r["other"], r["charges"], r["cost"], lc.get_status_display()])
        w.writerow(["TOTAL", "", "", "", "", "", "", "", totals["usd"], "", totals["bdt"], totals["bank"],
                    totals["other"], totals["charges"], totals["cost"], ""])
        return resp
    return render(request, "lc/lc_report.html", {
        "rows": rows, "totals": totals, "by_charge": by_charge, "f": f, "period": period,
        "types": LetterOfCredit.TYPES, "statuses": LetterOfCredit.STATUS,
        "csv_query": request.GET.urlencode()})
