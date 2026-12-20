from decimal import Decimal

from django import forms

from .models import ChargeType, LCCharge, LCItem, LetterOfCredit

DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class LCForm(forms.ModelForm):
    class Meta:
        model = LetterOfCredit
        fields = ["lc_type", "lc_no", "lc_date", "bank_name", "importer_name", "pi_no", "pi_date", "beneficiary",
                  "beneficiary_bank", "beneficiary_details", "mc_name", "mc_no", "mc_date", "lc_usd",
                  "exchange_rate", "lc_bdt", "remarks"]
        widgets = {"lc_date": DATE, "pi_date": DATE, "mc_date": DATE,
                   "remarks": forms.Textarea(attrs={"rows": 3}),
                   "lc_usd": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
                   "exchange_rate": forms.NumberInput(attrs={"step": "0.0001", "min": "0"}),
                   "lc_bdt": forms.NumberInput(attrs={"step": "0.01", "min": "0"})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company
        for name in ("pi_date", "mc_date", "lc_usd", "exchange_rate", "lc_bdt"):
            self.fields[name].required = False
        for name in ("pi_date", "mc_date", "lc_date"):
            self.fields[name].input_formats = ["%Y-%m-%d", "%d/%m/%Y"]
        self.fields["lc_type"].widget.attrs.update({"autocomplete": "off", "placeholder": "Click for the types"})
        if self.instance.pk and self.instance.is_closed:      # the cost is final once the goods are in stock
            for name in ("lc_usd", "exchange_rate", "lc_bdt"):
                self.fields[name].disabled = True

    def clean_lc_type(self):
        value = " ".join(self.cleaned_data["lc_type"].split()).upper()
        if not value:
            raise forms.ValidationError("Enter the type of L/C.")
        return value

    def clean_lc_no(self):
        value = self.cleaned_data["lc_no"].strip()
        clash = LetterOfCredit.objects.filter(company=self.company, lc_no__iexact=value).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("You already have an L/C with this number.")
        return value

    def _non_negative(self, name):
        value = self.cleaned_data.get(name)
        if value is None:
            return Decimal("0")
        if value < 0:
            raise forms.ValidationError("Can't be below zero.")
        return value

    clean_lc_usd = lambda self: self._non_negative("lc_usd")
    clean_exchange_rate = lambda self: self._non_negative("exchange_rate")
    clean_lc_bdt = lambda self: self._non_negative("lc_bdt")

    def clean(self):
        data = super().clean()
        usd, rate, bdt = data.get("lc_usd"), data.get("exchange_rate"), data.get("lc_bdt")
        if usd and rate and not bdt:           # BDT left empty: work it out from USD x rate
            data["lc_bdt"] = (usd * rate).quantize(Decimal("0.01"))
        return data


class ChargeTypeForm(forms.ModelForm):
    class Meta:
        model = ChargeType
        fields = ["name", "remarks", "is_active"]

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        clash = ChargeType.objects.filter(company=self.company, name__iexact=name).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("You already have a charge with this name.")
        return name


class ChargeTypeChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.name


class ChargeForm(forms.ModelForm):
    charge_type = ChargeTypeChoice(queryset=ChargeType.objects.none(), label="Charge")

    class Meta:
        model = LCCharge
        fields = ["charge_type", "amount", "date", "note"]
        labels = {"note": "Remarks"}
        widgets = {"date": DATE, "amount": forms.NumberInput(attrs={"step": "0.01", "min": "0.01"})}

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["charge_type"].queryset = ChargeType.objects.filter(company=company, is_active=True)
        self.fields["date"].input_formats = ["%Y-%m-%d", "%d/%m/%Y"]

    def clean_amount(self):
        value = self.cleaned_data["amount"]
        if value <= 0:
            raise forms.ValidationError("Enter an amount above zero.")
        return value


class ItemForm(forms.ModelForm):
    class Meta:
        model = LCItem
        fields = ["product_name", "quantity", "cost_price", "sell_price"]
        widgets = {"product_name": forms.TextInput(attrs={"autocomplete": "off", "placeholder": "Click for the products"}),
                   "quantity": forms.NumberInput(attrs={"min": "1", "step": "1"}),
                   "cost_price": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
                   "sell_price": forms.NumberInput(attrs={"min": "0", "step": "0.01"})}

    def clean_product_name(self):
        return " ".join(self.cleaned_data["product_name"].split())

    def clean_quantity(self):
        value = self.cleaned_data["quantity"]
        if value < 1:
            raise forms.ValidationError("Enter a quantity of at least 1.")
        return value

    def _price(self, name):
        value = self.cleaned_data.get(name)
        if value is not None and value < 0:
            raise forms.ValidationError("Can't be below zero.")
        return value

    clean_cost_price = lambda self: self._price("cost_price")
    clean_sell_price = lambda self: self._price("sell_price")
