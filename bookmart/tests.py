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
        for name in ("supplier_list", "purchase_list", "payable", "reports", "team", "company_settings"):
            self.assertRedirects(self.client.get(reverse(name)), reverse("dashboard"), fetch_redirect_response=False, msg_prefix=name)
        for name in ("dashboard", "stock_list", "create_sale", "receivable", "client_list"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertNotContains(self.client.get(reverse("stock_list")), "Cost price")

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
