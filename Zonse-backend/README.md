# Zonse Homes Backend

This backend provides the API foundation for the Zonse Homes marketplace.

## Supported runtime

The backend targets **Python 3.11**. The Docker image uses `python:3.11-slim`; the dependency versions are pinned in `requirements.txt`.

Runtime verification on 2026-10-30 used Python 3.11.9 in `Zonse-backend/.venv` with the declared dependencies. The complete pytest suite passed. The Docker image built, and a dedicated isolated Docker Compose PostgreSQL/backend project reached healthy status; API health, readiness, OpenAPI, initial migration, and Alembic schema-drift checks passed. The unrelated existing containers and volumes were not modified.

## Local Python development

From `Zonse-backend/`, create and activate a virtual environment, then install the pinned dependencies:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS/Linux, use `python3.11 -m venv .venv` and `source .venv/bin/activate`.

Copy the safe sample environment file from the repository root to `Zonse-backend/.env` and set local values as needed. Never commit `.env`. Docker Compose reads this file for Compose variable substitution. A Python process started directly does not load `.env` automatically; set its configuration in the shell. For example, with the Compose local-development defaults and a database started by Compose:

```powershell
Copy-Item ..\.env.example .env
docker compose up -d db
$env:POSTGRES_SERVER = "localhost"
$env:POSTGRES_PORT = "5432"
$env:POSTGRES_USER = "zonse_user"
$env:POSTGRES_PASSWORD = "zonse_password"
$env:POSTGRES_DB = "zonse_db"
python -m alembic upgrade head
python -m uvicorn app.main:app --reload
```

The project owner reviewed historical `.env` path entries as part of the transition from a personal GitHub repository to a work-account repository and confirmed that no credentials were exposed. No credential rotation was performed or requested, and this project does not rewrite Git history.

## Configuration

The service reads `PROJECT_NAME`, `API_V1_STR`, `POSTGRES_SERVER`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, and `POSTGRES_PORT` from the process environment. `SQLALCHEMY_DATABASE_URI` may be provided to override the assembled PostgreSQL URL. Session settings are `ENVIRONMENT`, `SESSION_COOKIE_NAME`, `SESSION_LIFETIME_SECONDS`, `SESSION_COOKIE_SAMESITE`, and comma-separated `SESSION_CSRF_TRUSTED_ORIGINS`. Report abuse protection uses `REPORT_IP_HASH_SECRET`; production requires a dedicated secret of at least 32 bytes, shared by every API instance using the same database. Provider-neutral featured-payment callbacks use `FEATURED_PAYMENT_WEBHOOK_SECRET`, a dedicated secret of at least 32 bytes shared with the payment gateway; callbacks remain unavailable until it is configured. `SESSION_COOKIE_SECURE` can explicitly enable Secure cookies outside production; production always requires it to be enabled. `SameSite=None` is rejected unless Secure is enabled. In production, database connection settings must be explicitly supplied; the built-in localhost/PostgreSQL defaults and known sample passwords are rejected. An explicit production `SQLALCHEMY_DATABASE_URI` must contain a non-placeholder password. Media configuration uses `MEDIA_STORAGE_PROVIDER` (`local` in development, mandatory `r2` in production), `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET_NAME`, and optional `MEDIA_PUBLIC_BASE_URL`. Set R2 credentials only through deployment secret management; never use R2's public bucket endpoint for delivery. `MEDIA_PUBLIC_BASE_URL`, when set, must be an HTTPS CDN/proxy in production and route back to the application media API. Upload limits are `MAX_IMAGE_UPLOAD_BYTES` (10 MiB), `MAX_IMAGES_PER_LISTING` (20), `MAX_IMAGE_WIDTH` (4000), and `MAX_IMAGE_HEIGHT` (4000). The root `.env.example` lists development values and placeholders. Docker Compose passes database, report, featured-payment, session, and media settings to both API and worker. Keep production credentials in your deployment's secret-management configuration and set `ENVIRONMENT=production`.

## API structure

The application is assembled in `app/main.py`. It registers exception handlers and includes the central router in `app/api/router.py`; that router mounts the v1 router under the configured `/api/v1` prefix. Versioned endpoint modules live under `app/api/v1/endpoints/`. Liveness and readiness are provided by `health.py`.

