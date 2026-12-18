# ChipGear

![CI](https://github.com/Dynam1keee/ChipGear/actions/workflows/ci.yml/badge.svg?branch=main)

ChipGear is an online store for computer hardware. The backend is a Django REST API. The frontend is a single-page app built with React 19 and TypeScript.

The application supports SQLite and Oracle Database through `python-oracledb`. Production currently uses SQLite. Oracle configuration and SQLite-to-Oracle data transfer have been prepared and tested separately; production has not been switched to Oracle.

**Live Demo:** [Visit ChipGear](http://92.5.126.107/)

**Note:** The website is accessible via HTTP only. Use `http://` instead of `https://`.

The first version of the site (server-rendered Django templates) is kept in the branch `legacy-django`.

## Features

- Product catalog with categories, filters (price, manufacturer, specifications), sorting and pagination. Filters are kept in the URL, so every result can be shared.
- Product search with suggestions while you type.
- Product page with images, key specifications and a full specification table.
- "Top sales" on the home page (it appears after enough products have been sold).
- "Customers also buy with this item" (based on real orders) and "Recently viewed" (saved in the database for users and in the session for guests).
- Shopping cart for guests and users, with a quick preview in the header.
- Registration, login and a profile page.
- Checkout and order history.
- PC builder: pick parts for each slot, with compatibility checks (socket, memory type, case form factor, cooler support and estimated power), then add the whole build to the cart.
- Sticky header, responsive layout for phones, page titles for every page.
- Django administration panel for products, orders and users.

## Screenshots

### Home
![Home](docs/screenshots/home.png)

### Product catalog
![Product catalog](docs/screenshots/catalog.png)

### Product page
![Product page](docs/screenshots/product.png)

### PC builder
![PC builder](docs/screenshots/builder.png)

### Shopping cart
![Shopping cart](docs/screenshots/cart.png)

### Mobile layout
![Mobile layout](docs/screenshots/mobile.png)

The folder `screenshots/` keeps the interface of the first version of the site.

## Technologies

**Backend**

- Python 3.12
- Django 6.1.4 and Django REST Framework 3.18.3
- SQLite and Oracle Database support through `oracledb` 26.2.0
- Pillow
- Gunicorn (production WSGI server)

**Frontend**

- React 19 and TypeScript (strict mode)
- Vite
- React Router
- TanStack Query (server state, caching)
- Plain CSS with design tokens, no UI library

**Tooling**

- GitHub Actions: backend tests and the frontend build on pushes and pull requests; the deployment workflow targets `main`

## Installation and Setup

### 1. Clone the repository

```bash
git clone https://github.com/Dynam1keee/ChipGear.git
cd ChipGear
```

### 2. Check Python version

Use Python 3.12, which is also the version used by CI and the current production environment.

Check your Python version:

```bash
python --version
```

Make sure the output shows Python 3.12 before proceeding.

### 3. Create a virtual environment

**Windows:**

```bash
py -3.12 -m venv .venv
.venv\Scripts\activate
```

**Linux / macOS:**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
```

### 4. Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 5. Configure environment variables

Create a `.env` file in the project root directory.

Generate a Django secret key by running:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Copy the generated key and add the following variables to your `.env` file:

```env
DJANGO_SECRET_KEY=your-generated-secret-key
DJANGO_DEBUG=True
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
DB_ENGINE=sqlite
```

Replace `your-generated-secret-key` with the key generated in the previous step.

`DJANGO_SECRET_KEY` is required. `DJANGO_DEBUG` enables development mode, `DJANGO_ALLOWED_HOSTS` specifies the allowed host names, and `DB_ENGINE` selects the database backend. Supported values are `sqlite` and `oracle`; use `sqlite` for the local setup below. Local development with `DJANGO_DEBUG=True` defaults to SQLite if `DB_ENGINE` is omitted, but setting it explicitly is recommended. With `DJANGO_DEBUG=False`, `DB_ENGINE` must be set explicitly.

**Note:** `DJANGO_DEBUG=True` is intended for local development only. Do not enable it in a production environment.

The `.env` file should not be committed to the repository.

#### Oracle configuration

To use Oracle instead of SQLite, set `DB_ENGINE=oracle` and provide the connection and Wallet settings:

```env
DB_ENGINE=oracle
ORACLE_DSN=chipgear_low
ORACLE_USER=your_oracle_username
ORACLE_PASSWORD=your_oracle_password
ORACLE_CONFIG_DIR=/path/to/wallet
ORACLE_WALLET_LOCATION=/path/to/wallet
ORACLE_WALLET_PASSWORD=your_wallet_password
```

Keep passwords and Wallet files outside Git. `ORACLE_CONFIG_DIR` and `ORACLE_WALLET_LOCATION` must point to the Wallet configuration and files used by your environment. The Oracle backend is available in the code, but production continues to use SQLite until a separately planned data migration and cutover.

### 6. Apply database migrations

Migrations create the database schema. The local SQLite database file (`db.sqlite3`) is a runtime file ignored by Git; a fresh database does not automatically include catalog records.

Run:

```bash
python manage.py migrate
```

### 7. Run the development server

```bash
python manage.py runserver
```

Open the application in your browser:

http://127.0.0.1:8000/

## Frontend (React + TypeScript)

The frontend lives in the `frontend/` folder and uses the JSON API under `/api/`. Use Node.js 22, the version configured in CI.

Start Django and the frontend in two terminals:

```bash
# terminal 1 (project root)
python manage.py runserver

# terminal 2
cd frontend
npm ci
npm run dev
```

Open http://localhost:5173. Vite forwards `/api`, `/admin`, `/static` and `/media` to Django on port 8000, so no CORS settings are needed.

Use `npm ci` (not `npm install`): it installs the exact versions from `package-lock.json`. To check types and build the production bundle:

```bash
npm run build
```

### API

All endpoints are under `/api/`. Authentication uses Django sessions with CSRF protection.

| Endpoint | Purpose |
| --- | --- |
| `/api/categories/`, `/api/filters/` | Categories and filter options |
| `/api/products/`, `/api/products/<slug>/` | Product list (filters, sorting, pages) and one product |
| `/api/products/<slug>/related/`, `/api/products/<slug>/view/` | Bought together and recording a product view |
| `/api/search-suggestions/`, `/api/top-sales/`, `/api/recently-viewed/` | Search hints, top sales, viewing history |
| `/api/auth/csrf/`, `/api/auth/me/`, `/api/auth/login/`, `/api/auth/register/`, `/api/auth/logout/` | Accounts |
| `/api/cart/`, `/api/cart/items/`, `/api/cart/items/<id>/` | Cart |
| `/api/orders/` | Order history and checkout |
| `/api/builder/`, `/api/builder/<slot>/`, `/api/builder/<slot>/options/`, `/api/builder/add-to-cart/` | PC builder |

### Known limitations

- It is a single-page app without server-side rendering, so search engines and link previews see only the general page title and description.
- There is no rate limiting on login.
- Products without a photo show a placeholder image.

## Running tests

Set the same environment variables as for the development server (at least `DJANGO_SECRET_KEY`) and run:

```bash
python manage.py test
```

The same backend tests and frontend build run in GitHub Actions on pushes and pull requests. The deployment workflow targets `main`; production uses SQLite at present.

## Administration

To create an administrator account, run:

```bash
python manage.py createsuperuser
```

Then start the development server and open:

http://127.0.0.1:8000/admin/

The local SQLite database and `.env` file are ignored by Git. Do not commit credentials, Wallet files, or local database files.

## Static and Media Files

Uploaded product images live in `media/`; during development Django serves them when `DJANGO_DEBUG=True`.
The only static files Django has left are those of the admin panel. For deployment collect them with:

```bash
python manage.py collectstatic --noinput
```

## Project Structure

```text
ChipGear/
│
├── api/                # JSON API (DRF) used by the React app
├── builder/            # PC builder: compatibility rules and saved builds
├── carts/              # Shopping cart models and helpers
├── goods/              # Product catalog and categories (models, admin)
├── orders/             # Orders (models, admin)
├── users/              # User model and forms
├── site_app/           # Project configuration and settings
├── frontend/           # React + TypeScript single-page app
│   └── src/            # pages/, components/, api.ts (requests), queries.ts (TanStack Query)
│
├── fixtures/goods/import/ # Product catalog JSON data
├── media/              # Uploaded media files
├── docs/screenshots/   # Screenshots for this README
├── screenshots/        # Screenshots of the first version of the site
│
├── db.sqlite3          # Local runtime SQLite database (not committed)
├── manage.py
├── requirements.txt
└── .env                # Local environment variables (not included in repository)
```
