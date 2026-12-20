from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Company, Profile
from chat.models import Thread
from clients.models import Client
from inventory.models import Book, StockMovement
from inventory.services import change_stock
from sales.models import Invoice, Payment
from sales.services import client_balance, confirm_invoice, receive_payment, replace_items
from suppliers.models import Purchase, Supplier
from suppliers.services import confirm_purchase, pay_supplier, replace_items as replace_p, supplier_balance

User = get_user_model()


def make_user(username, company, role, password="pw12345678"):
    u = User.objects.create_user(username, password=password)
    u.profile.company, u.profile.role = company, role
    u.profile.save()
    return u


class World:
    """One company with an owner, an employee, two books and two clients."""

    def build(self, name, prefix):
        co = Company.objects.create(name=name, item_singular="Book", item_plural="Books", detail_label="Author")
        owner = make_user(f"{prefix}owner", co, Profile.ADMIN)
        emp = make_user(f"{prefix}emp", co, Profile.EMPLOYEE)
        book = Book.objects.create(company=co, title=f"{name} Book A", cost_price=100, sell_price=130, stock=0)
        change_stock(book.pk, 2000, StockMovement.OPENING, "", owner)
        book2 = Book.objects.create(company=co, title=f"{name} Book B", cost_price=150, sell_price=190, stock=500)
        c1 = Client.objects.create(company=co, name=f"{name} Rahim")
        c2 = Client.objects.create(company=co, name=f"{name} Karim")
        sup = Supplier.objects.create(company=co, name=f"{name} Supplier")
        return co, owner, emp, book, book2, c1, c2, sup


class Base(TestCase):
    def setUp(self):
        self.platform = User.objects.create_superuser("platform", password="pw12345678")
        (self.co, self.owner, self.emp, self.book, self.book2,
         self.rahim, self.karim, self.sup) = World().build("Alpha", "a_")

    def bill(self, client, lines, ptype="credit", paid=0, discount=0, date=None):
        inv = Invoice.objects.create(company=client.company, client=client, payment_type=ptype,
                                     date=date or timezone.localdate())
        replace_items(inv, lines, D(discount))
        return confirm_invoice(inv, D(paid), "cash", self.owner)


class StockAndSales(Base):
    def test_stock_value(self):
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock_value, D("200000"))

    def test_draft_does_not_touch_stock_confirm_does(self):
        inv = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(inv, [(self.book, 20, D("130"))], D("0"))
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 2000)
        confirm_invoice(inv, D("1000"), "cash", self.owner)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1980)

    def test_credit_sale_creates_receivable_and_receipt(self):
        inv = self.bill(self.rahim, [(self.book, 20, D("100")), (self.book2, 10, D("150"))], paid=2000)
        self.assertEqual((inv.total, inv.due, inv.payment_status), (D("3500"), D("1500"), "Partial"))
        self.assertEqual(client_balance(self.rahim), D("1500"))
        pay = Payment.objects.get(client=self.rahim)
        self.assertEqual((pay.amount, pay.balance_before, pay.balance_after), (D("2000"), D("3500"), D("1500")))
        self.assertTrue(inv.number.startswith("INV-") and pay.receipt_no.startswith("PAY-"))

    def test_cash_sale_is_paid_in_full(self):
        inv = self.bill(self.rahim, [(self.book, 2, D("130"))], ptype="cash", paid=0)
        self.assertEqual((inv.paid, inv.due, inv.payment_status), (D("260"), D("0"), "Paid"))

    def test_later_payment_goes_oldest_first(self):
        i1 = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        i2 = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        pay = receive_payment(self.rahim, D("1500"), timezone.localdate(), "cash", "", self.owner)
        i1.refresh_from_db(); i2.refresh_from_db()
        self.assertEqual((i1.paid, i2.paid), (D("1000"), D("500")))
        self.assertEqual((pay.allocations.count(), pay.balance_after), (2, D("500")))

    def test_cannot_overpay_or_oversell(self):
        self.bill(self.rahim, [(self.book, 1, D("100"))], paid=0)
        with self.assertRaises(ValidationError):
            receive_payment(self.rahim, D("101"), timezone.localdate(), "cash", "", self.owner)
        inv = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(inv, [(self.book, 5000, D("1"))], D("0"))
        with self.assertRaises(ValidationError):
            confirm_invoice(inv, D("0"), "cash", self.owner)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1999)

    def test_book_edit_logs_movement(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("edit_book", args=[self.book2.pk]),
                         {"title": "B", "author": "", "cost_price": "150", "sell_price": "190",
                          "stock": "480", "low_stock_level": "10", "is_active": "on"})
        self.book2.refresh_from_db()
        self.assertEqual(self.book2.stock, 480)
        self.assertEqual(self.book2.movements.first().change, -20)


class Purchases(Base):
    def test_purchase_raises_stock_averages_cost_and_creates_payable(self):
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(self.book, 500, D("112"))])
        confirm_purchase(p, D("6000"), "bank", self.owner)
        self.book.refresh_from_db()
        self.assertEqual((self.book.stock, self.book.cost_price), (2500, D("102.40")))
        self.assertEqual(supplier_balance(self.sup), D("50000"))
        pay_supplier(self.sup, D("20000"), timezone.localdate(), "cash", "", self.owner)
        self.assertEqual(supplier_balance(self.sup), D("30000"))


class Access(Base):
    def test_buyer_sees_only_own_bills(self):
        user = make_user("rahim", self.co, Profile.BUYER)
        self.rahim.user = user
        self.rahim.save()
        mine = self.bill(self.rahim, [(self.book, 1, D("100"))])
        theirs = self.bill(self.karim, [(self.book, 1, D("100"))])
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("portal_invoice", args=[mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("portal_invoice", args=[theirs.pk])).status_code, 404)
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("portal_home"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("stock_list")), reverse("portal_home"), fetch_redirect_response=False)

    def test_employee_cannot_open_owner_pages(self):
        self.client.force_login(self.emp)
        for name in ("payable", "reports", "team", "company_settings"):
            self.assertRedirects(self.client.get(reverse(name)), reverse("dashboard"), fetch_redirect_response=False, msg_prefix=name)
        for name in ("dashboard", "stock_list", "create_sale", "receivable", "client_list",
                     "supplier_list", "purchase_list", "purchase_create"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertNotContains(self.client.get(reverse("stock_list")), "Cost price")

    def test_employee_sees_purchases_and_suppliers_in_the_menu_but_not_payable(self):
        self.client.force_login(self.emp)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("purchase_list"), html)
        self.assertIn(reverse("supplier_list"), html)
        self.assertNotIn(reverse("payable"), html)

    def test_company_people_cannot_open_platform_pages(self):
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse("platform_home")), reverse("dashboard"), fetch_redirect_response=False)

    def test_platform_operator_has_no_company_pages(self):
        self.client.force_login(self.platform)
        self.assertEqual(self.client.get(reverse("platform_home")).status_code, 200)
        self.assertRedirects(self.client.get(reverse("stock_list")), reverse("platform_home"), fetch_redirect_response=False)

    def test_anonymous_goes_to_login(self):
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/accounts/login/", r.url)

    def test_join_link_creates_client_in_that_company(self):
        r = self.client.post(reverse("join", args=[self.co.slug]), {
            "name": "New Shop", "phone": "017", "email": "", "address": "",
            "username": "newshop", "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"})
        self.assertRedirects(r, reverse("portal_home"), fetch_redirect_response=False)
        c = Client.objects.get(name="New Shop")
        self.assertEqual((c.company, c.self_registered, c.user.profile.role), (self.co, True, Profile.BUYER))
        self.assertEqual(c.user.profile.company, self.co)


class Forms(Base):
    def test_create_and_confirm_sale_through_the_form(self):
        self.client.force_login(self.emp)
        r = self.client.post(reverse("create_sale"), {
            "client": self.rahim.pk, "date": timezone.localdate().isoformat(), "payment_type": "credit",
            "discount": "0", "paid": "2000", "method": "cash", "action": "confirm",
            "book": [self.book.pk, self.book2.pk], "qty": ["20", "10"], "price": ["100", "150"]})
        inv = Invoice.objects.get()
        self.assertRedirects(r, reverse("invoice_detail", args=[inv.pk]), fetch_redirect_response=False)
        self.assertEqual((inv.total, inv.paid, inv.status, inv.company), (D("3500"), D("2000"), "confirmed", self.co))
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 1980)

    def test_bad_form_keeps_everything_unchanged(self):
        self.client.force_login(self.emp)
        r = self.client.post(reverse("create_sale"), {
            "client": self.rahim.pk, "payment_type": "cash", "discount": "0", "action": "confirm",
            "book": [self.book.pk], "qty": ["99999"], "price": ["100"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Invoice.objects.count(), 0)
        self.book.refresh_from_db()
        self.assertEqual(self.book.stock, 2000)

    def test_period_filter(self):
        old = self.bill(self.rahim, [(self.book, 1, D("100"))], date=timezone.localdate() - timezone.timedelta(days=40))
        new = self.bill(self.rahim, [(self.book, 1, D("100"))])
        self.client.force_login(self.owner)
        r = self.client.get(reverse("sales_list"), {"period": "15"})
        self.assertContains(r, new.number)
        self.assertNotContains(r, old.number)
        d = (timezone.localdate() - timezone.timedelta(days=45)).isoformat()
        e = (timezone.localdate() - timezone.timedelta(days=35)).isoformat()
        r = self.client.get(reverse("sales_list"), {"from": d, "to": e})
        self.assertContains(r, old.number)
        self.assertNotContains(r, new.number)


class Chat(Base):
    def test_threads_are_private(self):
        self.client.force_login(self.emp)
        self.assertEqual(self.client.get(reverse("chat")).status_code, 200)
        mine = Thread.objects.get(user=self.emp)
        self.assertEqual(self.client.post(reverse("chat_send", args=[mine.pk]), {"body": "Help please"}).status_code, 200)
        buyer = make_user("b", self.co, Profile.BUYER)
        self.client.force_login(buyer)
        self.assertEqual(self.client.get(reverse("chat_poll", args=[mine.pk])).status_code, 404)
        self.client.force_login(self.owner)
        self.assertEqual(len(self.client.get(reverse("chat_poll", args=[mine.pk])).json()["messages"]), 1)


class BulkStockEdit(Base):
    def test_owner_edits_all_values_in_the_list(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("stock_bulk_save"), {
            f"stock_{self.book.pk}": "1500", f"cost_{self.book.pk}": "105", f"sell_{self.book.pk}": "140"})
        self.book.refresh_from_db()
        self.assertEqual((self.book.stock, self.book.cost_price, self.book.sell_price), (1500, D("105"), D("140")))

    def test_employee_cannot_change_cost(self):
        self.client.force_login(self.emp)
        self.client.post(reverse("stock_bulk_save"), {f"stock_{self.book.pk}": "1990", f"cost_{self.book.pk}": "1",
                                                      f"sell_{self.book.pk}": "135"})
        self.book.refresh_from_db()
        self.assertEqual((self.book.stock, self.book.cost_price, self.book.sell_price), (1990, D("100"), D("135")))


class EveryPageRenders(Base):
    def setUp(self):
        super().setUp()
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(self.book, 10, D("100"))])
        self.purchase = confirm_purchase(p, D("400"), "cash", self.owner)
        self.inv = self.bill(self.rahim, [(self.book, 3, D("130"))], paid=100)
        self.draft = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(self.draft, [(self.book, 1, D("130"))], D("0"))
        self.pay = Payment.objects.first()

    def test_owner_pages(self):
        self.client.force_login(self.owner)
        pages = [("dashboard", []), ("reports", []), ("stock_list", []), ("add_book", []), ("edit_book", [self.book.pk]),
                 ("create_sale", []), ("sales_list", []), ("invoice_detail", [self.inv.pk]), ("invoice_detail", [self.draft.pk]),
                 ("edit_invoice", [self.draft.pk]), ("payment_list", []), ("payment_detail", [self.pay.pk]),
                 ("client_list", []), ("client_add", []), ("client_detail", [self.rahim.pk]), ("client_receive", [self.rahim.pk]),
                 ("receivable", []), ("payable", []), ("supplier_list", []), ("supplier_detail", [self.sup.pk]),
                 ("supplier_pay", [self.sup.pk]), ("purchase_list", []), ("purchase_create", []),
                 ("purchase_detail", [self.purchase.pk]), ("team", []), ("team_add", []), ("chat", []), ("company_settings", [])]
        for name, args in pages:
            for q in ({}, {"period": "7"}, {"period": "all"}, {"from": "2020-01-01", "to": "2030-01-01"}):
                self.assertEqual(self.client.get(reverse(name, args=args), q).status_code, 200, f"{name} {q}")

    def test_buyer_pages(self):
        u = make_user("rb", self.co, Profile.BUYER)
        self.rahim.user = u
        self.rahim.save()
        self.client.force_login(u)
        for name, args in [("portal_home", []), ("portal_payments", []), ("portal_invoice", [self.inv.pk]),
                           ("portal_receipt", [self.pay.pk]), ("chat", [])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)

    def test_platform_pages(self):
        self.client.force_login(self.platform)
        for name, args in [("platform_home", []), ("platform_company_add", []), ("platform_company_edit", [self.co.pk])]:
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 200, name)