Property request and response schemas are defined in `app/schemas/property.py`. Authenticated listing managers use `POST /api/v1/properties` to create a draft, `GET /api/v1/properties` to list their own listings (default `limit=20`, maximum `100`, and `offset=0`), `GET /api/v1/properties/{property_id}` to retrieve one, and `PATCH /api/v1/properties/{property_id}` to edit a draft or changes-requested listing. Lifecycle actions use `POST /api/v1/properties/{property_id}/submit`, `/pause`, `/mark-rented`, `/mark-sold`, and `/archive`. Every operation requires an assigned listing-manager role and enforces `owner_id` ownership; advertisers cannot publish or make moderation decisions. Updates cannot change lifecycle or system-managed fields. Response schemas omit contact values unless `show_contact_details` is enabled.

Visitors can browse published listings without authentication at `GET /api/v1/discovery/properties`. It supports `search`, `intent`, `property_type`, `city`, `district`, `neighborhood`, `min_price`, `max_price`, `bedrooms`, `bathrooms`, `limit` (default `20`, maximum `100`), and `offset` (default `0`). Results are newest-first with a stable ID tie-breaker; only published listings are returned, and advertiser contact fields are omitted unless `show_contact_details` is enabled.

Submitted listings enter `pending_review` and remain absent from public discovery until an assigned `moderator` or `admin` approves them. Authorized reviewers use `GET /api/v1/admin/moderation/listings` and the `POST /api/v1/admin/listings/{property_id}/approve`, `/request-changes`, `/reject`, `/remove`, `/hide`, and `/restore` actions; each action requires a reason and may include private moderator notes where supported. The administrator-only `GET /api/v1/admin/dashboard` summarizes listing counts by status, report counts by status, and moderation backlog counts for pending listings and open reports. Removal changes the listing status to `removed`, following the existing lifecycle transitions. Temporary moderation hiding uses a separate `moderator_hidden` visibility flag, never the advertiser-controlled `paused` status, and excludes the listing from public and featured-homepage discovery without changing its lifecycle status. Restore clears only the moderation-hidden flag; it does not change the current lifecycle status, so an expired, paused, rented, sold, or otherwise ineligible listing is not republished. A permanently removed listing cannot be restored by this operation. Hide, restore, and removal actions are recorded in `moderation_action_logs`; internal reasons and notes are not returned by advertiser or public listing schemas. Audit-log reading is restricted to administrators, and no API operation edits audit records. Role provisioning is not available through a public API.

Administrators manage property categories through `GET`/`POST /api/v1/admin/reference/categories` and `PATCH /api/v1/admin/reference/categories/{category_slug}`. Existing categories are seeded by the reference-data migration; categories can be deactivated rather than deleted, and only active categories can be assigned to new or updated listings. Public clients can retrieve active categories at `GET /api/v1/reference/categories`. Location reference records are administered through `GET`/`POST /api/v1/admin/reference/locations` and `PATCH /api/v1/admin/reference/locations/{location_id}`. Records support the region, district, city, town, and neighborhood hierarchy with aliases; parent locations must be active and have the expected type. Public lookup at `GET /api/v1/reference/locations` returns active records and supports `kind` and `parent_id` filters. Existing listing location text fields remain compatible and are not rewritten by reference-data changes.

Administrators suspend and restore accounts through `POST /api/v1/admin/accounts/{user_id}/suspend` and `/restore`. Suspending an active account revokes its outstanding sessions in the same transaction; restoring is limited to previously suspended, still-enabled accounts with confirmed email, and does not revive revoked sessions. Administrators cannot suspend their own account. Listing disablement is available through the moderator/admin hide and removal operations above.

Administrators assign or remove system roles through `PUT` and `DELETE /api/v1/admin/accounts/{user_id}/roles/{role}`. These operations require administrator authorization, reject duplicate/no-op changes, and record before/after role state in `admin_action_logs`. The application prevents role changes and account suspension from removing the last active administrator. Moderators cannot change system roles.

The first administrator is provisioned only by the deployment operator, using `python -m app.cli.bootstrap_admin <existing-account-email>` from `Zonse-backend/`. Set `ZONSE_BOOTSTRAP_OPERATOR_ID` in the deployment environment to a non-empty identity of at most 255 characters, with no tabs or line breaks; this configured value is the sole source of operator identity, with no OS or interactive fallback. Configure `ADMIN_BOOTSTRAP_SECRET` through the deployment secret manager as a one-time secret of at least 32 bytes; the command separately prompts for it without echoing. The target must be an existing active account with confirmed email. The command records the exact configured operator identity and target in the single immutable `admin_bootstrap_audits` record, atomically with the admin role assignment. A database lock and one-record constraint prevent concurrent or repeated bootstrap; any pre-existing administrator also disables bootstrap. Remove the bootstrap secret from the deployment secret manager after successful use. No HTTP bootstrap endpoint exists.

