import csv
import json
from decimal import Decimal
from itertools import groupby

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import DecimalField, Max, ProtectedError, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import admin_only
from accounts.models import Company
from dashboard.utils import Period
from inventory.models import Book

from .forms import ChargeForm, ChargeTypeForm, ItemForm, LCForm
from .models import DEFAULT_LC_TYPES, ChargeType, LCCharge, LCItem, LetterOfCredit
from .services import close_lc, reopen_lc, seed_default_charge_types

ZERO = Value(Decimal("0"), output_field=DecimalField())


def _js(data):
    return json.dumps(data).replace("<", "\\u003c")


def _type_suggestions(company):
    used = list(LetterOfCredit.objects.filter(company=company).values_list("lc_type", flat=True).distinct())
    return sorted(set(DEFAULT_LC_TYPES) | set(used))


def _lc(request, pk):
    return get_object_or_404(LetterOfCredit, pk=pk, company=request.company)


def _locked(request, lc, what):
    """Closed L/Cs are final: their goods are already in stock."""
    if lc.is_closed:
        messages.error(request, f"This L/C is closed, so its {what} can't be changed. Reopen it first if you must.")
        return True
    return False


def _filtered(request):
    """LCs for this company narrowed by the filter bar (shared by the list and the report)."""
    g = request.GET
    f = {"q": g.get("q", "").strip(), "type": g.get("type", "").strip(), "status": g.get("status", "")}
    period = Period(request, default="all")
    lcs = LetterOfCredit.objects.filter(company=request.company)
    if f["q"]:
        lcs = lcs.filter(Q(lc_no__icontains=f["q"]) | Q(bank_name__icontains=f["q"]) | Q(importer_name__icontains=f["q"])
                         | Q(pi_no__icontains=f["q"]) | Q(beneficiary__icontains=f["q"]) | Q(mc_no__icontains=f["q"])
                         | Q(remarks__icontains=f["q"]))
    if f["type"]:
        lcs = lcs.filter(lc_type__iexact=f["type"])
    if f["status"] in (LetterOfCredit.ACTIVE, LetterOfCredit.CLOSED):
        lcs = lcs.filter(status=f["status"])
    if period.start:
        lcs = lcs.filter(lc_date__gte=period.start)
    if period.end:
        lcs = lcs.filter(lc_date__lte=period.end)
    return lcs, f, period


def _rows(lcs):
    lcs = lcs.annotate(charges_sum=Coalesce(Sum("charges__amount"), ZERO))
    return [{"lc": lc, "charges": lc.charges_sum, "cost": lc.lc_bdt + lc.charges_sum} for lc in lcs]


def _totals(rows):
    z = Decimal("0")
    return {"usd": sum((r["lc"].lc_usd for r in rows), z), "bdt": sum((r["lc"].lc_bdt for r in rows), z),
            "charges": sum((r["charges"] for r in rows), z), "cost": sum((r["cost"] for r in rows), z), "count": len(rows)}


def _days(charges):
    """Charges grouped by date, each day with its sub total and the running total (the 'ledger')."""
    days, running = [], Decimal("0")
    for date, group in groupby(charges, key=lambda c: c.date):
        entries = list(group)
        sub = sum((c.amount for c in entries), Decimal("0"))
        running += sub
        days.append({"date": date, "entries": entries, "subtotal": sub, "running": running})
    return days


@admin_only
def lc_list(request):
    lcs, f, period = _filtered(request)
    rows = _rows(lcs)
    return render(request, "lc/lc_list.html", {
        "rows": rows, "totals": _totals(rows), "f": f, "period": period,
        "types": _type_suggestions(request.company), "statuses": LetterOfCredit.STATUS})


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
        messages.success(request, f"L/C {lc.lc_no} saved with ID {lc.display_id}. Now add its products and charges.")
        return redirect("lc_detail", pk=lc.pk)
    next_id = (LetterOfCredit.objects.filter(company=request.company).aggregate(m=Max("number"))["m"] or 0) + 1
    return render(request, "lc/lc_form.html", {"form": form, "title": "New L/C", "lc_id": f"{next_id:05d}",
                                               "type_names": _js(_type_suggestions(request.company))})


@admin_only
def lc_edit(request, pk):
    lc = _lc(request, pk)
    form = LCForm(request.POST or None, instance=lc, company=request.company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"L/C {lc.lc_no} updated.")
        return redirect("lc_detail", pk=lc.pk)
    return render(request, "lc/lc_form.html", {"form": form, "title": f"Edit L/C {lc.lc_no}", "lc_id": lc.display_id, "lc": lc,
                                               "type_names": _js(_type_suggestions(request.company))})