# ======================= multi-company =======================
class Isolation(TestCase):
    """Company B must never see, open, change or use anything that belongs to Company A."""

    def setUp(self):
        self.platform = User.objects.create_superuser("platform", password="pw12345678")
        w = World()
        (self.a, self.a_owner, self.a_emp, self.a_book, self.a_book2, self.a_c1, self.a_c2, self.a_sup) = w.build("Alpha", "a_")
        (self.b, self.b_owner, self.b_emp, self.b_book, self.b_book2, self.b_c1, self.b_c2, self.b_sup) = w.build("Bravo", "b_")
        inv = Invoice.objects.create(company=self.a, client=self.a_c1)
        replace_items(inv, [(self.a_book, 2, D("130"))], D("0"))
        self.a_inv = confirm_invoice(inv, D("100"), "cash", self.a_owner)
        self.a_pay = Payment.objects.get(company=self.a)
        p = Purchase.objects.create(company=self.a, supplier=self.a_sup)
        replace_p(p, [(self.a_book, 5, D("100"))])
        self.a_pur = confirm_purchase(p, D("100"), "cash", self.a_owner)
        self.a_thread = Thread.objects.create(user=self.a_emp)

    def test_other_companys_objects_are_404(self):
        self.client.force_login(self.b_owner)
        urls = [reverse("edit_book", args=[self.a_book.pk]), reverse("client_detail", args=[self.a_c1.pk]),
                reverse("client_edit", args=[self.a_c1.pk]), reverse("client_receive", args=[self.a_c1.pk]),
                reverse("invoice_detail", args=[self.a_inv.pk]), reverse("payment_detail", args=[self.a_pay.pk]),
                reverse("supplier_detail", args=[self.a_sup.pk]), reverse("supplier_edit", args=[self.a_sup.pk]),
                reverse("supplier_pay", args=[self.a_sup.pk]), reverse("purchase_detail", args=[self.a_pur.pk]),
                reverse("chat_poll", args=[self.a_thread.pk])]
        for u in urls:
            self.assertEqual(self.client.get(u).status_code, 404, u)
        for u in (reverse("client_login", args=[self.a_c1.pk]), reverse("confirm_draft", args=[self.a_inv.pk]),
                  reverse("delete_draft", args=[self.a_inv.pk]), reverse("platform_company_block", args=[self.a.pk])):
            self.assertIn(self.client.post(u).status_code, (302, 404), u)
        self.a_inv.refresh_from_db()
        self.assertEqual(self.a_inv.status, "confirmed")
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)

    def test_lists_only_show_own_data(self):
        self.client.force_login(self.b_owner)
        for name in ("stock_list", "client_list", "sales_list", "payment_list", "supplier_list", "purchase_list",
                     "receivable", "payable", "dashboard", "reports", "team", "chat"):
            r = self.client.get(reverse(name), {"period": "all"})
            self.assertEqual(r.status_code, 200, name)
            for secret in ("Alpha", self.a_inv.number if False else "Alpha Book A"):
                self.assertNotContains(r, secret, msg_prefix=name)

    def test_cannot_sell_or_pay_with_other_companys_records(self):
        self.client.force_login(self.b_owner)
        r = self.client.post(reverse("create_sale"), {
            "client": self.a_c1.pk, "payment_type": "cash", "discount": "0", "action": "confirm",
            "book": [self.b_book.pk], "qty": ["1"], "price": ["10"]})
        self.assertEqual(r.status_code, 200)  # refused: client belongs to Alpha
        r = self.client.post(reverse("create_sale"), {
            "client": self.b_c1.pk, "payment_type": "cash", "discount": "0", "action": "confirm",
            "book": [self.a_book.pk], "qty": ["1"], "price": ["10"]})
        self.assertEqual(r.status_code, 200)  # refused: book belongs to Alpha
        self.assertEqual(Invoice.objects.filter(company=self.b).count(), 0)
        self.a_book.refresh_from_db()
        self.assertEqual(self.a_book.stock, 2003)

    def test_bulk_stock_save_ignores_other_companys_books(self):
        self.client.force_login(self.b_owner)
        self.client.post(reverse("stock_bulk_save"), {f"stock_{self.a_book.pk}": "1", f"sell_{self.a_book.pk}": "1"})
        self.a_book.refresh_from_db()
        self.assertEqual((self.a_book.stock, self.a_book.sell_price), (2003, D("130")))

    def test_numbers_are_per_company(self):
        inv = Invoice.objects.create(company=self.b, client=self.b_c1)
        self.assertEqual(inv.number, "INV-000001")
        self.assertEqual(self.a_inv.number, "INV-000001")
        self.assertEqual(Invoice.objects.filter(number="INV-000001").count(), 2)

    def test_team_and_chat_are_company_scoped(self):
        self.client.force_login(self.b_owner)
        self.assertEqual(self.client.post(reverse("team_toggle", args=[self.a_emp.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("chat_start"), {"user": self.a_emp.pk}).status_code, 404)
        self.client.force_login(self.a_owner)
        self.assertContains(self.client.get(reverse("team")), "a_emp")

    def test_buyer_of_one_company_cannot_see_other(self):
        u = make_user("buyer_b", self.b, Profile.BUYER)
        self.b_c1.user = u
        self.b_c1.save()
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("portal_invoice", args=[self.a_inv.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("portal_receipt", args=[self.a_pay.pk])).status_code, 404)

    def test_join_link_is_per_company_and_blocked_company_rejects(self):
        self.b.is_active = False
        self.b.save()
        self.assertEqual(self.client.get(reverse("join", args=[self.b.slug])).status_code, 404)
        self.assertEqual(self.client.get(reverse("join", args=[self.a.slug])).status_code, 200)


class BlockingAndBranding(TestCase):
    def setUp(self):
        self.platform = User.objects.create_superuser("platform", password="pw12345678")
        (self.co, self.owner, self.emp, *_rest) = World().build("Alpha", "a_")

    def test_blocking_signs_everyone_out_and_unblocking_restores(self):
        self.client.force_login(self.platform)
        self.client.post(reverse("platform_company_block", args=[self.co.pk]), {"reason": "Unpaid subscription"})
        self.co.refresh_from_db()
        self.assertFalse(self.co.is_active)
        for user in (self.owner, self.emp):
            self.client.force_login(user)
            r = self.client.get(reverse("dashboard"))
            self.assertRedirects(r, reverse("login"), fetch_redirect_response=False)
            self.assertNotIn("_auth_user_id", self.client.session)
        r = self.client.post(reverse("login"), {"username": "a_owner", "password": "pw12345678"}, follow=True)
        self.assertContains(r, "suspended")
        self.client.force_login(self.platform)
        self.client.post(reverse("platform_company_block", args=[self.co.pk]))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_data_survives_blocking(self):
        n = Book.objects.filter(company=self.co).count()
        self.client.force_login(self.platform)
        self.client.post(reverse("platform_company_block", args=[self.co.pk]))
        self.assertEqual(Book.objects.filter(company=self.co).count(), n)

    def test_platform_creates_company_with_owner_login(self):
        self.client.force_login(self.platform)
        r = self.client.post(reverse("platform_company_add"), {
            "name": "Green Pharmacy", "slug": "", "tagline": "", "address": "Dhaka", "phone": "", "item_singular": "Medicine",
            "item_plural": "Medicines", "detail_label": "Company", "owner_name": "Dr. Green", "owner_username": "green",
            "owner_phone": ""})
        self.assertRedirects(r, reverse("platform_home"), fetch_redirect_response=False)
        c = Company.objects.get(name="Green Pharmacy")
        self.assertEqual(c.slug, "green-pharmacy")
        owner = User.objects.get(username="green")
        self.assertEqual((owner.profile.company, owner.profile.role), (c, Profile.ADMIN))
        # a company with its own wording
        self.client.force_login(owner)
        r = self.client.get(reverse("stock_list"))
        self.assertContains(r, "Medicines")
        self.assertNotContains(r, "Books")

    def test_wording_and_logo_show_up(self):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "red").save(buf, "PNG")
        self.client.force_login(self.owner)
        with override_settings(MEDIA_ROOT="/tmp/bm_media_test"):
            r = self.client.post(reverse("company_settings"), {
                "name": "Alpha Traders", "tagline": "Best prices", "address": "Dhaka", "phone": "017",
                "item_singular": "Toy", "item_plural": "Toys", "detail_label": "Brand",
                "logo": SimpleUploadedFile("logo.png", buf.getvalue(), content_type="image/png")})
            self.assertRedirects(r, reverse("company_settings"), fetch_redirect_response=False)
            page = self.client.get(reverse("stock_list"))
        self.assertContains(page, "Alpha Traders")
        self.assertContains(page, "Toys")
        self.assertContains(page, "company_logos/logo")

    def test_oversized_or_fake_logo_rejected(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("company_settings"), {
            "name": "Alpha", "item_singular": "Book", "item_plural": "Books", "detail_label": "Author",
            "logo": SimpleUploadedFile("evil.png", b"not an image", content_type="image/png")})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "valid image")


class LoginAsAndPwa(Base):
    def login(self, username, as_):
        return self.client.post(reverse("login"), {"username": username, "password": "pw12345678", "login_as": as_}, follow=True)

    def test_employee_can_sign_in_as_employee(self):
        r = self.login("a_emp", "employee")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.emp.pk)
        self.assertContains(r, "Dashboard")

    def test_wrong_role_choice_is_refused_with_a_clear_message(self):
        r = self.login("a_emp", "owner")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(r, "This account is an employee")
        self.login("a_owner", "employee")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(int(self.login("a_owner", "owner") and self.client.session["_auth_user_id"]), self.owner.pk)

    def test_platform_operator_can_sign_in(self):
        self.login("platform", "owner")
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.platform.pk)

    def test_manifest_icon_and_service_worker(self):
        self.client.force_login(self.owner)
        m = self.client.get(reverse("manifest")).json()
        self.assertEqual((m["name"], m["display"]), ("Alpha", "standalone"))
        icon = self.client.get(m["icons"][0]["src"])
        self.assertEqual((icon.status_code, icon["Content-Type"]), (200, "image/png"))
        self.assertTrue(icon.content.startswith(b"\x89PNG"))
        sw = self.client.get(reverse("sw"))
        self.assertEqual(sw["Service-Worker-Allowed"], "/")
        self.assertIn("javascript", sw["Content-Type"])
        self.assertIn("navigate", sw.content.decode())
        self.assertEqual(self.client.get(reverse("offline")).status_code, 200)
        self.assertEqual(self.client.get("/pwa/icon/0/999.png").status_code, 404)

    def test_login_without_a_role_choice_does_not_crash(self):
        r = self.client.post(reverse("login"), {"username": "a_emp", "password": "pw12345678"})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