Administrator changes to accounts, reference categories and locations, and featured packages, settings, and promotions are recorded transactionally in `admin_action_logs`, with actor, action, entity, and before/after state where applicable. Administrators can read the paginated log at `GET /api/v1/admin/action-logs`; records cannot be edited through the API. Listing moderation and report-review actions continue to use their dedicated `moderation_action_logs` audit trail.

Public discovery returns scoped `verification_labels` and `verification_disclaimers`; it does not return private evidence references or reviewer reasons. Labels are limited to **Email confirmed**, **Phone confirmed**, **Agent identity reviewed**, **Business/agency certified**, **Property ownership documents reviewed**, **Property title documents reviewed — not legal title certification**, **Listing accuracy reviewed**, and the applicable **Authority to sell/rent reviewed** label. Property checks are separate review types; a listing-detail fingerprint prevents a review label from persisting after its claims or images change. An agent identity label is shown only for an assigned agent role and a current review of the profile identity. A business/agency label requires an active representative/admin membership and a current, audited certification for an active organization; it applies only to the organization and never verifies the listed property. The public disclaimers explicitly state these limitations and that unlabelled claims are not independently verified.

Verification decisions are administrator-only. `GET`/`POST /api/v1/admin/verifications/properties/{property_id}` review property ownership, title-document scope, listing accuracy, and authority to sell or rent; `GET`/`POST /api/v1/admin/verifications/agents/{user_id}` reviews agent identity. A `reviewed` decision requires private evidence references and every decision requires a reason. References, reasons, actor, scope, decision, and timestamp are retained in append-only `verification_reviews` rows and exposed only to administrators. `GET /api/v1/admin/verifications/businesses/{organization_id}/submissions` and `POST /api/v1/admin/verifications/businesses/{organization_id}` use the existing private submission documents and business-review audit records; certification requires a pending submission and selected evidence documents. The API does not expose a universal “Verified Property” state or assert legal title certification.

Authenticated users request phone confirmation through `POST /api/v1/auth/phone-verification/request` and confirm through `/confirm`. The code is a one-time, digest-stored token bound to the account and requested phone number. The default phone delivery adapter is intentionally unconfigured and returns `503`; deployment must supply an SMS provider adapter before phone confirmation can be used. No code is returned to the caller, and no delivery fallback is used.

Featured listing packages are configured by administrators at `/api/v1/admin/featured/packages` with separate weekly and monthly prices for `area` and `homepage` placements. No prices are seeded: administrators must configure each package and enable it before it appears in `GET /api/v1/featured/packages`. An advertiser creates an owner-scoped pending order with `POST /api/v1/featured/orders` after selecting a package; area orders must target the listing's own city and may further narrow to its district or neighborhood. A signed `POST /api/v1/featured/payment-webhook` callback is the only payment-confirmation path. Its `X-Payment-Signature` is the lowercase hexadecimal HMAC-SHA256 of the exact request body using `FEATURED_PAYMENT_WEBHOOK_SECRET`; the JSON includes `order_id`, `payment_reference`, `status`, `amount`, and `currency`. The server validates the signature and the recorded order amount/currency before activation. A real gateway checkout adapter is not included; configure a gateway to create/collect payment for the returned order and send the documented signed callback. Promotions start only after successful payment, only while the listing is still published, and expire after 7 days (`weekly`) or 30 days (`monthly`); expired promotions are excluded from discovery by their UTC timestamps.

Area promotions are ranked ahead of ordinary listings only when discovery includes a city, district, or neighborhood filter, and only within the promoted location context. Their public response includes `is_featured`, `featured_placement`, and `featured_expires_at`. Authenticated homepage placements are returned separately by `GET /api/v1/discovery/featured/homepage`; administrators can set an optional global concurrent homepage inventory limit at `/api/v1/admin/featured/settings` (null means unlimited). Admin-only `/api/v1/admin/featured/orders` and `/api/v1/admin/featured/promotions` expose payment fulfillment, promotion dates, and performance counts. Authenticated users can record one view and one interaction per promotion per UTC day through `POST /api/v1/featured/promotions/{promotion_id}/events`; these counters are unique-user daily events, not anonymous impression counts. Paid orders that cannot be fulfilled because a listing is no longer published or homepage inventory is full remain visible to administrators as blocked for operational reconciliation.

