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
