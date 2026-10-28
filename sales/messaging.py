"""Ready-to-send customer messages for a confirmed bill (WhatsApp / SMS links)."""
import re
from decimal import Decimal
from urllib.parse import quote

from email.utils import formataddr

from django.conf import settings
from django.core.mail import EmailMessage

MAX_ITEM_LINES = 6


def tk(value):
    """1250 -> 'Tk 1,250' (Bangladeshi grouping, no decimals when whole). Plain ASCII so SMS stays cheap."""
    n = Decimal(value or 0).quantize(Decimal("0.01"))
    whole, frac = f"{abs(n):.2f}".split(".")
    if len(whole) > 3:
        whole = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", whole[:-3]) + "," + whole[-3:]
    text = whole if frac == "00" else f"{whole}.{frac}"
    return f"{'-' if n < 0 else ''}Tk {text}"


def normalize_phone(raw):
    """Digits in international form (e.g. 01712345678 -> 8801712345678), or '' if unusable."""
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return ""
    cc = getattr(settings, "DEFAULT_COUNTRY_CODE", "880")
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = cc + digits[1:]
    elif cc == "880" and len(digits) == 10 and digits.startswith("1"):
        digits = cc + digits
    return digits if 8 <= len(digits) <= 15 else ""


def build_bill_message(invoice):
    co, client = invoice.company, invoice.client
    lines = [f"Dear {client.name},", f"Thank you for shopping at {co.name}.", "",
             f"Bill: {invoice.number} ({invoice.date:%d %b %Y})"]

    items = list(invoice.items.select_related("book"))
    for i in items[:MAX_ITEM_LINES]:
        lines.append(f"- {i.book.title} x{i.quantity} = {tk(i.line_total)}")
    if len(items) > MAX_ITEM_LINES:
        lines.append(f"- ...and {len(items) - MAX_ITEM_LINES} more item(s)")

    lines.append("")
    if invoice.discount:
        lines.append(f"Discount: {tk(invoice.discount)}")
    lines.append(f"Total: {tk(invoice.total)}")
    lines.append(f"Paid: {tk(invoice.paid)}")
    if invoice.due > 0:
        lines.append(f"Due: {tk(invoice.due)}")
        lines.append("Status: Partly paid" if invoice.paid > 0 else "Status: Unpaid")
        outstanding = client.balance
        if outstanding > invoice.due:
            lines.append(f"Your total outstanding balance: {tk(outstanding)}")
    else:
        lines.append("Status: Paid in full. Thank you!")

    if co.phone:
        lines += ["", f"Questions? Call {co.phone}."]
    return "\n".join(lines)


def message_links(phone, text):
    """(whatsapp_url, sms_url); both '' when the number is unusable."""
    number = normalize_phone(phone)
    if not number:
        return "", ""
    body = quote(text, safe="")
    return f"https://wa.me/{number}?text={body}", f"sms:+{number}?body={body}"


def bill_subject(invoice):
    return f"Your bill {invoice.number} from {invoice.company.name}"


def email_link(email, subject, text):
    """mailto: link with subject and body filled in, or '' when there is no usable address."""
    email = (email or "").strip()
    if "@" not in email:
        return ""
    body = quote(text.replace("\n", "\r\n"), safe="")
    return f"mailto:{quote(email, safe='@+.-_')}?subject={quote(subject, safe='')}&body={body}"


def send_bill_email(invoice, body):
    """Send the bill text to the client's email address. Raises on SMTP/network failure."""
    sender = formataddr((invoice.company.name, settings.DEFAULT_FROM_EMAIL))
    EmailMessage(subject=bill_subject(invoice), body=body, from_email=sender,
                 to=[invoice.client.email]).send(fail_silently=False)
