# Staff API integration

## Session and clinic selection

Use same-origin URLs with no `/api/v1` prefix. The development Vite server proxies `/auth` and `/clinics` to the backend using `AUTH_PROXY_TARGET`. Protected requests send `Authorization: Bearer <access_token>`. Keep the token in React memory and clear it at logout. Reloading the app requires login again. The server has no refresh endpoint, session cookie or logout endpoint. Client logout clears user and clinic state. A copied token can remain valid until expiry. Default JWT lifetime is 30 minutes and the backend validates expiry and current account state. Authentication failures on protected requests clear an expired session. Handle an inactive account as 403.

| Method and route | Access and request | Success |
|---|---|---|
| POST `/auth/register` | Public JSON with `email`, `full_name`, `password`. Duplicate email returns 400. | 201 `{id,email,full_name}`. Registration grants no clinic membership. |
| POST `/auth/login` | Public URL-encoded form with `username` containing the email and `password`. Invalid credentials return 401. | 200 `{access_token,token_type}`, where type is bearer. |
| GET `/auth/me` | Active staff bearer, no body. | 200 `{id,email,full_name}`. |
| GET `/auth/clinics` | Active staff bearer, no body or filters. | 200 array of `{id,name,roles,permissions}` sorted by clinic ID. Roles and permissions are sorted and represent the current union within one membership. An unassigned user receives an empty array. |

After login, load the user and memberships. Select a clinic from that list and use its ID in each domain path. Switching clinics is a client selection using the same JWT. Clear clinic-specific state and ignore stale in-flight results after switching. An empty-role membership cannot access the domain APIs. Permission discovery supports UI visibility. The backend evaluates authority on every request.

## Common errors

| Status | Client behavior |
|---|---|
| 401 | For protected routes, clear stale session state and offer sign-in. For login, show an invalid-credentials message. |
| 403 | Show an access-denied state. Re-fetch memberships when role changes are plausible. |
| 404 | Treat an inaccessible or missing clinic/resource identically. From a clinic-level screen, refresh choices as needed. |
| 409 | Reload state on lifecycle and version conflicts. Preserve bill creation keys when retrying the same command after an uncertain response. |
| 422 | Keep form input and show safe validation feedback. Domain errors generally use a string `detail`. Patient validation can use a sanitized issue list. Authentication validation uses a sanitized string without submitted values. |
| 500 | Show a generic failure. For writes, distinguish a known failure from an uncertain network outcome using the relevant retry contract. |

## Clinic resources

In the following tables, substitute the selected `clinic_id` into `/clinics/{clinic_id}`. List defaults are `limit=20` and `offset=0`, maximum limit is 100 and maximum offset is 10,000 unless stated otherwise.

### Patient and doctor profile

| Method and path | Permission and request | Success and special cases |
|---|---|---|
| GET `/patients` | `patients.read`. Optional `q` (100 characters), limit and offset up to 2147483647. Search name or phone. | 200 `{items,total,limit,offset}`, items contain ID and names. |
| POST `/patients` | `patients.create`. JSON with required `first_name`, `last_name`; optional nullable `phone`, `email`, `date_of_birth`, `amka`. | 201 patient detail. Clinic-local AMKA duplicate returns 409. |
| GET `/patients/{patient_id}` | `patients.read`, no body. | 200 patient detail. |
| PATCH `/patients/{patient_id}` | `patients.update_basic`. Nonempty subset of create fields, names cannot be null. Explicit null clears optional fields. | 200 patient detail. Duplicate AMKA returns 409. |
| GET `/doctor-profiles` | `appointments.read`, no filter or pagination. Eligible doctors, narrowed to own profile for DOCTOR-only. | 200 array of `{id,full_name}`. |
| PUT `/doctor-profiles/{user_id}` | `clinic.manage_members`, no body. Target existing eligible clinic DOCTOR staff by user ID. | 200 `{id,user_id,is_active}`. Unknown or ineligible user returns 404. |

Patient detail fields are ID, names, date of birth, phone, email, creation and update timestamps. AMKA is write-only. Use doctor profile ID, rather than staff user ID, when creating appointments or visits. [Patient contract](../backend/PATIENT-CONTRACT.md)

### Appointments

| Method and path | Permission and request | Success and special cases |
|---|---|---|
| POST `/appointments` | `appointments.manage`. JSON `{patient_id,doctor_profile_id,starts_at,duration_minutes}`. | 201 appointment. Overlap returns 409. |
| GET `/appointments` | `appointments.read`. Required `from`, `to` timestamps, max 31 elapsed days. Optional patient/profile filters and page parameters. | 200 `{items,limit,offset}`. Includes overlapping appointments across statuses, ordered by start then ID. |
| GET `/appointments/{id}` | `appointments.read`, no body. | 200 appointment. |
| GET `/appointments/{id}/history` | `appointments.read`, page parameters. | 200 `{items,limit,offset,has_creation_event}`. Events include ID, actor, type, prior and resulting state and slot, and creation time. |
| POST `/appointments/{id}/reschedule` | `appointments.manage`, JSON `{starts_at,duration_minutes}`. | 200 appointment. Invalid state or overlap returns 409. |
| POST `/appointments/{id}/check-in`, `/complete`, `/cancel`, `/no-show` | `appointments.manage`, absent or empty JSON command. Completion requires the current eligible assigned doctor. | 200 appointment. Invalid transitions or timing return 409. |

