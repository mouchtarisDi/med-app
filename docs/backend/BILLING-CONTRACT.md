# Clinic billing contract

Billing is internal financial management for synthetic data under FR-PAY-001 through FR-PAY-008 and FR-STAT-002/003. The release provides staff charge and payment recording, financial history, corrections and summaries.

## Charge, payment and visit relationships

A charge records what a patient owes. A payment records money received and applies to exactly one charge. A payment reversal is a full, attributable internal correction. It preserves the original payment and initiates no external refund.

A charge can be independent of a visit. It may link to an appointment for the same clinic and patient, even before a finalized visit exists. If a charge links to a visit, the visit must be finalized and belong to the same clinic and patient. At most one charge may link to a given visit, including after cancellation. A visit's existing appointment is inherited. If the caller also supplies an appointment, it must agree with the visit's appointment when one exists. A linked walk-in visit can have an explicitly selected same-patient appointment. Payments inherit their patient and appointment associations through the charge.

## Authorization and data exposure

All endpoints use active staff identity and the selected clinic membership. OWNER and SECRETARY can read patient billing information through `payments.read` and create charges and payments through `payments.manage`. Only OWNER has `charges.cancel` and `payments.reverse`. Clinic-wide summaries require both `payments.read` and the clinic-local OWNER role. DOCTOR alone has no financial permissions. Roles combine within one membership, and the superuser flag grants no bypass. Each request, including a replay, checks current authorization. An in-flight request can complete using the authority it already resolved.

Billing responses use allowlisted DTOs with financial data and linkage identifiers. Visit validation selects only state and appointment ID. A billing caller receives no clinical fields, AMKA, contact details or clinical authority. The charge description is one of the administrative categories CONSULTATION, SERVICE or OTHER. This also limits disclosure through caller-supplied descriptions. Linkage identifiers and financial activity remain sensitive operational metadata.

## Persistence and settlement

Alembic revision `62f28c4a9d10` follows `b437d8a9f021`. It adds `charges`, `payments`, and `payment_reversals` and the composite parent keys for appointments and medical visits. The charge records patient, optional visit and appointment, amount, currency, description, issuer, date issued, creation time and optional cancellation actor and time. A payment records charge, amount, method, date received, recorder and creation time. A reversal records the original payment, reversing actor and reversal time. Restrictive User foreign keys preserve identities after role or membership changes. Downgrade drops the three billing tables and their data and retains pre-existing clinical and scheduling tables.

Amounts use PostgreSQL NUMERIC(12,2) and Python Decimal. Supply JSON strings with one to ten ASCII integer digits and optionally one or two fractional digits. Allowed values range from EUR 0.01 through 9,999,999,999.99. Whitespace, exponents, signed values, JSON numbers and excess precision receive 422 before database rounding. Responses serialize money as decimal strings. Methods are CASH, CARD, BANK_TRANSFER and OTHER. Charge and payment business dates are required offset-aware timestamps and cannot be in the future. Creation and correction times are database-generated.

Effective payments are payments with no reversal. For an active charge, outstanding balance equals the charge amount minus effective payments. UNPAID means the effective sum is zero, PARTIALLY_PAID means the sum is positive and below the charge amount, and PAID means they are equal. Cancellation is separate from settlement. A cancelled charge has no effective payments, reports zero outstanding, and rejects new payments. A charge with effective payments cannot be cancelled. Any reversal reopens the corresponding balance, and a second reversal receives 409. Repeat cancellation returns the original cancellation state and actor. No hard-delete or payment-edit API is provided.

## Idempotent creation

POST charge and payment requests require an `Idempotency-Key` header with 1 to 128 characters drawn from ASCII letters, digits and `._~:-`. Generate a distinct key for each intended operation. Its scope is clinic, authenticated staff user and operation type. The resource target is included in the request fingerprint, so reusing a key for another target in the same scope receives 409. Amounts and timestamps are normalized before comparing requests. Omitted optional linkage fields and explicit null compare equally.

The first successful call and identical replays return 201 and the same resource ID. Replays return the current representation, including any intervening settlement or reversal. Same-key requests receive normal authentication and authorization checks before replay. The transaction stores the key and fingerprint on the financial row itself. A failed write leaves no key reservation. A PostgreSQL transaction advisory lock serializes matching keys before any charge lock, and a unique constraint enforces scope uniqueness even for direct inserts. A lock hash collision can cause extra waiting and does not affect key equality.

## HTTP API

All routes are relative to `/clinics/{clinic_id}`.

| Method | Path | Access | Success |
|---|---|---|---|
| POST | /patients/{patient_id}/charges | payments.manage | 201 |
| GET | /patients/{patient_id}/charges | payments.read | 200 |
| GET | /charges/{charge_id} | payments.read | 200 |
| POST | /charges/{charge_id}/payments | payments.manage | 201 |
| GET | /charges/{charge_id}/payments | payments.read | 200 |
| POST | /charges/{charge_id}/cancel | charges.cancel | 200 |
| POST | /payments/{payment_id}/reverse | payments.reverse | 201 |
| GET | /patients/{patient_id}/billing-summary | payments.read | 200 |
| GET | /billing/summary | payments.read and clinic-local OWNER | 200 |