Visitors can report a published listing at `POST /api/v1/properties/{property_id}/reports` with one of the reason codes `suspected_scam`, `duplicate`, `misleading_details`, `wrong_price`, `unavailable`, `inappropriate_content`, or `other`, and optional explanatory text. Anonymous and authenticated reports receive only a generic acknowledgement. Reports and reporter associations are private; report submission does not change listing or advertiser status. A reporter cannot submit another report for a listing while their earlier report is open, or resubmit the same reason and normalized description after resolution. Moderators and administrators retrieve reports at `GET /api/v1/admin/reports` and review them at `POST /api/v1/admin/reports/{report_id}/resolve`; review requires a reason and may include private notes. Review records use `moderation_action_logs`, and report responses omit IP digests and internal notes.

Report submissions are limited to three per authenticated account and ten per source IP in a rolling 24-hour window; the IP limit also applies to authenticated reporters. The database stores only an HMAC digest of the normalized source IP, not the raw address. PostgreSQL transaction advisory locks serialize limit checks across API workers sharing the database. Uvicorn supplies `request.client.host` from forwarded headers only when the immediate peer is trusted; its default `FORWARDED_ALLOW_IPS` is `127.0.0.1`, and Docker Compose passes this setting through. For deployments behind a proxy, set `FORWARDED_ALLOW_IPS` to the comma-separated IP addresses of the trusted proxy peers, and configure the proxy to overwrite/sanitize `X-Forwarded-For`. Do not use `*` unless network controls ensure only the trusted proxy can reach the application. The application does not read caller-supplied forwarding headers itself; if the proxy is not trusted by Uvicorn, requests will share the proxy's peer address for IP-based limits. These report-specific limits are not a general API rate limiter.

Listing managers can upload JPEG, PNG, or WebP images to an owned draft or changes-requested listing with `POST /api/v1/properties/{property_id}/images` using multipart field `image_file`. The API decodes and validates the bytes and limits uploads to 10 MiB, 4000×4000 pixels, and 20 images per listing; MIME headers and client filenames are not trusted. The exact uploaded original is preserved in private object storage. A durable PostgreSQL job is committed with its metadata; the separate `python -m app.cli.process_media` worker retries processing failures and generates EXIF-free compressed WebP thumbnail (320 px), medium (960 px), and large (1600 px) variants. Until processing is ready, the asset is not publicly available; the response and listing detail expose its processing status. Moderation approval marks attached assets approved, and approval is blocked while any image is still processing. Draft/changes-requested previews require the owner or a moderator/admin session; public delivery requires a published, visible listing and an approved, ready asset. Private responses are `private, no-store`; approved responses include CDN-compatible `Cache-Control`, `ETag`, and `nosniff` headers. Configure the R2 bucket with public access disabled and do not bind an R2 public custom domain. The optional `MEDIA_PUBLIC_BASE_URL` must proxy the application media endpoint; the API is the only public gate to private R2 objects. `DELETE /api/v1/properties/{property_id}/images/{image_id}` removes metadata transactionally and queues retryable object deletion. The worker reconciles stale unreferenced objects after a 24-hour grace period. Local storage is for development only; production requires R2. Existing local-volume objects may require a one-time owner-approved migration before switching a deployment with historical uploads to R2.

### Migrating legacy local property images

Run the migration from `Zonse-backend/` against the database and local upload volume that contain the existing property-image records/files. First apply the current Alembic migrations, including `20261109_0019`, and configure `MEDIA_STORAGE_PROVIDER` plus the target provider settings in the process environment or deployment secret manager. The command does not load or print `.env` values. It scans legacy managed `/uploads/<uuid>.<ext>` rows in ascending image-ID batches; use a smaller `--batch-size` to bound memory and work per batch. A dry run is the default and does not upload objects or change database records:

```powershell
python -m app.cli.migrate_legacy_media migrate --dry-run --batch-size 100
python -m app.cli.migrate_legacy_media migrate --execute --batch-size 100
```