Appointment DTOs contain ID, patient ID, doctor profile ID, start, end, duration and status. OWNER and SECRETARY can see clinic schedules. DOCTOR-only is restricted to their assignment. Supply timestamps with seconds and `Z` or numeric offset, at most six fractional digits and no `-00:00`. The appointment interface returns UTC `Z` timestamps. Render calendar times using the clinic's Europe/Athens timezone. Duration is 5 through 480 minutes. [Appointment contract](../backend/APPOINTMENT-CONTRACT.md)

### Medical visits and record

Paths below start at `/patients/{patient_id}`.

| Method and path | Permission and request | Success and special cases |
|---|---|---|
| POST `/visits` | `medical_records.write`. JSON `doctor_profile_id`, optional `appointment_id`, offset-aware `visited_at`, `reason` and optional `symptoms`, `diagnosis`, `treatment`, `notes`. | 201 visit detail, version 1. A linked appointment must be completed and match patient and assigned doctor. |
| GET `/visits` | `medical_records.read`, page parameters. | 200 `{items,limit,offset}`, visit ID, doctor and appointment IDs, encounter time and status. |
| GET `/visits/{id}` | `medical_records.read`, no body. | 200 visit detail, adding patient and actor IDs, version, clinical fields and record timestamps. |
| PATCH `/visits/{id}` | `medical_records.write`, JSON required `expected_version` and one or more writable clinical fields or `visited_at`. | 200 visit detail. Stale version or finalized edit returns 409. |
| POST `/visits/{id}/finalize` | `medical_records.write` plus current eligible responsible doctor. JSON `{expected_version}`. | 200 visit detail. Stale version returns 409. |
| GET `/visits/{id}/history` | `medical_records.read`, page parameters. | 200 `{items,limit,offset}`. Each event has ID, actor, type, resulting version and time. |
| GET `/medical-record` | `medical_records.read`, no body. | 200 patient ID/names, draft and finalized counts, latest finalized encounter timestamp and up to five recent finalized summaries. |

Send the last version read as `expected_version`. After 409, reload and let the user reconcile edits. Finalization is an attestation and is separate from appointment completion. [Medical Visit contract](../backend/MEDICAL-VISIT-CONTRACT.md)

### Billing and dashboard

| Method and path | Permission and request | Success |
|---|---|---|
| POST `/patients/{patient_id}/charges` | `payments.manage`, required `Idempotency-Key`; JSON `{amount,description,charged_at,medical_visit_id?,appointment_id?}`. | 201 charge detail. |
| GET `/patients/{patient_id}/charges` | `payments.read`, page parameters. | 200 charge page. |
| GET `/charges/{charge_id}` | `payments.read`, no body. | 200 charge detail. |
| POST `/charges/{charge_id}/payments` | `payments.manage`, required `Idempotency-Key`; JSON `{amount,payment_method,paid_at}`. | 201 payment detail. |
| GET `/charges/{charge_id}/payments` | `payments.read`, page parameters. | 200 payment page, including reversal details when present. |
| POST `/charges/{charge_id}/cancel` | `charges.cancel`, no body. | 200 charge detail. |
| POST `/payments/{payment_id}/reverse` | `payments.reverse`, no body. | 201 reversal ID, payment ID, actor and timestamp. |
| GET `/patients/{patient_id}/billing-summary` | `payments.read`, required `from_date`, `to_date`, up to 366 Athens calendar days. | 200 billing summary for one patient. |
| GET `/billing/summary` | `payments.read` plus OWNER; same dates. | 200 clinic billing summary. |
| GET `/dashboard` | `appointments.read`, optional date pair `from_date`, `to_date`, max 31 Athens calendar days. | 200 dashboard base fields and authorized metric sections. |

Charge details include linkage IDs, decimal-string amounts, currency, category, timestamps, actors, cancellation metadata and settlement. Payment details include payment and charge IDs, decimal-string amount, method, paid/created times, recorder and nullable reversal. Pages contain items, limit and offset. Summaries include local dates, timezone, currency, charges issued, gross receipts, reversals, net collections, current outstanding, current unpaid and partially paid counts and method breakdown. Dashboard sections are optional keys, so render cards only when present.

Keep money as decimal strings through transport and use exact-decimal operations for calculations. Create one idempotency key per intended write and retain it across uncertain retries. Reuse with changed content or target returns 409. A successful replay has the same resource ID. Overpayment, ineligible cancellation and repeated reversal also return 409. [Billing contract](../backend/BILLING-CONTRACT.md) [Dashboard contract](../backend/DASHBOARD-CONTRACT.md)

## OpenAPI export

`GET /openapi.json` is the canonical registered schema. Generate a local snapshot from the backend environment without a database socket by using a synthetic signing key and an unreachable database host. The exported openapi.local.json is an ignored working artifact. Generate types from that snapshot as part of a frontend integration commit if needed.

```powershell
# From backend/ with the Python dependencies installed.
$env:SECRET_KEY = [guid]::NewGuid().ToString('N')
$env:DATABASE_URL = 'postgresql+psycopg2://unused@no-database.invalid:5432/unused'
python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2, sort_keys=True))" |
    Set-Content -Encoding utf8 openapi.local.json
Remove-Item Env:SECRET_KEY,Env:DATABASE_URL
```