The page limit defaults to 20 and accepts 1 through 100. Offset defaults to 0 and accepts up to 10,000. Lists sort by the respective business timestamp descending, then ID descending. Payment history includes reversals with their actor and time. Creation, receipt and cancellation actors are present in the relevant detail responses. Route responses set `Cache-Control: no-store`. Unauthorized access returns 401, 403 or an inaccessible-clinic 404 according to the staff context. Out-of-scope resources return generic 404 responses. Errors omit submitted data and SQL detail. Uvicorn logs use fixed billing route templates without identifiers or queries, and the filter never reads bodies or idempotency headers. Proxies and telemetry need separate configuration.

## Reporting

Both summaries require `from_date` and `to_date` in YYYY-MM-DD form. The range starts at midnight on `from_date` and ends just before midnight on `to_date` in Europe/Athens. It must span 1 to 366 calendar days with years between 2 and 9998. Each boundary is converted separately to UTC so offsets can differ across daylight-saving transitions. One SQL statement computes all financial aggregates from one PostgreSQL snapshot.

| Metric | Definition |
|---|---|
| Charges issued | Sum of original charge amounts by issuance date, including charges later cancelled. |
| Gross payments received | Sum of original payments by receipt date, including payments later reversed. |
| Reversals recorded | Sum of original payment amounts by reversal date, regardless of receipt date. |
| Net collections | Gross payments received in the range minus reversals recorded in the range. It can be negative. |
| Payment method breakdown | Gross, reversed and net amounts by the original method. All four methods are present, including zeros. |
| Current outstanding | Sum of current outstanding amounts for active charges across all issuance dates in the selected clinic or patient scope. |
| Current unpaid and partially paid counts | Counts of current non-cancelled charges in each state across all issuance dates. |

Charges issued measure what was billed. Net collections measure receipts after corrections. The current balances and counts reflect the report snapshot. The reporting window applies only to the event-based metrics.

## Transactions and integrity

Writers take any creation-key advisory lock first, then take `SELECT FOR UPDATE` on the parent charge before reading effective payments or applying a payment, cancellation or reversal. Reversal resolves the charge ID through a clinic-scoped payment lookup and checks reversal state after taking the charge lock. At PostgreSQL's default READ COMMITTED isolation, a separate statement after the lock sees changes committed while the request waited. For example, if one EUR 40 payment commits against a EUR 50 balance, a waiting EUR 40 payment reads the remaining EUR 10 and receives 409. The financial state and attributable history commit atomically. Unexpected errors roll back.

Database constraints enforce scoped references, one charge per visit, one reversal per payment, unique creation keys, amount bounds and paired cancellation metadata. Finalized-visit eligibility, agreement between a visit's appointment and the supplied appointment, overpayment prevention, cancellation rules, precision rejection before PostgreSQL rounds, and immutable historical rows are enforced through the service and API. Direct SQL writers can bypass those service rules. The history provides financial attribution without a tamper-proof audit guarantee. Application queries perform tenant filtering. No PostgreSQL row-level security policy is installed.

## Verification

The full backend regression returned **640 passed, 2 warnings in 26.84s**, with zero failures or skips. It used Python 3.11.16 and disposable PostgreSQL 15 with synthetic data in a dedicated Docker Compose project. The project was removed afterward. The development database was never contacted. The warnings were the existing Pydantic `UserOut` configuration and Starlette TestClient httpx deprecations.

Nine billing contention cases used independent connections and verified the blocker with `pg_blocking_pids`. They covered competing payments, both orders of payment versus cancellation, duplicate reversals, reversal versus cancellation, and identical and mismatched concurrent keys for each creation operation. Each test inspected committed records or balances after the wait. HTTP tests verified that removing a role took effect with the same JWT and that injected commit failures left no partial correction or reserved creation key.

The migration cycle applied `62f28c4a9d10`, downgraded to `b437d8a9f021`, checked removal of billing data and preservation of the previous schema and a seeded patient, then reapplied billing. Reflected column types, nullability, named constraints, scoped foreign key columns, deletion rules and indexes matched ORM metadata.

## References

- [System specification](../system-specification.md)
- [Security requirements and approved RBAC matrix](../security/SECURITY-REQUIREMENTS.md)
- [Security architecture](../security/SECURITY-ARCHITECTURE.md)
- [Patient contract](PATIENT-CONTRACT.md)
- [Appointment contract](APPOINTMENT-CONTRACT.md)
- [Medical Visit contract](MEDICAL-VISIT-CONTRACT.md)