Execution uploads each unchanged original to a deterministic object key, reads it back and verifies the byte length and SHA-256 digest, then transactionally associates the existing image row and queues its normal processing job. It never deletes a local original. If interrupted or a transfer/database operation fails, rerun the same command: already-associated rows are skipped, and incomplete rows safely retry the same object key. Review the JSON counts and unresolved image IDs; missing files, invalid images, transfer failures, and database failures are reported without credentials or object-provider errors.

Keep the media worker running until migrated assets report `ready`; local originals remain available during that interval. Cleanup is a distinct operator action. Its default dry run verifies the ready asset, required variants, local source bytes, and exact original-object digest. Only after reviewing that report run the explicit cleanup operation:

```powershell
python -m app.cli.migrate_legacy_media cleanup --dry-run --batch-size 100
python -m app.cli.migrate_legacy_media cleanup --execute --batch-size 100
```

Cleanup removes only the tracked local file after verification and clears its source marker after the database update succeeds. If the process is interrupted after file removal, the next cleanup run verifies the remote original and safely finishes the marker update. Do not remove the old upload volume until migration and cleanup reports show no unresolved records and the application has been verified against the target provider.

Registration uses the reusable credential service in `app/security/credentials.py`. It normalizes email addresses, validates the Task 2C password policy, stores Argon2id hashes, sets accounts to `pending_verification`, blocks duplicate case-variant emails, and never exposes password hashes in public responses. `POST /api/v1/auth/login` reuses that credential-authentication service, creates a new opaque server-side session only after eligible authentication succeeds, and returns safe user information. `POST /api/v1/auth/logout` revokes the cookie's session and clears the cookie; repeated logout is safe. `GET /api/v1/auth/me` returns the authenticated user and authoritative assigned roles.

## Profiles, email verification, and password recovery

`GET /api/v1/users/me` and `PATCH /api/v1/users/me` require an authenticated session. The private profile response includes the account email, display name (`full_name`), phone number, verification timestamps, account status, and timestamps; it excludes credentials, role assignments, and private business-verification documents. Only `full_name` and `phone_number` are editable. They are trimmed and length-validated; either can be cleared with `null`. Changing or clearing a phone number clears `phone_verified_at`. Email, roles, account status, password data, and verification state are not profile-editable. There is no public advertiser-profile endpoint, so private contact details and verification documents are not exposed as public profile information.

Email verification uses `POST /api/v1/auth/email-verification/request` and `/confirm`. The request returns a generic `202` response for known and unknown addresses when delivery is configured. A pending account becomes active after verification only if it is still enabled; suspended and disabled accounts retain their status. Password recovery uses `POST /api/v1/auth/password-recovery/request` and `/confirm`. Requests use the same generic response. Confirmation applies the existing Task 2C password policy and Argon2id service, consumes the token in the same transaction as the password change, invalidates other outstanding recovery tokens, and revokes every server-side session. It does not sign the user in.

Both workflows generate random, purpose-bound tokens and persist only SHA-256 digests. Email-verification tokens expire after 24 hours; recovery tokens expire after one hour. Tokens are single-use, previous outstanding tokens are superseded when a new one is issued, and a database-backed 60-second per-account cooldown limits token generation. Raw tokens are sent only to the delivery adapter; they are not returned in API responses or logged. Confirmation failures have a generic response.

No email provider has been selected or configured. The default `get_email_delivery()` dependency is deliberately unavailable and both request endpoints return the same `503` without looking up the submitted address or creating a token. The included `MemoryEmailDelivery` is for automated tests only and refuses to initialize when `ENVIRONMENT=production`. A provider can be integrated by implementing the `EmailDelivery` contract and binding it to that dependency; message bodies are kept in `app/security/email_templates.py`. Delivery is scheduled as an in-process background task after the token transaction commits, and delivery failures produce a sanitized server log entry. This is not a durable queue and does not claim delivery when no provider is configured. Provider selection, credentials/secret management, and production-grade durable delivery remain owner decisions. No general IP-based API rate limiter is implemented. Listing reports have their own PostgreSQL-backed IP/account limits; the per-account email-token cooldown is also enforced across API instances sharing the database.

## Browser sessions and authorization