def _detail_ctx(request, lc, charge_form=None, item_form=None):
    seed_default_charge_types(request.company)
    charges = list(lc.charges.select_related("charge_type"))
    items = list(lc.items.select_related("lc"))
    names = list(ChargeType.objects.filter(company=request.company, is_active=True).values("id", "name"))
    products = list(Book.objects.filter(company=request.company).order_by("title").values_list("title", flat=True))
    total_charges = sum((c.amount for c in charges), Decimal("0"))
    return {"lc": lc, "charges": charges, "items": items,
            "form": charge_form or ChargeForm(company=request.company),
            "item_form": item_form or ItemForm(),
            "charge_names": _js(names), "product_names": _js(products),
            "total_charges": total_charges, "total_cost": lc.lc_bdt + total_charges,
            "total_qty": sum(i.quantity for i in items)}


@admin_only
def lc_detail(request, pk):
    lc = _lc(request, pk)
    return render(request, "lc/lc_detail.html", _detail_ctx(request, lc))


@admin_only
@require_POST
def lc_delete(request, pk):
    lc = _lc(request, pk)
    if lc.is_closed:
        messages.error(request, "A closed L/C already put its goods into stock. Reopen it first, then delete.")
        return redirect("lc_detail", pk=pk)
    name = lc.lc_no
    lc.delete()                                   # its charges and products go with it
    messages.success(request, f"L/C {name} and everything recorded on it was deleted.")
    return redirect("lc_list")


@admin_only
@require_POST
def lc_close(request, pk):
    lc = _lc(request, pk)
    try:
        lc, n = close_lc(lc, request.user)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        tail = f" {n} product{'s' if n != 1 else ''} added to stock." if n else " It had no products, so nothing went to stock."
        messages.success(request, f"L/C {lc.lc_no} closed.{tail}")
    return redirect("lc_detail", pk=pk)


@admin_only
@require_POST
def lc_reopen(request, pk):
    lc = _lc(request, pk)
    try:
        reopen_lc(lc, request.user)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    else:
        messages.success(request, f"L/C {lc.lc_no} reopened. Its goods were taken back out of stock.")
    return redirect("lc_detail", pk=pk)


# ---- products on an L/C ----

@admin_only
@require_POST
def lc_item_add(request, pk):
    lc = _lc(request, pk)
    if _locked(request, lc, "products"):
        return redirect("lc_detail", pk=pk)
    form = ItemForm(request.POST)
    if form.is_valid():
        item = form.save(commit=False)
        item.lc = lc
        item.save()
        messages.success(request, f"{item.product_name} added.")
        return redirect("lc_detail", pk=pk)
    return render(request, "lc/lc_detail.html", _detail_ctx(request, lc, item_form=form))


@admin_only
def lc_item_edit(request, pk, item_pk):
    lc = _lc(request, pk)
    item = get_object_or_404(LCItem, pk=item_pk, lc=lc)
    if _locked(request, lc, "products"):
        return redirect("lc_detail", pk=pk)
    form = ItemForm(request.POST or None, instance=item)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Product updated.")
        return redirect("lc_detail", pk=pk)
    return render(request, "lc/item_form.html", {
        "form": form, "lc": lc, "item": item, "title": f"Edit {item.product_name}",
        "default_cost": lc.default_unit_cost, "product_names": _js(
            list(Book.objects.filter(company=request.company).order_by("title").values_list("title", flat=True)))})


@admin_only
@require_POST
def lc_item_delete(request, pk, item_pk):
    lc = _lc(request, pk)
    item = get_object_or_404(LCItem, pk=item_pk, lc=lc)
    if not _locked(request, lc, "products"):
        item.delete()
        messages.success(request, "Product removed from this L/C.")
    return redirect("lc_detail", pk=pk)


# ---- charges on an L/C ----

@admin_only
@require_POST
def lc_charge_add(request, pk):
    lc = _lc(request, pk)
    if _locked(request, lc, "charges"):
        return redirect("lc_detail", pk=pk)
    form = ChargeForm(request.POST, company=request.company)
    if form.is_valid():
        charge = form.save(commit=False)
        charge.lc, charge.created_by = lc, request.user
        charge.save()
        messages.success(request, f"{charge.charge_type.name} added.")
        return redirect("lc_detail", pk=lc.pk)
    return render(request, "lc/lc_detail.html", _detail_ctx(request, lc, charge_form=form))


