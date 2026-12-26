# Financial-CRM
Finance Management System for Small Businesses


## REST API (v1)

The backend is API-only: the REST API lives under `/api/v1/`, the Django admin under `/admin/`.
Every endpoint requires authentication and only returns the records of the current user's salon
(records of other salons respond with 404). A user belongs to one salon, as `owner` or `master`;
a user without a salon gets a new one.

Interactive docs (log in to `/admin/` first): `/api/v1/docs/`, schema: `/api/v1/schema/`.

### Authentication (SimpleJWT)

| Client | Endpoints | Tokens |
|---|---|---|
| Web | `POST auth/login/`, `POST auth/refresh/`, `POST auth/logout/` | `access` in the body (keep it in memory); `refresh` only in an HttpOnly cookie scoped to `/api/v1/auth/` |
| Mobile | `POST auth/token/`, `POST auth/token/refresh/`, `POST auth/token/blacklist/` | both tokens in the body |

Both take `email` and `password`, and so does `/admin/`. (Older clients may still send the email
in a `username` field.) Django's `username` column holds a random code that nobody uses;
give every user an email, also with `createsuperuser`.

Send the access token as `Authorization: Bearer <access>`. `GET auth/me/` returns the current user.
Refresh tokens rotate on every refresh and the old one is blacklisted. Auth endpoints are
throttled (`API_AUTH_THROTTLE_RATE`, default `10/minute`).

### Registration

`POST auth/register/` (`email`, `password`, optional `salon_name`) creates an inactive user and emails a link to
`<FRONTEND_URL>/confirm-email?uid=…&token=…`. The web client sends both values to
`POST auth/register/confirm/`; after that the user can sign in.
`POST auth/register/resend/` (`email`) sends a new link, at most once a minute. Links work for
3 days. Signing in before that returns 403 with `code: email_not_confirmed`.

### Password and email change

| Endpoint | Notes |
|---|---|
| `POST auth/password/link/` (`email`) | emails a link to `<FRONTEND_URL>/reset-password?uid=…&token=…`; always 204 |
| `POST auth/password/reset/` (`uid`, `token`, `password`) | sets the password and signs the user out everywhere |
| `POST auth/email/change/` (`email`, signed in) | emails a link to the *current* address: `<FRONTEND_URL>/change-email?token=…` |
| `POST auth/email/confirm/` (`token`) | first link: emails one more to the new address (`changed: false`); second link: the email is changed (`changed: true`) |

Links work for 3 days and once; changing the password or email cancels the others.
An email of each kind is sent at most once a minute per user.

### Email settings

Registration and the links above answer 503 until email is configured (with `DJANGO_DEBUG=True` it is open and
emails are printed to the console):

| Variable | Value |
|---|---|
| `FRONTEND_URL` | public address of the web client, e.g. `https://crm.example.com` |
| `DEFAULT_FROM_EMAIL` | sender verified with the mail provider, e.g. `CRM <noreply@example.com>` |
| `BREVO_API_KEY` | Brevo API key (HTTPS; Railway blocks SMTP below the Pro plan) |
| `EMAIL_HOST`, `EMAIL_PORT` (587), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` | SMTP with STARTTLS, used when there is no `BREVO_API_KEY` |

`API_REGISTER_THROTTLE_RATE` (default `10/hour`) limits requests that send emails per client IP.

Optional env vars: `JWT_ACCESS_TOKEN_MINUTES` (15), `JWT_REFRESH_TOKEN_DAYS` (7),
`JWT_REFRESH_COOKIE_SAMESITE` (`Lax`), `API_NUM_PROXIES` (unset: number of proxies in
front of the app, so throttling uses the real client IP from `X-Forwarded-For`).

The web frontend ([Financial-CRM-frontend](https://github.com/sind14/Financial-CRM-frontend))
is served by its own Caddy service, which proxies `/api/*` here. The browser therefore
talks to one origin: no CORS setup is needed and the refresh cookie stays first-party.
Add the host the proxy uses (e.g. `financial-crm.railway.internal`) to `DJANGO_ALLOWED_HOSTS`.

### Resources

| Endpoint | Notes |
|---|---|
| `payments/` | CRUD; filters `payment_type`, `date_from`, `date_to`, `client`, `master`; income can be linked to a master |
| `payment-services/` | CRUD |
| `monthly-expenses/` | CRUD; creating one adds this month's expense payment, editing updates it |
| `masters/` | CRUD; a master with visits cannot be deleted, archive with `is_active: false` |
| `clients/` | CRUD with `visits_count`, `last_visit`, `total_spent` |
| `clients/search/?q=` | up to 10 matches by name, surname or phone |
| `clients/{id}/payments/` | the client's income payments |
| `salon/` | `GET`, `PATCH` (`name`, owner only); `auth/me/` includes it too |
| `statistics/` | totals, current month and per-month breakdown |

Lists are paginated (`?page=`, 50 per page).

### Moving records from users to salons

Records still have `owner` (the user) next to `salon`, so the previous release keeps working if this
one is rolled back. After a deploy or a rollback run `python manage.py check_salons`: it attaches
records saved without a salon and compares the totals. The next release drops `owner`.