class BillMessages(Base):
    def test_phone_normalising(self):
        from sales.messaging import normalize_phone
        for raw, want in [("01712345678", "8801712345678"), ("+880 1712-345678", "8801712345678"),
                          ("8801712345678", "8801712345678"), ("1712345678", "8801712345678"),
                          ("0044 7700 900123", "447700900123"), ("", ""), ("abc", ""), ("12", "")]:
            self.assertEqual(normalize_phone(raw), want, raw)

    def test_partly_paid_message(self):
        from sales.messaging import build_bill_message
        self.rahim.phone = "01712345678"
        self.rahim.save()
        inv = self.bill(self.rahim, [(self.book, 20, D("100")), (self.book2, 10, D("150"))], paid=2000)
        text = build_bill_message(inv)
        for want in ("Dear Alpha Rahim,", "Thank you for shopping at Alpha.", inv.number,
                     "Total: Tk 3,500", "Paid: Tk 2,000", "Due: Tk 1,500", "Status: Partly paid"):
            self.assertIn(want, text)
        self.assertNotIn("Paid in full", text)

    def test_paid_in_full_and_unpaid(self):
        from sales.messaging import build_bill_message
        full = self.bill(self.karim, [(self.book, 1, D("130"))], ptype="cash", paid=130)
        t = build_bill_message(full)
        self.assertIn("Status: Paid in full", t)
        self.assertNotIn("Due:", t)
        unpaid = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        self.assertIn("Status: Unpaid", build_bill_message(unpaid))

    def test_card_has_links_for_confirmed_bill_with_phone(self):
        self.rahim.phone = "01712345678"
        self.rahim.save()
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        self.client.force_login(self.emp)
        html = self.client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
        self.assertIn("https://wa.me/8801712345678?text=", html)
        self.assertIn("sms:+8801712345678?body=", html)
        self.assertIn("Send this bill to the customer", html)

    def test_card_without_phone_offers_copy_only(self):
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        self.client.force_login(self.owner)
        html = self.client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
        self.assertNotIn("wa.me", html)
        self.assertIn("no usable phone number or email", html)
        self.assertNotIn('href="mailto:', html)
        self.assertIn("Copy message", html)

    def test_draft_has_no_send_card(self):
        draft = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(draft, [(self.book, 1, D("130"))], D("0"))
        self.client.force_login(self.owner)
        html = self.client.get(reverse("invoice_detail", args=[draft.pk])).content.decode()
        self.assertNotIn("Send this bill", html)

    def test_email_button_for_client_with_email_only(self):
        self.rahim.email = "rahim@example.com"
        self.rahim.save()
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        self.client.force_login(self.owner)
        html = self.client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
        self.assertIn("mailto:rahim@example.com?subject=Your%20bill%20" + inv.number, html)
        self.assertIn("Send by email", html)
        self.assertNotIn("wa.me", html)

    def test_email_link_helper(self):
        from sales.messaging import email_link
        link = email_link("a@b.com", "Hi there", "Line one\nLine two")
        self.assertEqual(link, "mailto:a@b.com?subject=Hi%20there&body=Line%20one%0D%0ALine%20two")
        self.assertEqual(email_link("", "s", "t"), "")
        self.assertEqual(email_link("not-an-email", "s", "t"), "")


@override_settings(EMAIL_ENABLED=True, EMAIL_HOST_USER="bills@example.com", DEFAULT_FROM_EMAIL="bills@example.com")
class BillEmailNow(Base):
    def setUp(self):
        super().setUp()
        self.rahim.email = "rahim@example.com"
        self.rahim.save()
        self.inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=50)

    def post(self, user=None, pk=None, **data):
        self.client.force_login(user or self.emp)
        return self.client.post(reverse("invoice_email", args=[pk or self.inv.pk]), data, follow=True)

    def test_button_shown_and_email_sent(self):
        from django.core import mail
        self.client.force_login(self.emp)
        html = self.client.get(reverse("invoice_detail", args=[self.inv.pk])).content.decode()
        self.assertIn("Send email now", html)
        r = self.post(body="Edited text for you")
        self.assertContains(r, "emailed to rahim@example.com")
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ["rahim@example.com"])
        self.assertEqual(m.subject, f"Your bill {self.inv.number} from Alpha")
        self.assertEqual(m.body, "Edited text for you")
        self.assertIn("Alpha", m.from_email)

    def test_default_text_used_when_body_blank(self):
        from django.core import mail
        self.post(body="")
        self.assertIn("Status: Partly paid", mail.outbox[0].body)

    def test_no_email_address(self):
        from django.core import mail
        inv = self.bill(self.karim, [(self.book, 1, D("130"))], paid=0)
        r = self.post(pk=inv.pk)
        self.assertContains(r, "has no email address")
        self.assertEqual(len(mail.outbox), 0)

    def test_draft_cannot_be_emailed(self):
        from django.core import mail
        draft = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(draft, [(self.book, 1, D("130"))], D("0"))
        r = self.post(pk=draft.pk)
        self.assertContains(r, "Only a confirmed bill")
        self.assertEqual(len(mail.outbox), 0)

    def test_other_company_gets_404(self):
        from django.core import mail
        _, _, other_emp, *_ = World().build("Beta", "b_")
        self.client.force_login(other_emp)
        r = self.client.post(reverse("invoice_email", args=[self.inv.pk]))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_failure_is_handled(self):
        from unittest import mock
        with mock.patch("sales.views.send_bill_email", side_effect=OSError("network down")):
            r = self.post()
        self.assertContains(r, "could not be sent right now")

    @override_settings(EMAIL_ENABLED=False)
    def test_falls_back_to_email_app_link_when_not_configured(self):
        from django.core import mail
        self.client.force_login(self.emp)
        html = self.client.get(reverse("invoice_detail", args=[self.inv.pk])).content.decode()
        self.assertNotIn("Send email now", html)
        self.assertIn('href="mailto:rahim@example.com', html)
        r = self.post()
        self.assertContains(r, "isn&#x27;t set up yet")
        self.assertEqual(len(mail.outbox), 0)