@admin_only
def lc_charge_edit(request, pk, charge_pk):
    lc = _lc(request, pk)
    charge = get_object_or_404(LCCharge, pk=charge_pk, lc=lc)
    if _locked(request, lc, "charges"):
        return redirect("lc_detail", pk=pk)
    form = ChargeForm(request.POST or None, instance=charge, company=request.company)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Charge updated.")
        return redirect("lc_detail", pk=pk)
    return render(request, "lc/charge_form.html", {"form": form, "lc": lc, "title": "Edit charge"})


@admin_only
@require_POST
def lc_charge_delete(request, pk, charge_pk):
    lc = _lc(request, pk)
    charge = get_object_or_404(LCCharge, pk=charge_pk, lc=lc)
    if not _locked(request, lc, "charges"):
        charge.delete()
        messages.success(request, "Charge removed.")
    return redirect("lc_detail", pk=pk)


# ---- one L/C on one page: the ledger (print it or save it as a PDF from the browser) ----

@admin_only
def lc_ledger(request, pk):
    lc = _lc(request, pk)
    charges = list(lc.charges.select_related("charge_type"))
    days = _days(charges)
    total_charges = sum((c.amount for c in charges), Decimal("0"))
    return render(request, "lc/lc_ledger.html", {
        "lc": lc, "days": days, "items": list(lc.items.select_related("lc")),
        "total_charges": total_charges, "total_cost": lc.lc_bdt + total_charges, "total_qty": lc.total_qty})


# ---- L/C charges information (the list of charge names) ----

@admin_only
def charge_type_list(request):
    seed_default_charge_types(request.company)
    return render(request, "lc/charge_types.html", {"types": ChargeType.objects.filter(company=request.company)})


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


@admin_only
@require_POST
def charge_type_delete(request, pk):
    ct = get_object_or_404(ChargeType, pk=pk, company=request.company)
    used = ct.charges.count()
    if used:
        messages.error(request, f"{ct.name} is used on {used} charge entr{'y' if used == 1 else 'ies'}, so it can't be deleted. "
                                "Edit it and untick Active to hide it instead.")
        return redirect("charge_type_list")
    try:
        ct.delete()
    except ProtectedError:
        messages.error(request, f"{ct.name} is in use and can't be deleted.")
    else:
        messages.success(request, f"{ct.name} deleted.")
    return redirect("charge_type_list")


@admin_only
@require_POST
def charge_type_quick_add(request):
    """Add a charge name from the L/C page while typing it. Returns JSON."""
    try:
        data = json.loads(request.body or b"{}")
    except ValueError:
        data = {}
    form = ChargeTypeForm({"name": str(data.get("name", "")), "remarks": "", "is_active": "on"}, company=request.company)
    if not form.is_valid():
        return JsonResponse({"ok": False, "error": next(iter(form.errors.values()))[0]})
    ct = form.save(commit=False)
    ct.company = request.company
    ct.save()
    return JsonResponse({"ok": True, "charge": {"id": ct.pk, "name": ct.name}})


# ---- L/C report ----

@admin_only
def lc_report(request):
    lcs, f, period = _filtered(request)
    rows = _rows(lcs)
    totals = _totals(rows)
    charges = LCCharge.objects.filter(lc__in=lcs)
    by_charge = charges.values("charge_type__name").annotate(total=Sum("amount")).order_by("charge_type__name")
    by_date = charges.values("date").annotate(total=Sum("amount")).order_by("date")
    running, dates = Decimal("0"), []
    for d in by_date:
        running += d["total"]
        dates.append({"date": d["date"], "total": d["total"], "running": running})
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="lc-report.csv"'
        resp.write("\ufeff")                       # so Excel shows taka and accents correctly
        w = csv.writer(resp)
        w.writerow(["L/C ID", "Type", "L/C no", "L/C date", "Bank", "Importer", "PI no", "Beneficiary", "USD",
                    "Rate", "L/C BDT", "Bank cost (charges)", "Total cost", "Status", "Remarks"])
        for r in rows:
            lc = r["lc"]
            w.writerow([lc.display_id, lc.lc_type, lc.lc_no, lc.lc_date.isoformat(), lc.bank_name, lc.importer_name,
                        lc.pi_no, lc.beneficiary, lc.lc_usd, lc.exchange_rate, lc.lc_bdt, r["charges"], r["cost"],
                        lc.get_status_display(), lc.remarks])
        w.writerow(["TOTAL", "", "", "", "", "", "", "", totals["usd"], "", totals["bdt"], totals["charges"], totals["cost"], "", ""])
        return resp
    return render(request, "lc/lc_report.html", {
        "rows": rows, "totals": totals, "by_charge": by_charge, "dates": dates, "f": f, "period": period,
        "types": _type_suggestions(request.company), "statuses": LetterOfCredit.STATUS,
        "csv_query": request.GET.urlencode()})
