# Staff dashboard contract

`GET /clinics/{clinic_id}/dashboard` implements FR-STAT-001 through FR-STAT-004 from stored operational data. The dashboard has no tables, materialized views, or cache. Protected resource endpoints keep their existing permissions and scopes.

## Request and authorization

Use a staff bearer token. The selected clinic comes from the path. The route requires `appointments.read`. Dates are optional as a pair. Supply `from_date` and `to_date` as YYYY-MM-DD for a half-open range of 1 to 31 Athens calendar days. The default is the six days before today plus today. Each date is converted from local midnight to UTC independently. PostgreSQL groups days using Europe/Athens, including daylight-saving changes.

| Membership | Administrative | Clinical | Financial |
|---|---|---|---|
| OWNER | Clinic-wide | Clinic-wide | Clinic-wide |
| DOCTOR | Assigned, using the current eligible doctor profile | Personal, using that profile | Omitted |
| SECRETARY | Clinic-wide | Omitted | Omitted |
| DOCTOR + SECRETARY | Clinic-wide | Personal | Omitted |
| OWNER with other roles | Clinic-wide | Clinic-wide | Clinic-wide |

Clinical metrics require `medical_records.read`. Financial metrics require `payments.read` and the current clinic's OWNER role. The dashboard intentionally narrows DOCTOR clinical aggregates to personal activity. The approved clinic-local medical-record read grant on clinical endpoints remains in force. An inactive or missing doctor profile yields zero personal activity. Roles combine only within the current clinic. Revoked roles and memberships are resolved on subsequent requests. No superuser bypass exists.

The base response contains `clinic_id`, `timezone`, `today`, `from_date`, and `to_date`. Sections outside the authorized scope are omitted. Authorized sections with no rows report zeros and empty lists. Responses are non-cacheable. Missing credentials return 401, insufficient permission returns 403, inaccessible clinic returns 404, invalid dates return 422 and unexpected errors use a generic 500.

## Metrics

| Section | Field | Definition |
|---|---|---|
| Administrative | `total_patients` | Current count of clinic patient rows. Returned only with clinic-wide schedule scope. |
| Administrative | `today_appointments` | Appointments whose start is on today's Athens date, across all statuses. |
| Administrative | `appointment_counts_by_status` | Current status of appointments with a start in the selected period, including zero entries for all statuses. |
| Administrative | `daily_appointments` | One chronological count per local calendar day in the selected period, including zeros. Counts use appointment starts and include every status. |
| Administrative | `upcoming_appointments` | Up to 10 SCHEDULED appointments starting at or after request time, before midnight seven calendar dates after today's date. Sort by start then ID ascending. This window is independent of the selected period. |
| Clinical | `draft_visits`, `finalized_visits` | Current all-time counts of clinical visit rows in each state. |
| Clinical | `finalized_in_period` | Finalized visits with an attestation timestamp in the selected period. |
| Financial | Billing summary fields | Shared billing aggregates including issued charges, gross payments, reversals, net collections, payment method, current outstanding and current settlement counts. |
| Financial | `daily_collections` | Daily gross by receipt date and full reversals by reversal date, with net equal to gross less reversals. Zero-fill the selected period. |

Appointment statistics count scheduled encounter rows by start, which differs from the overlap-based schedule list. Clinical visits represent documented encounters. Charge issuance measures billing and can differ from receipts. Outstanding balances remain current even when a past range is selected.

## Implementation and boundaries

The dashboard selects authorized aggregates and allowlisted appointment fields in one SQL statement, so they share a PostgreSQL statement snapshot. Staff authorization is resolved before that statement using the existing membership dependency. The owner financial aggregates use the same query and response mapping as the billing summary. Daily money stays decimal through aggregation and serialization. Clinical queries select counts without notes or diagnoses. Upcoming items contain only appointment, patient and doctor profile IDs, start, end and status. The response omits AMKA and contact data. Access logs preserve the route template and omit identifiers and query strings. The bounded series fit the main response without separate trend endpoints.

- [Approved requirements](../system-specification.md)
- [Security requirements and permission matrix](../security/SECURITY-REQUIREMENTS.md)
- [Appointment contract](APPOINTMENT-CONTRACT.md)
- [Medical visit contract](MEDICAL-VISIT-CONTRACT.md)
- [Billing contract](BILLING-CONTRACT.md)

## Verification

The full backend run returned **664 passed, 2 warnings in 40.92s** on Python 3.11.16 and disposable PostgreSQL 15. With pytest-cov over app, Alembic and the demo script, statement coverage was 96.31% (2061/2140) and branch coverage was 88.65% (289/326). The warnings were the existing Pydantic UserOut configuration and Starlette TestClient httpx deprecations. Migration tests upgraded from empty storage, downgraded to base and reapplied the chain through 62f28c4a9d10. The live synthetic demo verified first seed, repeat seed, owner login and dashboard. No development database was contacted.