class EditAndDeleteConfirmedBill(Base):
    def edit(self, inv, lines, discount=0, extra=0, user=None):
        from sales.services import edit_confirmed_invoice
        return edit_confirmed_invoice(inv, inv.date, lines, D(discount), "", user or self.emp, extra_paid=D(extra))

    def stock(self, book):
        book.refresh_from_db()
        return book.stock

    def test_buyer_takes_two_less_on_a_paid_cash_bill(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], ptype="cash", paid=1000)
        self.assertEqual(self.stock(self.book), 1990)
        inv = self.edit(inv, [(self.book, 8, D("100"))])
        self.assertEqual(self.stock(self.book), 1992)                       # 2 back on the shelf
        self.assertEqual((inv.total, inv.paid, inv.due), (D("800"), D("800"), D("0")))
        refund = Payment.objects.get(client=self.rahim, amount__lt=0)
        self.assertEqual(refund.amount, D("-200"))
        self.assertEqual(client_balance(self.rahim), D("0"))
        self.assertEqual(sum(a.amount for a in inv.allocations.all()), D("800"))   # allocations still add up
        self.assertEqual(inv.edited_by, self.emp)
        self.assertEqual(self.book.movements.first().change, 2)

    def test_credit_bill_total_drops_but_still_above_paid(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=300)
        inv = self.edit(inv, [(self.book, 7, D("100"))])
        self.assertEqual((inv.total, inv.paid, inv.due), (D("700"), D("300"), D("400")))
        self.assertFalse(Payment.objects.filter(amount__lt=0).exists())
        self.assertEqual(client_balance(self.rahim), D("400"))

    def test_buying_more_takes_more_stock_and_can_take_extra_payment(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], ptype="cash", paid=1000)
        inv = self.edit(inv, [(self.book, 12, D("100"))], extra=200)
        self.assertEqual(self.stock(self.book), 1988)
        self.assertEqual((inv.total, inv.paid, inv.due), (D("1200"), D("1200"), D("0")))
        inv2 = self.bill(self.karim, [(self.book, 1, D("100"))], paid=0)
        inv2 = self.edit(inv2, [(self.book, 3, D("100"))])
        self.assertEqual(inv2.due, D("300"))                                  # left as due

    def test_not_enough_stock_changes_nothing(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        with self.assertRaises(ValidationError):
            self.edit(inv, [(self.book, 10, D("100")), (self.book2, 501, D("190"))])
        inv.refresh_from_db()
        self.assertEqual((inv.total, self.stock(self.book), self.stock(self.book2)), (D("1000"), 1990, 500))
        self.assertEqual(inv.items.count(), 1)

    def test_swap_items_and_discount(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        inv = self.edit(inv, [(self.book2, 4, D("190"))], discount=60)
        self.assertEqual((self.stock(self.book), self.stock(self.book2)), (2000, 496))
        self.assertEqual(inv.total, D("700"))
        self.assertEqual(inv.items.get().unit_cost, D("150"))                  # new item gets its own cost
        with self.assertRaises(ValidationError):
            self.edit(inv, [(self.book2, 1, D("190"))], discount=999)

    def test_unit_cost_of_kept_items_is_not_rewritten(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        Book.objects.filter(pk=self.book.pk).update(cost_price=D("120"))
        inv = self.edit(inv, [(self.book, 9, D("100"))])
        self.assertEqual(inv.items.get().unit_cost, D("100"))

    def test_delete_bill_restores_stock_refunds_and_drops_out_of_totals(self):
        from sales.services import cancel_invoice
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=400)
        inv, refunded = cancel_invoice(inv, self.owner)
        self.assertEqual((inv.status, refunded, inv.paid), ("cancelled", D("400"), D("0")))
        self.assertEqual(self.stock(self.book), 2000)
        self.assertEqual(client_balance(self.rahim), D("0"))
        self.assertEqual(self.rahim.total_billed, D("0"))
        self.assertEqual(sum(p.amount for p in Payment.objects.filter(client=self.rahim)), D("0"))
        with self.assertRaises(ValidationError):
            cancel_invoice(inv, self.owner)

    def test_draft_cannot_use_live_edit_or_cancel(self):
        from sales.services import cancel_invoice
        draft = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(draft, [(self.book, 1, D("130"))], D("0"))
        with self.assertRaises(ValidationError):
            self.edit(draft, [(self.book, 2, D("130"))])
        with self.assertRaises(ValidationError):
            cancel_invoice(draft, self.owner)

    def test_edit_page_and_post_through_the_view(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], ptype="cash", paid=1000)
        self.client.force_login(self.emp)
        url = reverse("edit_invoice", args=[inv.pk])
        html = self.client.get(url).content.decode()
        self.assertIn("Save changes", html)
        self.assertIn('data-live="1"', html)
        r = self.client.post(url, {"date": inv.date.isoformat(), "discount": "0", "note": "", "paid": "0",
                                   "book": [str(self.book.pk)], "qty": ["8"], "price": ["100"],
                                   "refund_method": "cash"}, follow=True)
        self.assertContains(r, "updated")
        inv.refresh_from_db()
        self.assertEqual((inv.total, inv.paid), (D("800"), D("800")))
        self.assertContains(r, "Edited by")

    def test_view_shows_stock_error_and_keeps_bill(self):
        inv = self.bill(self.rahim, [(self.book2, 10, D("190"))], paid=0)
        self.client.force_login(self.emp)
        r = self.client.post(reverse("edit_invoice", args=[inv.pk]), {
            "date": inv.date.isoformat(), "discount": "0", "paid": "0",
            "book": [str(self.book2.pk)], "qty": ["999"], "price": ["190"]})
        self.assertContains(r, "Not enough stock")
        inv.refresh_from_db()
        self.assertEqual(inv.total, D("1900"))

    def test_staff_can_delete_but_buyers_cannot(self):
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        url = reverse("delete_invoice", args=[inv.pk])
        self.client.force_login(make_user("a_buyer", self.co, Profile.BUYER))
        self.client.post(url)
        inv.refresh_from_db()
        self.assertEqual(inv.status, "confirmed")
        self.client.force_login(self.emp)
        r = self.client.post(url, follow=True)
        self.assertContains(r, "deleted")
        inv.refresh_from_db()
        self.assertEqual(inv.status, "cancelled")
        self.assertEqual(self.client.get(reverse("edit_invoice", args=[inv.pk]), follow=True).status_code, 200)
        self.assertContains(self.client.get(reverse("invoice_detail", args=[inv.pk])), "DELETED")

    def test_other_company_cannot_touch_the_bill(self):
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        _, b_owner, b_emp, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        for name in ("edit_invoice", "delete_invoice", "invoice_receipt"):
            r = self.client.post(reverse(name, args=[inv.pk])) if name == "delete_invoice" else self.client.get(reverse(name, args=[inv.pk]))
            self.assertEqual(r.status_code, 404, name)

    def test_small_receipt(self):
        inv = self.bill(self.rahim, [(self.book, 2, D("100"))], paid=50)
        self.client.force_login(self.emp)
        html = self.client.get(reverse("invoice_receipt", args=[inv.pk])).content.decode()
        self.assertIn("size: 80mm auto", html)
        self.assertIn(inv.number, html)
        self.assertIn("DUE", html)
        self.assertIn("size: 58mm auto", self.client.get(reverse("invoice_receipt", args=[inv.pk]) + "?w=58").content.decode())
        draft = Invoice.objects.create(company=self.co, client=self.rahim)
        replace_items(draft, [(self.book, 1, D("130"))], D("0"))
        self.assertEqual(self.client.get(reverse("invoice_receipt", args=[draft.pk])).status_code, 302)


class QuickAddFromBill(Base):
    def post(self, name, data, user=None):
        import json
        self.client.force_login(user or self.emp)
        return self.client.post(reverse(name), json.dumps(data), content_type="application/json")

    def test_new_client_created_for_this_company_only(self):
        r = self.post("client_quick_add", {"name": "Nasir", "phone": "01711111111"})
        j = r.json()
        self.assertTrue(j["ok"])
        c = Client.objects.get(pk=j["client"]["id"])
        self.assertEqual((c.company, c.name, c.phone), (self.co, "Nasir", "01711111111"))

    def test_same_name_different_phone_is_allowed_same_phone_is_caught(self):
        self.post("client_quick_add", {"name": "Nasir", "phone": "01711111111"})
        ok = self.post("client_quick_add", {"name": "Nasir", "phone": "01722222222"}).json()
        self.assertTrue(ok["ok"])
        dup = self.post("client_quick_add", {"name": "Someone else", "phone": "+880 1711-111111"}).json()
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["existing"]["name"], "Nasir")
        self.assertEqual(Client.objects.filter(company=self.co, name="Nasir").count(), 2)

    def test_phone_can_repeat_in_another_company(self):
        World().build("Beta", "b_")
        beta_emp = User.objects.get(username="b_emp")
        self.post("client_quick_add", {"name": "Nasir", "phone": "01711111111"})
        self.assertTrue(self.post("client_quick_add", {"name": "Nasir", "phone": "01711111111"}, user=beta_emp).json()["ok"])

    def test_client_needs_a_name(self):
        self.assertFalse(self.post("client_quick_add", {"name": " ", "phone": "0171"}).json()["ok"])

    def test_new_product_with_opening_stock(self):
        j = self.post("book_quick_add", {"title": "Pen", "author": "Matador", "sell_price": "12", "stock": "30"}, user=self.owner).json()
        self.assertTrue(j["ok"])
        b = Book.objects.get(pk=j["book"]["id"])
        self.assertEqual((b.company, b.stock, b.sell_price, b.is_active), (self.co, 30, D("12"), True))
        self.assertEqual(b.movements.get().reason, StockMovement.OPENING)
        self.assertEqual((j["book"]["price"], j["book"]["stock"]), ("12.00", 30))

    def test_employee_cannot_set_cost_price(self):
        j = self.post("book_quick_add", {"title": "Pen", "sell_price": "12", "cost_price": "9", "stock": "1"}).json()
        self.assertEqual(Book.objects.get(pk=j["book"]["id"]).cost_price, D("0"))

    def test_bad_product_data_is_refused(self):
        self.assertFalse(self.post("book_quick_add", {"title": "", "sell_price": "5", "stock": "1"}).json()["ok"])
        self.assertFalse(self.post("book_quick_add", {"title": "X", "sell_price": "-5", "stock": "1"}).json()["ok"])
        self.assertFalse(self.post("book_quick_add", {"title": "X", "sell_price": "5", "stock": "1.5"}).json()["ok"])

    def test_buyers_and_anonymous_cannot_use_them(self):
        self.assertEqual(self.client.post(reverse("client_quick_add")).status_code, 302)
        buyer = make_user("a_buyer", self.co, Profile.BUYER)
        self.client.force_login(buyer)
        self.assertEqual(self.client.post(reverse("book_quick_add")).status_code, 302)
        self.assertEqual(Book.objects.filter(company=self.co).count(), 2)

    def test_new_bill_page_has_the_finder_and_add_buttons(self):
        self.client.force_login(self.emp)
        html = self.client.get(reverse("create_sale")).content.decode()
        for want in ("clientSearch", "Search by name or phone number", "client_quick_add" if False else "/clients/quick-add/",
                     "bookNewOpen", "/inventory/quick-add/"):
            self.assertIn(want, html)

    def test_bill_can_be_made_for_a_client_created_on_the_spot(self):
        c = self.post("client_quick_add", {"name": "Walk In", "phone": "01733333333"}).json()["client"]
        r = self.client.post(reverse("create_sale"), {
            "client": c["id"], "date": timezone.localdate().isoformat(), "payment_type": "cash", "discount": "0",
            "paid": "0", "method": "cash", "action": "confirm",
            "book": [str(self.book.pk)], "qty": ["1"], "price": ["130"]}, follow=True)
        self.assertContains(r, "Sale confirmed")

    def test_sales_search_finds_phone_numbers(self):
        self.rahim.phone = "01712345678"
        self.rahim.save()
        inv = self.bill(self.rahim, [(self.book, 1, D("100"))], paid=0)
        self.client.force_login(self.emp)
        self.assertContains(self.client.get(reverse("sales_list") + "?q=0171234&period=all"), inv.number)
        self.assertNotContains(self.client.get(reverse("sales_list") + "?q=0199999&period=all"), inv.number)


class EditAndDeleteConfirmedPurchase(Base):
    def purchase(self, qty=500, cost="112", paid=0, book=None):
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(book or self.book, qty, D(cost))])
        return confirm_purchase(p, D(paid), "cash", self.owner)

    def edit(self, p, lines, extra=0):
        from suppliers.services import edit_confirmed_purchase
        return edit_confirmed_purchase(p, p.date, lines, "", self.owner, extra_paid=D(extra))

    def fresh(self, book):
        book.refresh_from_db()
        return book

    def test_receiving_fewer_lowers_stock_total_payable_and_corrects_cost(self):
        p = self.purchase(500, "112", paid=6000)             # stock 2500, avg cost 102.40, owes 50000
        p = self.edit(p, [(self.book, 400, D("112"))])
        b = self.fresh(self.book)
        self.assertEqual((b.stock, b.cost_price), (2400, D("102.00")))
        self.assertEqual((p.total, p.paid), (D("44800"), D("6000")))
        self.assertEqual(supplier_balance(self.sup), D("38800"))
        self.assertEqual(p.edited_by, self.owner)
        self.assertEqual(b.movements.first().change, -100)

    def test_total_below_paid_is_refunded_by_the_supplier(self):
        from suppliers.models import SupplierPayment
        p = self.purchase(10, "100", paid=1000)
        p = self.edit(p, [(self.book, 8, D("100"))])
        self.assertEqual((p.total, p.paid), (D("800"), D("800")))
        self.assertEqual(SupplierPayment.objects.get(amount__lt=0).amount, D("-200"))
        self.assertEqual(supplier_balance(self.sup), D("0"))
        self.assertEqual(sum(a.amount for a in p.allocations.all()), D("800"))

    def test_receiving_more_and_paying_the_difference(self):
        p = self.purchase(10, "100", paid=1000)
        p = self.edit(p, [(self.book, 12, D("100"))], extra=200)
        self.assertEqual((self.fresh(self.book).stock, p.total, p.paid), (2012, D("1200"), D("1200")))

    def test_cannot_take_back_books_that_were_already_sold(self):
        p = self.purchase(500, "112")                         # stock 2500
        self.bill(self.rahim, [(self.book, 2400, D("130"))])  # stock 100
        with self.assertRaises(ValidationError) as cm:
            self.edit(p, [(self.book, 300, D("112"))])
        self.assertIn("already been sold", str(cm.exception))
        p.refresh_from_db()
        self.assertEqual((p.total, self.fresh(self.book).stock, p.items.get().quantity), (D("56000"), 100, 500))

    def test_delete_purchase_takes_stock_back_refunds_and_restores_cost(self):
        from suppliers.services import cancel_purchase
        p = self.purchase(500, "112", paid=6000)
        p, refunded = cancel_purchase(p, self.owner)
        b = self.fresh(self.book)
        self.assertEqual((p.status, refunded, p.paid, b.stock, b.cost_price), ("cancelled", D("6000"), D("0"), 2000, D("100.00")))
        self.assertEqual(supplier_balance(self.sup), D("0"))
        self.assertEqual(self.sup.total_purchased, D("0"))
        with self.assertRaises(ValidationError):
            cancel_purchase(p, self.owner)

    def test_cannot_delete_purchase_whose_books_were_sold(self):
        from suppliers.services import cancel_purchase
        p = self.purchase(500, "112")
        self.bill(self.rahim, [(self.book, 2400, D("130"))])
        with self.assertRaises(ValidationError):
            cancel_purchase(p, self.owner)
        p.refresh_from_db()
        self.assertEqual(p.status, "confirmed")

    def test_draft_cannot_be_live_edited_or_cancelled(self):
        from suppliers.services import cancel_purchase
        d = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(d, [(self.book, 1, D("100"))])
        with self.assertRaises(ValidationError):
            self.edit(d, [(self.book, 2, D("100"))])
        with self.assertRaises(ValidationError):
            cancel_purchase(d, self.owner)

    def test_pages_and_post(self):
        p = self.purchase(10, "100", paid=1000)
        self.client.force_login(self.owner)
        url = reverse("purchase_edit", args=[p.pk])
        html = self.client.get(url).content.decode()
        self.assertIn("Save changes", html)
        self.assertIn('data-live="1"', html)
        r = self.client.post(url, {"date": p.date.isoformat(), "note": "", "paid": "0", "refund_method": "cash",
                                   "book": [str(self.book.pk)], "qty": ["8"], "price": ["100"]}, follow=True)
        self.assertContains(r, "updated")
        p.refresh_from_db()
        self.assertEqual((p.total, p.paid), (D("800"), D("800")))
        self.assertContains(r, "Edited by")
        r = self.client.post(reverse("purchase_cancel", args=[p.pk]), follow=True)
        self.assertContains(r, "deleted")
        self.assertContains(self.client.get(reverse("purchase_detail", args=[p.pk])), "DELETED")
        self.assertEqual(self.client.get(url, follow=True).status_code, 200)   # redirected with a message, no crash

    def test_stock_error_is_shown_and_nothing_changes(self):
        p = self.purchase(500, "112")
        self.bill(self.rahim, [(self.book, 2400, D("130"))])
        self.client.force_login(self.owner)
        r = self.client.post(reverse("purchase_edit", args=[p.pk]), {
            "date": p.date.isoformat(), "paid": "0", "book": [str(self.book.pk)], "qty": ["300"], "price": ["112"]})
        self.assertContains(r, "already been sold")
        p.refresh_from_db()
        self.assertEqual(p.total, D("56000"))

    def test_employee_can_edit_print_and_delete_but_buyers_and_other_companies_cannot(self):
        p = self.purchase(10, "100", paid=300)
        buyer = make_user("a_buyer", self.co, Profile.BUYER)
        self.client.force_login(buyer)
        for name in ("purchase_edit", "purchase_receipt"):
            self.assertEqual(self.client.get(reverse(name, args=[p.pk])).status_code, 302, name)
        self.client.post(reverse("purchase_cancel", args=[p.pk]))
        p.refresh_from_db()
        self.assertEqual(p.status, "confirmed")
        self.client.force_login(self.emp)
        for name in ("purchase_edit", "purchase_receipt"):
            self.assertEqual(self.client.get(reverse(name, args=[p.pk])).status_code, 200, name)
        r = self.client.post(reverse("purchase_edit", args=[p.pk]), {
            "date": p.date.isoformat(), "paid": "0", "refund_method": "cash",
            "book": [str(self.book.pk)], "qty": ["8"], "price": ["100"]}, follow=True)
        self.assertContains(r, "updated")
        r = self.client.post(reverse("purchase_cancel", args=[p.pk]), follow=True)
        self.assertContains(r, "deleted")
        p.refresh_from_db()
        self.assertEqual((p.status, p.edited_by), ("cancelled", self.emp))
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        for name in ("purchase_edit", "purchase_receipt"):
            self.assertEqual(self.client.get(reverse(name, args=[p.pk])).status_code, 404, name)
        self.assertEqual(self.client.post(reverse("purchase_cancel", args=[p.pk])).status_code, 404)

    def test_small_voucher(self):
        p = self.purchase(10, "100", paid=300)
        self.client.force_login(self.owner)
        html = self.client.get(reverse("purchase_receipt", args=[p.pk])).content.decode()
        for want in ("size: 80mm auto", p.number, "PURCHASE VOUCHER", "STILL OWED", self.sup.name):
            self.assertIn(want, html)
        self.assertIn("size: 58mm auto", self.client.get(reverse("purchase_receipt", args=[p.pk]) + "?w=58").content.decode())
        d = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(d, [(self.book, 1, D("100"))])
        self.assertEqual(self.client.get(reverse("purchase_receipt", args=[d.pk])).status_code, 302)


