from django.conf import settings
from django.db import models, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.text import slugify


class Company(models.Model):
    """One business that rents the system. All of its data is tagged with it and never shown to anyone else."""
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=60, unique=True, blank=True,
                            help_text="Used in the buyer sign-up link: /join/<slug>/")
    tagline = models.CharField(max_length=120, blank=True)
    address = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    logo = models.ImageField(upload_to="company_logos/", blank=True, null=True)

    # What this business sells (a book shop says Book/Books, a stationery shop says Product/Products ...)
    item_singular = models.CharField("What do you sell? (one)", max_length=30, default="Product")
    item_plural = models.CharField("What do you sell? (many)", max_length=30, default="Products")
    detail_label = models.CharField("Extra detail label", max_length=30, default="Brand",
                                    help_text="e.g. Author, Brand, Company, Size")

    is_active = models.BooleanField(default=True)
    blocked_reason = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # running numbers, one set per company (INV-000001 exists in every company)
    inv_seq = models.PositiveIntegerField(default=0)
    pay_seq = models.PositiveIntegerField(default=0)
    pur_seq = models.PositiveIntegerField(default=0)
    vch_seq = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name)[:50] or "company"
            slug, n = base, 1
            while Company.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                n += 1
                slug = f"{base}-{n}"
            self.slug = slug
        self.item_singular = self.item_singular.strip() or "Product"
        self.item_plural = self.item_plural.strip() or "Products"
        super().save(*args, **kwargs)

    def next_number(self, kind):
        """Next running number for 'inv' / 'pay' / 'pur' / 'vch', unique inside this company."""
        field = {"inv": "inv_seq", "pay": "pay_seq", "pur": "pur_seq", "vch": "vch_seq"}[kind]
        with transaction.atomic():
            c = Company.objects.select_for_update().get(pk=self.pk)
            n = getattr(c, field) + 1
            Company.objects.filter(pk=self.pk).update(**{field: n})
        return n


class Profile(models.Model):
    ADMIN, EMPLOYEE, BUYER, PLATFORM = "admin", "employee", "buyer", "platform"
    ROLE_CHOICES = [(ADMIN, "Company owner"), (EMPLOYEE, "Employee"), (BUYER, "Buyer")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    company = models.ForeignKey(Company, null=True, blank=True, on_delete=models.PROTECT, related_name="profiles")
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default=BUYER)
    phone = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return f"{self.user.username} ({self.get_role_display()})"


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.create(user=instance, role=Profile.BUYER)


def get_role(user):
    """Superusers are the platform operator (you). Everyone else has a role inside one company."""
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return Profile.PLATFORM
    profile = getattr(user, "profile", None)
    return profile.role if profile else Profile.BUYER