Session tokens are generated from 32 cryptographically random bytes and delivered only in the configurable `zonse_session` cookie. PostgreSQL stores only the token's SHA-256 digest in `user_sessions`; the raw token is never persisted or returned in response JSON. Sessions have an absolute configurable lifetime (24 hours by default), creation and expiration timestamps, and a revocation timestamp. Each successful login rotates and revokes any existing presented session when its cookie is present. Logout revokes the current token, and `revoke_all_user_sessions()` supports server-side revocation of every session for a user. Sessions are not refreshed on activity; expiration is absolute.

The cookie is HttpOnly, scoped to `/`, and uses `SameSite=Lax` by default. It is Secure automatically when `ENVIRONMENT=production`; insecure production settings and `SameSite=None` without Secure fail configuration at startup. A frontend on a different site must explicitly use `SESSION_COOKIE_SAMESITE=None` (with Secure enabled) to send cookies cross-site. The CSRF policy combines SameSite with exact origin validation on unsafe methods: when `Origin` or `Referer` is present, it must match the request origin or an explicitly configured `SESSION_CSRF_TRUSTED_ORIGINS` entry. Cross-origin `Origin` and `Referer` values are rejected. An unsafe request carrying a session cookie is also rejected if both headers are absent; unauthenticated requests without them remain supported for non-browser clients. Configure trusted frontend origins explicitly when the browser app is hosted on another origin. Frontends using cross-origin cookies must also use credentialed requests and the corresponding CORS policy; CORS is not configured by this task.

Reusable session and authorization dependencies are in `app/security/sessions.py` and `app/security/authorization.py`. Authentication checks server-side session digest, expiry, revocation, current account status, activation, and verified email. Role guards query `user_roles` on every request and allow access when any requested role is assigned; the legacy `users.role` field is not authoritative. Public registration cannot request roles or assign admin. No admin bootstrap or admin self-service endpoint is provided. Before provisioning is implemented, the owner must approve who may assign admin, identity/approval controls, audit requirements, emergency revocation, and the bootstrap process.

Role grants do not establish property ownership. The property-scoped dependency checks `Property.owner_id` directly and returns the same not-found response for absent and non-owned properties. There are no property-manager/agent assignment tables, so those roles satisfy only the listing-manager role check and can manage only listings they own; role membership never grants access to another advertiser's listing. No distributed login rate limiting is implemented or claimed.

Application errors use this JSON shape:

```json
{
  "error": {
    "code": "not_found",
    "message": "Resource not found"
  }
}
```

Validation errors return `422` with `error.code` set to `validation_error` and sanitized field locations/messages. Database constraint conflicts return `409`; database operation failures return a generic `503`; unexpected errors return a generic `500`. Internal exception details and submitted values are not included in error responses. FastAPI's OpenAPI and request-validation behavior remains enabled.

## Database migrations

Alembic is the version-controlled schema migration system. The application does not create database tables automatically at startup. Apply migrations before starting the API.

From `Zonse-backend/` with the configured database environment:

```powershell
# Create a migration after changing SQLAlchemy models; review the generated file.
python -m alembic revision --autogenerate -m "describe schema change"

# Inspect revisions and the database's current revision.
python -m alembic history
python -m alembic current

# Apply all pending migrations.
python -m alembic upgrade head
```

Downgrades can remove schema objects and data. Review the migration's `downgrade()` first, take an appropriate backup, and confirm the target database before running:

```powershell
python -m alembic downgrade -1
```

Do not run a downgrade against a production database without explicit approval.

If a database already contains application tables, do not apply the initial migration blindly: first compare its schema and migration state, then plan an approved Alembic baseline.

## Identity data model

The additive identity foundation is introduced by Alembic revision `20261030_0002`; the initial migration remains unchanged. It adds user account status, verification timestamps, optional phone number, a nullable unique canonical-email field, and update timestamps. Existing email values are not normalized or copied into `canonical_email` because legacy data has not been audited for collisions. New account-writing code must set and validate the canonical value before it treats that column as a login identifier. Revision `20261030_0003` adds `user_sessions` with a cascading user foreign key, unique token digest, creation/expiry/revocation timestamps, an expiry constraint, and a user/expiry index. Revision `20261030_0004` adds digest-only `user_action_tokens` for email verification and password recovery; its downgrade removes only that token table and index.