class QuickAddFromPurchase(Base):
    def post(self, name, data, user=None):
        import json
        self.client.force_login(user or self.owner)
        return self.client.post(reverse(name), json.dumps(data), content_type="application/json")

    def test_new_supplier(self):
        j = self.post("supplier_quick_add", {"name": "Nur Traders", "phone": "01911111111"}).json()
        self.assertTrue(j["ok"])
        s = Supplier.objects.get(pk=j["supplier"]["id"])
        self.assertEqual((s.company, s.name), (self.co, "Nur Traders"))

    def test_supplier_phone_duplicate_and_same_name(self):
        self.post("supplier_quick_add", {"name": "Nur", "phone": "01911111111"})
        self.assertTrue(self.post("supplier_quick_add", {"name": "Nur", "phone": "01922222222"}).json()["ok"])
        dup = self.post("supplier_quick_add", {"name": "Other", "phone": "+880 1911-111111"}).json()
        self.assertFalse(dup["ok"])
        self.assertEqual(dup["existing"]["name"], "Nur")
        self.assertFalse(self.post("supplier_quick_add", {"name": " ", "phone": "0191"}).json()["ok"])

    def test_employee_can_add_suppliers_and_products_on_a_purchase_but_buyers_cannot(self):
        j = self.post("supplier_quick_add", {"name": "Emp Supplier", "phone": "01944444444"}, user=self.emp).json()
        self.assertTrue(j["ok"])
        pj = self.post("book_quick_add", {"title": "Eraser", "sell_price": "5", "cost_price": "3", "mode": "purchase"}, user=self.emp).json()
        self.assertTrue(pj["ok"])
        self.assertEqual(Book.objects.get(pk=pj["book"]["id"]).cost_price, D("3"))     # staff can set the cost here
        r = self.client.post(reverse("purchase_create"), {
            "supplier": j["supplier"]["id"], "date": timezone.localdate().isoformat(), "paid": "0", "method": "cash",
            "action": "confirm", "book": [str(pj["book"]["id"])], "qty": ["40"], "price": ["3"]}, follow=True)
        self.assertContains(r, "Purchase confirmed")
        self.assertEqual(Book.objects.get(pk=pj["book"]["id"]).stock, 40)
        self.client.force_login(make_user("a_buyer", self.co, Profile.BUYER))
        self.assertEqual(self.client.post(reverse("supplier_quick_add")).status_code, 302)
        self.assertEqual(Supplier.objects.filter(company=self.co).count(), 2)

    def test_employee_cannot_set_cost_on_a_sales_bill_product(self):
        j = self.post("book_quick_add", {"title": "Pen", "sell_price": "5", "cost_price": "3", "stock": "1"}, user=self.emp).json()
        self.assertEqual(Book.objects.get(pk=j["book"]["id"]).cost_price, D("0"))

    def test_new_product_from_a_purchase_has_no_stock_and_returns_cost_as_price(self):
        j = self.post("book_quick_add", {"title": "Pen", "sell_price": "12", "cost_price": "9", "stock": "50", "mode": "purchase"}).json()
        self.assertTrue(j["ok"])
        b = Book.objects.get(pk=j["book"]["id"])
        self.assertEqual((b.stock, b.cost_price, b.sell_price, j["book"]["price"]), (0, D("9"), D("12"), "9.00"))
        self.assertFalse(b.movements.exists())

    def test_purchase_page_has_finder_and_add_buttons(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("purchase_create")).content.decode()
        for want in ("clientSearch", 'name="supplier"', reverse("supplier_quick_add"), "bookNewOpen", "Cost price (you pay)"):
            self.assertIn(want, html)
        self.assertNotIn("bn-stock", html)

    def test_full_purchase_with_supplier_and_product_added_on_the_spot(self):
        s = self.post("supplier_quick_add", {"name": "New Supplier", "phone": "01933333333"}).json()["supplier"]
        b = self.post("book_quick_add", {"title": "Ruler", "sell_price": "20", "cost_price": "12", "mode": "purchase"}).json()["book"]
        r = self.client.post(reverse("purchase_create"), {
            "supplier": s["id"], "date": timezone.localdate().isoformat(), "paid": "0", "method": "cash",
            "action": "confirm", "book": [str(b["id"])], "qty": ["25"], "price": ["12"]}, follow=True)
        self.assertContains(r, "Purchase confirmed")
        self.assertEqual(Book.objects.get(pk=b["id"]).stock, 25)


