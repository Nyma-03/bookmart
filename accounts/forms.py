from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

from .models import Company, Profile, get_role

User = get_user_model()


class BuyerRegisterForm(UserCreationForm):
    name = forms.CharField(label="Shop / person name", max_length=120)
    phone = forms.CharField(max_length=20)
    email = forms.EmailField(required=False)
    address = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    class Meta:
        model = User
        fields = ("username",)


class EmployeeForm(UserCreationForm):
    name = forms.CharField(label="Full name", max_length=120)
    phone = forms.CharField(max_length=20, required=False)

    class Meta:
        model = User
        fields = ("username",)


class CompanyForm(forms.ModelForm):
    """Name, logo and wording. Used by the company owner for their own company and by the platform operator."""

    class Meta:
        model = Company
        fields = ["name", "tagline", "address", "phone", "logo", "item_singular", "item_plural", "detail_label"]
        labels = {"logo": "Logo (PNG or JPG)"}

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "size") and logo.size > 2 * 1024 * 1024:
            raise forms.ValidationError("Logo must be smaller than 2 MB.")
        return logo


class PlatformCompanyForm(CompanyForm):
    class Meta(CompanyForm.Meta):
        fields = ["name", "slug"] + CompanyForm.Meta.fields[1:]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slug"].required = False


class NewCompanyForm(PlatformCompanyForm):
    owner_name = forms.CharField(label="Owner's name", max_length=120)
    owner_username = forms.CharField(label="Owner's username", max_length=150)
    owner_phone = forms.CharField(label="Owner's phone", max_length=20, required=False)

    def clean_owner_username(self):
        name = self.cleaned_data["owner_username"].strip()
        if User.objects.filter(username__iexact=name).exists():
            raise forms.ValidationError("That username is taken. Pick another.")
        return name


class RoleLoginForm(AuthenticationForm):
    """Sign in as Owner / Employee / Buyer. The account must really be that kind of user."""
    CHOICES = [("owner", "Owner"), ("employee", "Employee"), ("buyer", "Buyer")]
    ROLE = {"owner": Profile.ADMIN, "employee": Profile.EMPLOYEE, "buyer": Profile.BUYER}
    login_as = forms.ChoiceField(choices=CHOICES, initial="owner", widget=forms.RadioSelect, label="Sign in as")

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.is_superuser:          # the platform operator can use any option
            return
        chosen = self.cleaned_data.get("login_as")
        if chosen not in self.ROLE:    # nothing/invalid chosen: the field's own error is shown
            raise forms.ValidationError("Choose how you are signing in: Owner, Employee or Buyer.", code="no_role")
        role = get_role(user)
        if role != self.ROLE[chosen]:
            mine = {v: k for k, v in self.ROLE.items()}[role]
            raise forms.ValidationError(f"This account is an {mine}, not a {chosen}. "
                                        f"Choose \"{mine.capitalize()}\" above and try again.", code="wrong_role")