Legacy role values remain in `users.role` for compatibility and are not automatically copied into the new `user_roles` association. Existing users are conservatively assigned `pending_verification`, except legacy rows explicitly marked inactive are assigned `disabled`. This avoids activating accounts without email verification. The old role field and `is_active` are retained; no authentication endpoints are implemented by this schema migration.

The schema also provides organizations, revocable organization memberships, organization-level business verification state, submissions, private document references, and review history. Verification documents are represented only by opaque storage references; document upload and public document APIs are not implemented. Certified Business status concerns business identity and registration review only, not property ownership or listing accuracy.

The revision downgrade drops these new identity and organization tables and columns, including any data written to them after upgrade. Back up and review the target before any downgrade; never downgrade a database containing identity data without explicit approval.

## Password security foundation

New password hashes use `pwdlib` with Argon2id (`time_cost=3`, `memory_cost=65536` KiB, `parallelism=4`, 32-byte output, and a 16-byte random salt). Verification accepts only Argon2id hashes whose resource parameters do not exceed those configured limits; unsupported, malformed, or over-limit hashes fail closed. The service is in `app/security/passwords.py`; use `hash_password()` for new credentials, `verify_password()` to verify, and `verify_password_and_update()` to obtain a replacement only after successful verification. `password_hash_needs_rehash()` checks the configured algorithm and parameters, but a true result for an unsupported format does not mean that format can be verified or safely upgraded.

The policy requires at least 12 Unicode code points and caps input at 1024 UTF-8 bytes. Unicode is encoded as UTF-8 without normalization; inputs are never truncated. No character-class composition rule is imposed. Verification applies the same length and encoding checks as new-password validation. Public user responses use `UserResponse` and omit `hashed_password` and internal canonical-email data.

For a future service, call `hash_password(password)` when storing a new credential. Use `verify_password(candidate, stored_hash)` for a check, or `verify_password_and_update(candidate, stored_hash)` when the caller can persist an optional replacement hash in the same authenticated workflow. Never update a stored hash based only on `password_hash_needs_rehash()`; that helper does not authenticate the user.

No prior hashing or password-verification implementation was found in the repository, and the actual legacy database hash formats have not been audited. Verification therefore accepts only well-formed Argon2id hashes and fails closed for unknown or malformed formats. Do not overwrite or migrate existing password values without an owner-approved data audit. The eventual login flow must provide a safe password-reset path for accounts with unrecognized hashes.

## Docker development

Build the production-safe image from `Zonse-backend/`:

```powershell
docker build -t zonse-homes-api .
```

The image includes only the application, Alembic files, and dependency manifest. `.dockerignore` excludes local environment files, Git metadata, virtual environments, caches, tests, and local uploads. The image's default command runs Uvicorn without `--reload`.

Docker Compose is the development workflow (including source bind-mounting and Uvicorn reload). It retains PostgreSQL's named data volume and the persistent development upload volume. Start the database, apply migrations explicitly, then start the API and media worker:

```powershell
docker compose up -d db
docker compose run --rm web alembic upgrade head
docker compose up -d web media-worker
```

For an already-running backend container, the equivalent migration command is `docker compose exec web alembic upgrade head`. Run migrations as an explicit deployment step before starting/restarting application instances; application startup does not run migrations.

Stop development services without deleting volumes:

```powershell
docker compose down
```

Do not use `docker compose down --volumes` if you need to preserve local database or upload data.

## Health checks and troubleshooting

- Liveness: `GET http://localhost:8000/api/v1/health`
- Readiness (includes a PostgreSQL connectivity check): `GET http://localhost:8000/api/v1/ready`

On PowerShell, check them with `Invoke-RestMethod http://localhost:8000/api/v1/health` and `Invoke-RestMethod http://localhost:8000/api/v1/ready`. Readiness returns HTTP 503 until the database is reachable.

If Compose services do not become healthy, inspect `docker compose ps` and `docker compose logs web db`. Check that Docker Desktop/the Docker daemon is running, the configured port is available, and the same local database settings are passed to both services. For Python issues, confirm `python --version` reports 3.11 and reinstall from `requirements.txt` inside the active virtual environment.

## Tests

Run the automated checks with:

```bash
python -m pytest -q
```

Use the approved Python 3.11 environment for backend checks. Focused session and authorization coverage is in `tests/test_sessions_auth.py`; identity and migration coverage remains in `tests/test_identity_models.py` and `tests/test_migrations.py`. Database migration verification must use an isolated database, never a shared or production database.