class LetterOfCreditTests(Base):
    def lc_data(self, **kw):
        d = {"lc_type": "import", "lc_no": "LC-001", "lc_date": "2026-11-05", "bank_name": "Sonali Bank",
             "importer_name": "Alpha", "pi_no": "PI-9", "pi_date": "", "beneficiary": "Acme Ltd", "beneficiary_bank": "",
             "beneficiary_details": "", "mc_name": "", "mc_no": "", "mc_date": "", "lc_usd": "1000",
             "exchange_rate": "120.5", "lc_bdt": "", "remarks": ""}
        d.update(kw)
        return d

    def add(self, **kw):
        self.client.force_login(self.owner)
        return self.client.post(reverse("lc_add"), self.lc_data(**kw), follow=True)

    def make(self, no="LC-001", **kw):
        from lc.models import LetterOfCredit
        self.add(lc_no=no, **kw)
        return LetterOfCredit.objects.get(company=self.co, lc_no=no)

    def test_new_lc_gets_an_id_and_bdt_is_worked_out(self):
        r = self.add()
        self.assertContains(r, "ID 00001")
        lc = self.make("LC-002")
        self.assertEqual((lc.number, lc.display_id, lc.lc_bdt), (2, "00002", D("120500.00")))

    def test_typed_bdt_is_kept(self):
        self.assertEqual(self.make(lc_bdt="99999").lc_bdt, D("99999.00"))

    def test_lc_number_must_be_unique_per_company_only(self):
        from lc.models import LetterOfCredit
        self.make("LC-001")
        r = self.add(lc_no="lc-001")
        self.assertContains(r, "already have an L/C with this number")
        self.assertEqual(LetterOfCredit.objects.filter(company=self.co).count(), 1)
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        r = self.client.post(reverse("lc_add"), self.lc_data(lc_no="LC-001"), follow=True)
        self.assertContains(r, "ID 00001")                                       # Beta starts its own numbering

    def test_bad_values_are_refused(self):
        from lc.models import LetterOfCredit
        for bad in ({"lc_no": " "}, {"lc_usd": "-5"}, {"exchange_rate": "-1"}, {"lc_date": "not a date"}):
            self.add(**bad)
        self.assertFalse(LetterOfCredit.objects.exists())

    def test_edit_and_delete(self):
        from lc.models import LCCharge, LetterOfCredit
        lc = self.make()
        r = self.client.post(reverse("lc_edit", args=[lc.pk]), self.lc_data(bank_name="Janata Bank", remarks="docs pending"), follow=True)
        self.assertContains(r, "updated")
        lc.refresh_from_db()
        self.assertEqual((lc.bank_name, lc.remarks, lc.status), ("Janata Bank", "docs pending", "active"))
        self.client.post(reverse("lc_charge_add", args=[lc.pk]), {"charge_type": self.client.get(reverse("charge_type_list")).context["types"][0].pk,
                                                                   "amount": "100", "date": "2026-11-06"})
        self.assertEqual(LCCharge.objects.count(), 1)
        self.client.post(reverse("lc_delete", args=[lc.pk]))
        self.assertEqual((LetterOfCredit.objects.count(), LCCharge.objects.count()), (0, 0))

    def test_standard_charges_load_once_and_are_never_refilled(self):
        from lc.models import ChargeType
        self.client.force_login(self.owner)
        html = self.client.get(reverse("charge_type_list")).content.decode()
        for want in ("MARGIN ON L/C", "SWIFT CHARGE", "CUSTOM DUTY", "INSURANCE (Marine Insurance)"):
            self.assertIn(want, html)
        self.assertEqual(ChargeType.objects.filter(company=self.co, kind="bank").count(), 11)
        self.assertEqual(ChargeType.objects.filter(company=self.co, kind="lc").count(), 9)
        ChargeType.objects.filter(company=self.co).update(is_active=False)
        self.client.get(reverse("charge_type_list"))
        self.assertEqual(ChargeType.objects.filter(company=self.co).count(), 20)

    def test_add_and_edit_a_charge_name(self):
        from lc.models import ChargeType
        self.client.force_login(self.owner)
        self.client.get(reverse("charge_type_list"))
        r = self.client.post(reverse("charge_type_add"), {"kind": "lc", "name": "Demurrage", "remarks": "port delays", "is_active": "on"}, follow=True)
        self.assertContains(r, "Demurrage")
        ct = ChargeType.objects.get(company=self.co, name="Demurrage")
        self.client.post(reverse("charge_type_edit", args=[ct.pk]), {"kind": "lc", "name": "Demurrage fee", "remarks": ""})
        ct.refresh_from_db()
        self.assertEqual((ct.name, ct.is_active), ("Demurrage fee", False))
        dup = self.client.post(reverse("charge_type_add"), {"kind": "bank", "name": "swift charge", "is_active": "on"})
        self.assertContains(dup, "already have a charge with this name")

    def test_charges_add_up_by_kind(self):
        from lc.models import ChargeType
        lc = self.make()
        bank = ChargeType.objects.get(company=self.co, name="SWIFT CHARGE")
        duty = ChargeType.objects.get(company=self.co, name="CUSTOM DUTY")
        for ct, amt in ((bank, "1500"), (bank, "500.50"), (duty, "20000")):
            r = self.client.post(reverse("lc_charge_add", args=[lc.pk]), {"charge_type": ct.pk, "amount": amt, "date": "2026-11-07", "note": "x"}, follow=True)
            self.assertContains(r, "added")
        self.assertEqual((lc.bank_charges, lc.lc_charges, lc.total_charges), (D("2000.50"), D("20000"), D("22000.50")))
        self.assertEqual(lc.total_cost, D("120500") + D("22000.50"))
        html = self.client.get(reverse("lc_detail", args=[lc.pk])).content.decode()
        self.assertIn("2,000.50", html)
        self.assertIn("1,42,500.50", html)                                      # 120,500 + 22,000.50 in lakh grouping

    def test_charge_rules(self):
        from lc.models import ChargeType, LCCharge
        lc = self.make()
        ct = ChargeType.objects.get(company=self.co, name="SWIFT CHARGE")
        for amt in ("0", "-5", ""):
            r = self.client.post(reverse("lc_charge_add", args=[lc.pk]), {"charge_type": ct.pk, "amount": amt, "date": "2026-11-07"})
            self.assertEqual(r.status_code, 200)
        ct.is_active = False
        ct.save()
        self.client.post(reverse("lc_charge_add", args=[lc.pk]), {"charge_type": ct.pk, "amount": "10", "date": "2026-11-07"})
        _, b_owner, *_ = World().build("Beta", "b_")
        other = ChargeType.objects.create(company=Company.objects.get(name="Beta"), kind="bank", name="Beta only")
        self.client.post(reverse("lc_charge_add", args=[lc.pk]), {"charge_type": other.pk, "amount": "10", "date": "2026-11-07"})
        self.assertEqual(LCCharge.objects.count(), 0)

    def test_remove_a_charge(self):
        from lc.models import ChargeType, LCCharge
        lc = self.make()
        ct = ChargeType.objects.get(company=self.co, name="SWIFT CHARGE")
        c = LCCharge.objects.create(lc=lc, charge_type=ct, amount=D("100"))
        self.client.post(reverse("lc_charge_delete", args=[lc.pk, c.pk]))
        self.assertFalse(LCCharge.objects.exists())

    def test_only_owners_can_use_lc_pages(self):
        lc = self.make()
        pages = [("lc_list", []), ("lc_add", []), ("lc_report", []), ("charge_type_list", []), ("charge_type_add", []),
                 ("lc_detail", [lc.pk]), ("lc_edit", [lc.pk])]
        for user in (self.emp, make_user("a_buyer", self.co, Profile.BUYER)):
            self.client.force_login(user)
            for name, args in pages:
                self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 302, name)
            self.client.post(reverse("lc_delete", args=[lc.pk]))
        from lc.models import LetterOfCredit
        self.assertEqual(LetterOfCredit.objects.count(), 1)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("lc_list")).status_code, 302)

    def test_menu_shows_lc_to_owner_only(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("dashboard")), reverse("lc_report"))
        self.client.force_login(self.emp)
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("lc_report"))

    def test_another_company_cannot_see_or_change_this_lc(self):
        from lc.models import ChargeType, LCCharge, LetterOfCredit
        lc = self.make()
        ct = ChargeType.objects.get(company=self.co, name="SWIFT CHARGE")
        c = LCCharge.objects.create(lc=lc, charge_type=ct, amount=D("100"))
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        for name, args in (("lc_detail", [lc.pk]), ("lc_edit", [lc.pk])):
            self.assertEqual(self.client.get(reverse(name, args=args)).status_code, 404, name)
        for name, args in (("lc_delete", [lc.pk]), ("lc_charge_add", [lc.pk]), ("lc_charge_delete", [lc.pk, c.pk])):
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404, name)
        self.assertEqual(self.client.get(reverse("charge_type_edit", args=[ct.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("lc_list")), "LC-001")
        self.assertEqual((LetterOfCredit.objects.count(), LCCharge.objects.count()), (1, 1))

    def test_list_filters_and_search(self):
        from lc.models import LetterOfCredit
        self.make("LC-001", bank_name="Sonali Bank")
        self.make("LC-002", bank_name="Janata Bank", lc_type="export")
        LetterOfCredit.objects.filter(lc_no="LC-002").update(status="closed")
        self.client.force_login(self.owner)
        url = reverse("lc_list") + "?period=all"
        self.assertContains(self.client.get(url + "&q=janata"), "LC-002")
        self.assertNotContains(self.client.get(url + "&q=janata"), "LC-001")
        self.assertNotContains(self.client.get(url + "&type=EXPORT"), "LC-001")
        self.assertNotContains(self.client.get(url + "&status=active"), "LC-002")
        self.assertNotContains(self.client.get(reverse("lc_list") + "?from=2030-01-01&to=2030-12-31"), "LC-001")

    def test_report_totals_and_csv(self):
        from lc.models import ChargeType, LCCharge
        lc = self.make("LC-001")
        LCCharge.objects.create(lc=lc, charge_type=ChargeType.objects.get(company=self.co, name="SWIFT CHARGE"), amount=D("1500"))
        LCCharge.objects.create(lc=lc, charge_type=ChargeType.objects.get(company=self.co, name="CUSTOM DUTY"), amount=D("500"))
        self.client.force_login(self.owner)
        html = self.client.get(reverse("lc_report") + "?period=all").content.decode()
        for want in ("SWIFT CHARGE", "CUSTOM DUTY", "1,22,500.00"):
            self.assertIn(want, html)
        r = self.client.get(reverse("lc_report") + "?period=all&format=csv")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        text = r.content.decode("utf-8-sig")
        self.assertIn("LC-001", text)
        self.assertIn("TOTAL", text)
        self.assertIn("122500.00", text)

    def test_form_page_has_the_reference_fields(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("lc_add")).content.decode()
        for want in ("L/C type", "L/C ID", "00001", "L/C no", "Bank name", "Importer name", "PI no", "PI date", "Beneficiary bank",
                     "Beneficiary details", "MC name", "MC no", "MC date", "L/C USD", "L/C exchange rate", "L/C BDT", "Status", "Remarks",
                     "type-names"):
            self.assertIn(want, html)


class LetterOfCreditStockAndLedger(Base):
    """Charges, products, closing an L/C into stock, the ledger, and the charge list."""
    def setUp(self):
        super().setUp()
        from lc.models import LetterOfCredit
        self.client.force_login(self.owner)
        self.client.post(reverse("lc_add"), {
            "lc_type": "import", "lc_no": "LC-77", "lc_date": "2026-11-05", "bank_name": "Sonali", "importer_name": "Alpha",
            "lc_usd": "1000", "exchange_rate": "120.5", "lc_bdt": "", "remarks": "docs pending"})
        self.lc = LetterOfCredit.objects.get(company=self.co, lc_no="LC-77")

    def ct(self, name):
        from lc.models import ChargeType
        self.client.get(reverse("charge_type_list"))
        return ChargeType.objects.get(company=self.co, name=name)

    def charge(self, name="SWIFT CHARGE", amount="1500", date="2026-11-06", note=""):
        return self.client.post(reverse("lc_charge_add", args=[self.lc.pk]), {
            "charge_type": self.ct(name).pk, "amount": amount, "date": date, "note": note}, follow=True)

    def item(self, name="Art Paper", qty="100", cost="", sell=""):
        return self.client.post(reverse("lc_item_add", args=[self.lc.pk]), {
            "product_name": name, "quantity": qty, "cost_price": cost, "sell_price": sell}, follow=True)

    def close(self):
        return self.client.post(reverse("lc_close", args=[self.lc.pk]), follow=True)

    def stock_of(self, title):
        from inventory.models import Book
        return Book.objects.filter(company=self.co, title=title).first()

    # --- type + remarks ---
    def test_type_is_free_text_shown_in_capitals_with_suggestions(self):
        self.client.post(reverse("lc_edit", args=[self.lc.pk]), {
            "lc_type": " back  to back ", "lc_no": "LC-77", "lc_date": "2026-11-05", "lc_usd": "1", "exchange_rate": "1", "lc_bdt": ""})
        self.lc.refresh_from_db()
        self.assertEqual(self.lc.lc_type, "BACK TO BACK")
        html = self.client.get(reverse("lc_add")).content.decode()
        for t in ("IMPORT", "EXPORT", "BACK TO BACK"):
            self.assertIn(t, html.split('id="type-names"')[1].split("</script>")[0])

    def test_remarks_show_beside_the_status(self):
        self.assertContains(self.client.get(reverse("lc_list") + "?period=all"), "docs pending")
        self.assertContains(self.client.get(reverse("lc_detail", args=[self.lc.pk])), "docs pending")
        self.assertContains(self.client.get(reverse("lc_ledger", args=[self.lc.pk])), "docs pending")

    # --- charge names list ---
    def test_charge_list_has_no_type_column_and_has_delete(self):
        html = self.client.get(reverse("charge_type_list")).content.decode()
        self.assertNotIn("<th>Type</th>", html)
        self.assertIn("Delete", html)
        self.assertIn("Edit", html)

    def test_delete_a_charge_name_only_when_unused_and_never_refilled(self):
        from lc.models import ChargeType
        used = self.ct("SWIFT CHARGE")
        self.charge("SWIFT CHARGE")
        r = self.client.post(reverse("charge_type_delete", args=[used.pk]), follow=True)
        self.assertContains(r, "can&#x27;t be deleted")
        unused = self.ct("STAMP CHARGE")
        r = self.client.post(reverse("charge_type_delete", args=[unused.pk]), follow=True)
        self.assertContains(r, "STAMP CHARGE deleted")
        ChargeType.objects.filter(company=self.co).exclude(pk=used.pk).delete()
        self.client.get(reverse("charge_type_list"))
        self.assertEqual(ChargeType.objects.filter(company=self.co).count(), 1)        # the standard list does not come back

    def test_only_owner_in_own_company_can_delete_charge_names(self):
        ct = self.ct("STAMP CHARGE")
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        self.assertEqual(self.client.post(reverse("charge_type_delete", args=[ct.pk])).status_code, 404)
        self.client.force_login(self.emp)
        self.client.post(reverse("charge_type_delete", args=[ct.pk]))
        from lc.models import ChargeType
        self.assertTrue(ChargeType.objects.filter(pk=ct.pk).exists())

    def test_quick_add_a_charge_name(self):
        import json
        from lc.models import ChargeType
        r = self.client.post(reverse("charge_type_quick_add"), json.dumps({"name": " Demurrage  fee "}), content_type="application/json").json()
        self.assertTrue(r["ok"])
        self.assertEqual(ChargeType.objects.get(pk=r["charge"]["id"]).name, "Demurrage fee")
        dup = self.client.post(reverse("charge_type_quick_add"), json.dumps({"name": "demurrage fee"}), content_type="application/json").json()
        self.assertFalse(dup["ok"])

    def test_charge_box_is_labelled_add_charges_and_opens_the_whole_list(self):
        html = self.client.get(reverse("lc_detail", args=[self.lc.pk])).content.decode()
        self.assertIn('>Add Charges</label>', html)
        self.assertIn('placeholder="Click for the charges"', html)
        self.assertIn('class="pick-all"', html)
        self.assertIn('id="charge-names"', html)
        names = html.split('id="charge-names">')[1].split("</script>")[0]
        for n in ("MARGIN ON L/C", "SWIFT CHARGE", "CUSTOM DUTY", "OTHERS COST"):
            self.assertIn(n, names)                                       # every charge is there to pick from

    # --- charges: remarks + edit ---
    def test_edit_a_charge_and_its_remarks(self):
        from lc.models import LCCharge
        self.charge("SWIFT CHARGE", "1500", note="first")
        c = LCCharge.objects.get()
        self.assertContains(self.client.get(reverse("lc_detail", args=[self.lc.pk])), "first")
        r = self.client.post(reverse("lc_charge_edit", args=[self.lc.pk, c.pk]), {
            "charge_type": self.ct("STAMP CHARGE").pk, "amount": "700", "date": "2026-11-09", "note": "corrected"}, follow=True)
        self.assertContains(r, "updated")
        c.refresh_from_db()
        self.assertEqual((c.charge_type.name, c.amount, c.note), ("STAMP CHARGE", D("700"), "corrected"))
        self.assertEqual(self.client.post(reverse("lc_charge_edit", args=[self.lc.pk, c.pk]), {
            "charge_type": c.charge_type.pk, "amount": "0", "date": "2026-11-09"}).status_code, 200)
        c.refresh_from_db()
        self.assertEqual(c.amount, D("700"))

    # --- products on the L/C and closing into stock ---
    def test_product_rules(self):
        from lc.models import LCItem
        for qty in ("0", "-3", "12.5", ""):
            self.item("Art Paper", qty)
        self.item("Art Paper", "10", cost="-1")
        self.item("", "10")
        self.assertEqual(LCItem.objects.count(), 0)
        self.assertContains(self.item("Art Paper", "10"), "Art Paper added")

    def test_nothing_reaches_stock_or_the_sales_page_until_the_lc_is_closed(self):
        self.item("Art Paper", "100")
        self.assertIsNone(self.stock_of("Art Paper"))
        self.assertNotContains(self.client.get(reverse("create_sale")), "Art Paper")

    def test_closing_puts_goods_in_stock_at_the_lc_cost_and_sell_equals_cost_by_default(self):
        from inventory.models import StockMovement
        self.charge("SWIFT CHARGE", "1500")
        self.charge("CUSTOM DUTY", "500")
        self.item("Art Paper", "100")
        self.assertContains(self.client.get(reverse("lc_detail", args=[self.lc.pk])), "1,225.00")      # (120,500 + 2,000) / 100
        r = self.close()
        self.assertContains(r, "closed")
        b = self.stock_of("Art Paper")
        self.assertEqual((b.stock, b.cost_price, b.sell_price, b.is_active), (100, D("1225.00"), D("1225.00"), True))
        mv = b.movements.get()
        self.assertEqual((mv.change, mv.reason, mv.reference), (100, StockMovement.PURCHASE, f"L/C {self.lc.display_id} closed"))
        self.lc.refresh_from_db()
        self.assertEqual((self.lc.status, self.lc.closed_by), ("closed", self.owner))
        self.assertContains(self.client.get(reverse("create_sale")), "Art Paper")                       # now sellable

    def test_typed_prices_win_over_the_defaults(self):
        self.item("Art Paper", "50", cost="900", sell="1500")
        self.close()
        b = self.stock_of("Art Paper")
        self.assertEqual((b.cost_price, b.sell_price), (D("900.00"), D("1500.00")))

    def test_existing_product_gets_the_stock_added_at_an_average_cost(self):
        self.book.refresh_from_db()
        old_stock = self.book.stock                                   # 2000 at cost 100
        self.item(self.book.title, "500", cost="200", sell="300")
        self.close()
        self.book.refresh_from_db()
        self.assertEqual((self.book.stock, self.book.sell_price), (old_stock + 500, D("300.00")))
        self.assertEqual(self.book.cost_price, ((old_stock * D("100") + 500 * D("200")) / (old_stock + 500)).quantize(D("0.01")))

    def test_closing_twice_or_with_no_products(self):
        self.assertContains(self.close(), "It had no products")
        self.assertContains(self.close(), "already closed")

    def test_a_closed_lc_is_locked(self):
        from lc.models import LCCharge, LCItem, LetterOfCredit
        self.item("Art Paper", "10")
        self.charge("SWIFT CHARGE", "100")
        c, i = LCCharge.objects.get(), LCItem.objects.get()
        self.close()
        self.assertContains(self.charge("CUSTOM DUTY", "50"), "is closed")
        self.assertContains(self.item("Pens", "5"), "is closed")
        for name, args in (("lc_charge_edit", [self.lc.pk, c.pk]), ("lc_item_edit", [self.lc.pk, i.pk])):
            self.assertRedirects(self.client.get(reverse(name, args=args)), reverse("lc_detail", args=[self.lc.pk]), fetch_redirect_response=False)
        self.client.post(reverse("lc_charge_delete", args=[self.lc.pk, c.pk]))
        self.client.post(reverse("lc_item_delete", args=[self.lc.pk, i.pk]))
        self.assertEqual((LCCharge.objects.count(), LCItem.objects.count()), (1, 1))
        self.assertContains(self.client.post(reverse("lc_delete", args=[self.lc.pk]), follow=True), "Reopen it first")
        self.assertTrue(LetterOfCredit.objects.filter(pk=self.lc.pk).exists())
        r = self.client.post(reverse("lc_edit", args=[self.lc.pk]), {
            "lc_type": "IMPORT", "lc_no": "LC-77", "lc_date": "2026-11-05", "lc_usd": "9999", "exchange_rate": "1", "lc_bdt": "5", "remarks": "final note"})
        self.lc.refresh_from_db()
        self.assertEqual((self.lc.lc_usd, self.lc.lc_bdt, self.lc.remarks), (D("1000"), D("120500"), "final note"))   # money is frozen

    def test_reopen_takes_the_goods_back_out_unless_they_were_sold(self):
        self.item("Art Paper", "100", cost="50", sell="80")
        self.close()
        b = self.stock_of("Art Paper")
        self.bill(self.rahim, [(b, 30, D("80"))], paid=0)
        self.assertContains(self.client.post(reverse("lc_reopen", args=[self.lc.pk]), follow=True), "already sold")
        self.lc.refresh_from_db()
        self.assertEqual(self.lc.status, "closed")
        from inventory.models import Book
        Book.objects.filter(pk=b.pk).update(stock=100)               # pretend the sale never happened
        self.assertContains(self.client.post(reverse("lc_reopen", args=[self.lc.pk]), follow=True), "reopened")
        b.refresh_from_db()
        self.lc.refresh_from_db()
        self.assertEqual((b.stock, self.lc.status, self.lc.closed_at), (0, "active", None))
        self.assertContains(self.item("Pens", "1"), "Pens added")      # editable again

    def test_items_and_charges_cannot_cross_companies(self):
        from lc.models import LCItem
        self.item("Art Paper", "10")
        i = LCItem.objects.get()
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        for name, args, method in (("lc_item_add", [self.lc.pk], "post"), ("lc_item_edit", [self.lc.pk, i.pk], "get"),
                                   ("lc_item_delete", [self.lc.pk, i.pk], "post"), ("lc_close", [self.lc.pk], "post"),
                                   ("lc_reopen", [self.lc.pk], "post"), ("lc_ledger", [self.lc.pk], "get")):
            self.assertEqual(getattr(self.client, method)(reverse(name, args=args)).status_code, 404, name)

    def test_employees_cannot_close_or_see_the_ledger(self):
        self.client.force_login(self.emp)
        self.client.post(reverse("lc_close", args=[self.lc.pk]))
        self.assertEqual(self.client.get(reverse("lc_ledger", args=[self.lc.pk])).status_code, 302)
        self.lc.refresh_from_db()
        self.assertEqual(self.lc.status, "active")

    # --- ledger + report ---
    def test_ledger_groups_the_costs_by_date_with_sub_totals_and_a_running_total(self):
        self.charge("SWIFT CHARGE", "2800", "2026-11-06", "a")
        self.charge("STAMP CHARGE", "500", "2026-11-06", "b")
        self.charge("CUSTOM DUTY", "302000", "2026-11-10", "c")
        self.item("Art Paper", "100")
        html = self.client.get(reverse("lc_ledger", args=[self.lc.pk])).content.decode()
        for want in ("Costing, date wise", "At a glance", "Sub total", "3,300.00", "3,02,000.00", "3,05,300.00", "At a glance",
                     "Art Paper", "Total cost", "1,25,800.00" if False else "4,25,800.00", "Print / save as PDF"):
            self.assertIn(want, html)
        self.assertEqual(html.count('class="sub"'), 2)

    def test_report_has_costs_by_date_and_the_csv_has_remarks(self):
        self.charge("SWIFT CHARGE", "1000", "2026-11-06")
        self.charge("SWIFT CHARGE", "500", "2026-11-08")
        html = self.client.get(reverse("lc_report") + "?period=all").content.decode()
        self.assertIn("Costs date wise", html)
        self.assertIn("1,500.00", html)
        text = self.client.get(reverse("lc_report") + "?period=all&format=csv").content.decode("utf-8-sig")
        self.assertIn("Bank cost (charges)", text)
        self.assertIn("docs pending", text)


class MenuIcons(Base):
    def test_icon_tag(self):
        from dashboard.templatetags.icons import icon
        html = str(icon("home"))
        self.assertIn('<svg class="ic"', html)
        self.assertIn('aria-hidden="true"', html)
        self.assertIn('width="18"', html)
        self.assertIn('width="16"', str(icon("home", 16)))
        self.assertEqual(str(icon("no-such-icon")), "")

    def test_every_icon_used_in_a_template_exists(self):
        import pathlib, re
        from dashboard.templatetags.icons import ICONS
        root = pathlib.Path(__file__).resolve().parent.parent / "theme" / "templates"
        used = set()
        for f in root.rglob("*.html"):
            used |= set(re.findall(r"\{%\s*icon\s+'([a-z-]+)'", f.read_text(encoding="utf-8")))
        self.assertTrue(used)
        self.assertEqual(used - set(ICONS), set())

    def sidebar(self, user):
        self.client.force_login(user)
        html = self.client.get(reverse("home"), follow=True).content.decode()
        return html.split("<nav>")[1].split("</nav>")[0]

    def test_every_menu_link_has_an_icon_and_keeps_its_words(self):
        import re
        nav = self.sidebar(self.owner)
        links = re.findall(r"<a [^>]*>.*?</a>", nav, re.S)
        self.assertGreaterEqual(len(links), 15)
        for link in links:
            self.assertIn('<svg class="ic"', link, link)
        for word in ("Dashboard", "New bill", "Sales &amp; bills", "Payments received", "Clients", "Purchases", "Suppliers",
                     "L/C entries", "L/C charges", "L/C report", "Receivable", "Payable", "Reports", "Messages", "Team", "Company &amp; logo"):
            self.assertIn(word, nav)

    def test_employee_buyer_and_platform_menus_have_icons_too(self):
        buyer = make_user("a_buyer", self.co, Profile.BUYER)
        for user in (self.emp, buyer, self.platform):
            nav = self.sidebar(user)
            self.assertIn('<svg class="ic"', nav)
            self.assertEqual(nav.count("<a "), nav.count('<svg class="ic"'))

    def test_unread_message_badge_still_shows_beside_the_label(self):
        from chat.models import Message, Thread
        t = Thread.objects.create(user=self.emp)
        Message.objects.create(thread=t, sender=self.emp, body="hi")
        self.client.force_login(self.owner)
        nav = self.client.get(reverse("dashboard")).content.decode().split("<nav>")[1].split("</nav>")[0]
        self.assertRegex(nav, r'Messages</span><span class="pill">')

    def test_dashboard_tiles_and_buttons_have_icons(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("dashboard")).content.decode()
        tiles = html.split('id="tiles"')[1].split("</div>\n\n")[0]
        self.assertEqual(tiles.count('<div class="k"><svg class="ic"'), 9)
        self.assertIn("New bill", html)


class PartyLedgers(Base):
    def ledger(self, client, qs="", user=None):
        self.client.force_login(user or self.owner)
        return self.client.get(reverse("client_ledger", args=[client.pk]) + qs)

    def test_client_ledger_rows_and_closing_balance_match_what_is_owed(self):
        inv = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=300)             # 1,000 billed, 300 paid
        receive_payment(self.rahim, D("200"), timezone.localdate(), "cash", "later", self.owner)
        r = self.ledger(self.rahim)
        led = r.context["ledger"]
        self.assertEqual([(x["debit"], x["credit"]) for x in led["rows"]], [(D("1000"), D("0")), (D("0"), D("300")), (D("0"), D("200"))])
        self.assertEqual([x["balance"] for x in led["rows"]], [D("1000"), D("700"), D("500")])
        self.assertEqual((led["debit_total"], led["credit_total"], led["closing"]), (D("1000"), D("500"), D("500")))
        self.assertEqual(led["closing"], client_balance(self.rahim))
        self.assertEqual(led["rows"][0]["ref"], inv.number)
        self.assertIn("Credit sale", led["rows"][0]["text"])

    def test_page_has_the_bank_statement_layout_and_your_columns(self):
        self.bill(self.rahim, [(self.book, 2, D("100"))], paid=0)
        self.rahim.phone, self.rahim.address = "01712345678", "Kotwali, Chattogram"
        self.rahim.save()
        html = self.ledger(self.rahim).content.decode()
        heads = [h for h in __import__("re").findall(r"<th[^>]*>(.*?)</th>", html.split("<thead>")[1].split("</thead>")[0])]
        self.assertEqual(heads, ["Date", "Particular", "Invoice", "Purchased", "Deposit", "Balance"])
        for want in ("PARTY LEDGER FROM", "Alpha", "Alpha Rahim", "01712345678", "Kotwali, Chattogram", "Total", "Authorized", "Print / save as PDF"):
            self.assertIn(want, html)

    def test_period_shows_the_balance_brought_forward(self):
        old = self.bill(self.rahim, [(self.book, 10, D("100"))], paid=0)
        Invoice.objects.filter(pk=old.pk).update(date=timezone.localdate() - __import__("datetime").timedelta(days=40))
        self.bill(self.rahim, [(self.book, 1, D("100"))], paid=0)
        r = self.ledger(self.rahim, "?period=7")
        led = r.context["ledger"]
        self.assertEqual((led["opening"], len(led["rows"]), led["closing"]), (D("1000"), 1, D("1100")))
        self.assertContains(r, "B/F Balance")
        self.assertNotContains(self.ledger(self.rahim), "B/F Balance")

    def test_invoice_comes_before_its_payment_on_the_same_day(self):
        self.bill(self.rahim, [(self.book, 1, D("100"))], ptype="cash", paid=100)
        rows = self.ledger(self.rahim).context["ledger"]["rows"]
        self.assertEqual([bool(r["debit"]) for r in rows], [True, False])
        self.assertEqual(rows[-1]["balance"], D("0"))

    def test_edited_deleted_and_refunded_bills_still_add_up(self):
        from sales.services import cancel_invoice, edit_confirmed_invoice
        a = self.bill(self.rahim, [(self.book, 10, D("100"))], ptype="cash", paid=1000)
        edit_confirmed_invoice(a, a.date, [(self.book, 8, D("100"))], D("0"), "", self.owner)       # refund of 200
        b = self.bill(self.rahim, [(self.book, 5, D("100"))], paid=100)
        cancel_invoice(b, self.owner)
        led = self.ledger(self.rahim).context["ledger"]
        self.assertEqual(led["closing"], client_balance(self.rahim))
        self.assertTrue(any("Refund given" in r["text"] for r in led["rows"]))

    def test_who_can_open_a_client_ledger(self):
        self.assertEqual(self.ledger(self.rahim, user=self.emp).status_code, 200)
        self.assertEqual(self.ledger(self.rahim, user=make_user("a_buyer", self.co, Profile.BUYER)).status_code, 302)
        _, b_owner, *_ = World().build("Beta", "b_")
        self.assertEqual(self.ledger(self.rahim, user=b_owner).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("client_ledger", args=[self.rahim.pk])).status_code, 302)

    def test_ledger_buttons_are_on_receivable_clients_and_the_client_page(self):
        self.bill(self.rahim, [(self.book, 1, D("100"))], paid=0)
        self.client.force_login(self.owner)
        url = reverse("client_ledger", args=[self.rahim.pk])
        for name, args in (("receivable", []), ("client_list", []), ("client_detail", [self.rahim.pk])):
            self.assertContains(self.client.get(reverse(name, args=args)), url, msg_prefix=name)

    def test_supplier_ledger_matches_the_amount_owed(self):
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(self.book, 10, D("100"))])
        p = confirm_purchase(p, D("300"), "cash", self.owner)
        pay_supplier(self.sup, D("200"), timezone.localdate(), "bank", "part", self.owner)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("supplier_ledger", args=[self.sup.pk]))
        led = r.context["ledger"]
        self.assertEqual([x["balance"] for x in led["rows"]], [D("1000"), D("700"), D("500")])
        self.assertEqual(led["closing"], supplier_balance(self.sup))
        self.assertContains(r, "Purchase:")
        self.assertContains(r, "Payment made (Bank)")
        self.assertContains(r, "Authorized")

    def test_supplier_ledger_permissions_and_links(self):
        url = reverse("supplier_ledger", args=[self.sup.pk])
        self.client.force_login(self.emp)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(make_user("a_buyer", self.co, Profile.BUYER))
        self.assertEqual(self.client.get(url).status_code, 302)
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        self.assertEqual(self.client.get(url).status_code, 404)
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(self.book, 1, D("100"))])
        confirm_purchase(p, D("0"), "cash", self.owner)
        self.client.force_login(self.owner)
        for name, args in (("payable", []), ("supplier_list", []), ("supplier_detail", [self.sup.pk])):
            self.assertContains(self.client.get(reverse(name, args=args)), url, msg_prefix=name)


