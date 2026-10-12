# BookMart - inventory, billing, accounts and buyer portal

## Run it locally
```
python -m venv venv
venv\\Scripts\\activate            # Windows  (Mac/Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env             # keep DEBUG=1 in it for local use
python manage.py migrate
python manage.py createsuperuser   # this is YOU, the platform operator. Once only.
python manage.py runserver
```
Open http://127.0.0.1:8000/ and sign in, then add every company from `/platform/`.
Without `DATABASE_URL` it uses a local `db.sqlite3` file.

## Deploy
Set these environment variables on the host (never commit them):
`SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` (with https://), `DATABASE_URL` (if the host gives you a database),
and `DJANGO_SUPERUSER_USERNAME` / `DJANGO_SUPERUSER_EMAIL` / `DJANGO_SUPERUSER_PASSWORD`.
- Build command: `./build.sh` (installs, collects static files, migrates, creates the platform operator)
- Start command: `gunicorn bookmart.wsgi`  (also in `Procfile`)
- Free-tier disks are often wiped on redeploy: use a hosted database (`DATABASE_URL`) and a persistent disk for `media/` (company logos).

## Who creates what
- **You** create ONE superuser (platform operator), once. You never create owners with createsuperuser.
- **For each company** you sign in at `/platform/`, click *Add a company*, and fill in its name, logo and the owner's username. The owner account is made for you and the password is shown once.
- **The owner** adds their employees in *Team* and gives them the login. Buyers either use the company's sign-up link or the owner creates their login from the client page.
- **Everybody signs in on the same login page** and chooses Owner / Employee / Buyer.

## Installable app (PWA)
Works on phones and desktops: the browser offers "Install app" (also a button in the sidebar). The icon and name come from the company's logo and name. Browsers only allow installing over **HTTPS** (localhost is fine for testing). Private pages are never stored on the device; offline it shows a friendly "you're offline" page.

The Django data admin is at /django-admin/ (platform operator only).

## Multi-company
- Every record (products, clients, suppliers, bills, payments, purchases, chat, team) belongs to one company. A company can never see, open or change another's data (tests prove it).
- **Add a company:** sign in as platform -> Add a company. Enter its name, logo, what it sells (Book / Product / Medicine ...), and the owner's username. A password is shown once.
- **Block:** Companies page -> Block (with an optional reason). Everyone in that company is signed out and cannot sign in. Nothing is deleted. Unblock any time.
- **Branding:** each company's name, tagline and logo show in the sidebar, login/sign-up pages, and printed bills and receipts. The owner edits them at "Company & logo".
- **Wording:** "What do you sell" and "Extra detail label" rename Book/Author everywhere (Product/Brand, Medicine/Company ...).
- **Buyer sign-up link per company:** `/join/<company-slug>/` (shown on the Company & logo page).
- Bill and receipt numbers run separately per company (every company starts at INV-000001).
- Uploaded logos go to `media/`. In production serve that folder with your web server or object storage.

## What is where
- **Dashboard** `/dashboard/` - tap a box (Sales, Cash, Credit, Money received, Purchases, Stock, Receivable, Payable, Clients) to open its list. Period filter on top.
- **Books & stock** `/inventory/` - quantity, cost price, selling price, stock value. Editing quantity by hand is logged in the stock history.
- **New bill** `/sales/new/` - click a book, it lands on the bill at its selling price. Cash or Credit. Draft -> Confirm. Confirming reduces stock, makes the invoice (INV-000001) and a payment receipt (PAY-000001); the unpaid part becomes receivable.
- **Clients** `/clients/` - history per client, receive later payments (oldest bills first, or pick a bill), create/reset portal login.
- **Suppliers / Purchases** `/suppliers/` - confirming a purchase adds stock, averages the book's cost price, and the unpaid part becomes payable. Pay suppliers later.
- **Receivable / Payable** `/accounts/receivable/`, `/accounts/payable/`
- **Reports** `/reports/` - sales, cash/credit, profit, purchases, books sold/bought, top clients, any date range.
- **Buyer portal** `/portal/` - buyers sign up at /accounts/register/ (a client record is created automatically) or the owner creates the login from the client page.
- **Chat** `/chat/` - employees and buyers write problems; the owner replies. Marks solved/unsolved. Updates every 4 seconds.
- **Team** `/accounts/team/` - owner adds employees.

## Design notes
- Draft bills/purchases change nothing. Only Confirm touches stock and accounts.
- Receivable = confirmed bills - payments. Payable = confirmed purchases - supplier payments.
- Print any bill/receipt with the Print button (browser "Save as PDF" works).
- Styling is plain CSS in `theme/static/css/app.css` - no Tailwind build.
- Run tests: `python manage.py test bookmart`

## Not included yet
Cancelling/returning a confirmed bill, opening balances for old dues, SMS/email, server PDF generation.
