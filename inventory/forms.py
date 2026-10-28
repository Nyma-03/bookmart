from django import forms

from .models import Book


class BookForm(forms.ModelForm):
    class Meta:
        model = Book
        fields = ["title", "author", "cost_price", "sell_price", "stock", "low_stock_level", "is_active"]
        labels = {"stock": "Quantity in stock", "is_active": "Show in billing"}

    def __init__(self, *args, company=None, can_see_cost=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["title"].label = "Name"
        if company:
            self.fields["author"].label = company.detail_label
        if not can_see_cost:
            del self.fields["cost_price"]

    def _not_negative(self, name):
        value = self.cleaned_data.get(name)
        if value is not None and value < 0:
            raise forms.ValidationError("Can't be below zero.")
        return value

    def clean_sell_price(self):
        return self._not_negative("sell_price")

    def clean_cost_price(self):
        return self._not_negative("cost_price")