class StockDelete(Base):
    def delete(self, book, user=None):
        self.client.force_login(user or self.owner)
        return self.client.post(reverse("delete_book", args=[book.pk]), follow=True)

    def fresh(self, stock=5):
        b = Book.objects.create(company=self.co, title="Scratch pad", cost_price=D("1"), sell_price=D("2"), stock=0)
        if stock:
            change_stock(b.pk, stock, StockMovement.OPENING, "Opening stock", self.owner)
        return b

    def test_buttons_show_beside_more(self):
        self.client.force_login(self.owner)
        html = self.client.get(reverse("stock_list")).content.decode()
        self.assertIn(">Delete</button>", html)
        self.assertIn(f'form="del-{self.book.pk}"', html)
        self.assertIn(f'id="del-{self.book.pk}"', html)

    def test_an_unused_product_is_deleted_with_its_stock_history(self):
        b = self.fresh()
        r = self.delete(b)
        self.assertContains(r, "deleted")
        self.assertFalse(Book.objects.filter(pk=b.pk).exists())
        self.assertFalse(StockMovement.objects.filter(book_id=b.pk).exists())

    def test_products_used_on_bills_or_purchases_are_kept(self):
        self.bill(self.rahim, [(self.book, 1, D("100"))], paid=0)
        self.assertContains(self.delete(self.book), "can&#x27;t be deleted")
        self.assertTrue(Book.objects.filter(pk=self.book.pk).exists())
        b = self.fresh(0)
        p = Purchase.objects.create(company=self.co, supplier=self.sup)
        replace_p(p, [(b, 3, D("10"))])
        confirm_purchase(p, D("0"), "cash", self.owner)
        self.assertContains(self.delete(b), "can&#x27;t be deleted")
        self.assertTrue(Book.objects.filter(pk=b.pk).exists())

    def test_products_brought_in_by_a_closed_lc_are_kept(self):
        from lc.models import LCItem, LetterOfCredit
        from lc.services import close_lc
        lc = LetterOfCredit.objects.create(company=self.co, number=1, lc_no="L1")
        LCItem.objects.create(lc=lc, product_name="Imported paper", quantity=10)
        close_lc(lc, self.owner)
        b = Book.objects.get(company=self.co, title="Imported paper")
        self.assertContains(self.delete(b), "can&#x27;t be deleted")
        self.assertTrue(Book.objects.filter(pk=b.pk).exists())

    def test_staff_can_delete_but_buyers_and_other_companies_cannot(self):
        b = self.fresh()
        self.client.force_login(make_user("a_buyer", self.co, Profile.BUYER))
        self.client.post(reverse("delete_book", args=[b.pk]))
        self.assertTrue(Book.objects.filter(pk=b.pk).exists())
        _, b_owner, *_ = World().build("Beta", "b_")
        self.client.force_login(b_owner)
        self.assertEqual(self.client.post(reverse("delete_book", args=[b.pk])).status_code, 404)
        self.assertTrue(Book.objects.filter(pk=b.pk).exists())
        self.assertContains(self.delete(b, user=self.emp), "deleted")
        self.assertFalse(Book.objects.filter(pk=b.pk).exists())

    def test_delete_needs_a_post(self):
        b = self.fresh()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("delete_book", args=[b.pk])).status_code, 405)
        self.assertTrue(Book.objects.filter(pk=b.pk).exists())


class LCReportAtAGlance(Base):
    def test_table_has_exactly_the_requested_columns_with_beneficiary(self):
        import re
        from lc.models import LetterOfCredit
        LetterOfCredit.objects.create(company=self.co, number=1, lc_no="LC-9", bank_name="Sonali", beneficiary="Acme Ltd",
                                      lc_usd=D("1000"), lc_bdt=D("120000"), remarks="docs pending")
        self.client.force_login(self.owner)
        html = self.client.get(reverse("lc_report") + "?period=all").content.decode()
        table = html.split("L/Cs at a glance")[1].split("</table>")[0]
        heads = re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", table.split("</thead>")[0])
        self.assertEqual(heads, ["ID", "Beneficiary", "L/C", "Date", "Bank", "USD", "Total cost", "Status and remark", "Ledger"])
        for want in ("Acme Ltd", "LC-9", "Sonali", "1,000.00", "1,20,000.00", "docs pending"):
            self.assertIn(want, table)
        self.assertIn(reverse("lc_ledger", args=[LetterOfCredit.objects.get().pk]), table)


class ListsShowWithoutTyping(Base):
    def test_type_and_product_boxes_say_click_and_carry_their_whole_list(self):
        from lc.models import LetterOfCredit
        self.client.force_login(self.owner)
        html = self.client.get(reverse("lc_add")).content.decode()
        self.assertIn('placeholder="Click for the types"', html)
        self.assertIn("Click to pick one, or type your own.", html)
        names = html.split('id="type-names">')[1].split("</script>")[0]
        for t in ("IMPORT", "EXPORT"):
            self.assertIn(t, names)
        lc = LetterOfCredit.objects.create(company=self.co, number=1, lc_no="L1")
        html = self.client.get(reverse("lc_detail", args=[lc.pk])).content.decode()
        self.assertIn('placeholder="Click for the products"', html)
        self.assertIn('placeholder="Click for the charges"', html)
        self.assertIn(self.book.title, html.split('id="product-names">')[1].split("</script>")[0])
