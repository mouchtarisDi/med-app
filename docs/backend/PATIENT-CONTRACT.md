# Patient Management contract

This contract records the implemented staff Patient API and persistence for synthetic data. It covers FR-PAT-001 through FR-PAT-005. Appointment and medical history, deletion and archival, frontend workflows, clinical data, payments, exports, analytics, and Patient Portal authentication belong to later milestones. Patient records are independent across clinics.

## Ownership and permissions

All endpoints require an active staff user and a membership in the clinic selected by the path. Roles combine within that membership. OWNER, DOCTOR and SECRETARY have all three permissions used here. Membership without a permitted role receives 403. OWNER and superuser status confer no clinic bypass. The service takes an authorized membership and uses its clinic ID for inserts, lookups, search and counts. Server-managed fields and clinical fields are rejected as unexpected input.

| Method | Path | Permission | Success |
|---|---|---|---|
| POST | /clinics/{clinic_id}/patients | patients.create | 201 PatientRead |
| GET | /clinics/{clinic_id}/patients/{patient_id} | patients.read | 200 PatientRead |
| GET | /clinics/{clinic_id}/patients | patients.read | 200 PatientList |
| PATCH | /clinics/{clinic_id}/patients/{patient_id} | patients.update_basic | 200 PatientRead |

Routes are mounted without an API prefix. The permission catalog includes patients.delete for OWNER. Patient deletion has no API route.

## Validation and responses

| Field | Create and update rules |
|---|---|
| first_name, last_name | Required on create. Optional on PATCH, with explicit null rejected. ASCII whitespace is trimmed. Values must contain 1 to 100 characters after trimming. OpenAPI declares each PATCH name as an optional string. |
| phone | Optional, nullable string. Trim surrounding ASCII space, tab, LF, CR, FF and VT. Empty after trim becomes SQL NULL. Maximum 25 characters after trim. |
| email | Optional and nullable. Raw input and validated value are each limited to 254 characters. Pydantic EmailStr validates and normalizes the value. PostgreSQL stores it as TEXT. |
| date_of_birth | Optional and nullable. Accept a real calendar date in ASCII YYYY-MM-DD form up to and including the current UTC date. |
| amka | Optional and nullable. Exactly 11 ASCII digits, preserving leading zeroes. Empty strings and whitespace are rejected. There is no checksum, registry lookup, identity verification or derivation of birth date. |

Phone and email have no uniqueness or ownership-verification rules. PatientRead allows id, first_name, last_name, date_of_birth, phone, email, created_at and updated_at. PatientList returns items, total, limit and offset. Items contain only id, first_name and last_name. AMKA is excluded from all responses and search. AMKA is neither a staff credential nor a global identity key.

Missing, invalid or expired credentials and nonexistent staff users receive 401 with a Bearer challenge. Inactive users and insufficient permissions receive 403. A generic clinic 404 covers inaccessible or nonexistent clinics. A separate generic patient 404 covers inaccessible or nonexistent patients within an authorized context. Permission checks precede resource lookup. Malformed JSON and invalid inputs receive a sanitized 422. Recognized database input violations receive a generic 422. The named clinic-local AMKA conflict receives a generic 409. Unclassified failures receive a generic 500. Public errors omit raw input, SQL, constraint details and stack traces.

## Search and pagination

Optional q has a 100-character bound before ASCII trim. Omitted and blank q select the unfiltered clinic list. Search is a literal case-insensitive substring across first name, last name or phone. The service binds the search argument and escapes the wildcard characters !, % and _. Matching follows PostgreSQL collation, including accent and Greek final sigma behavior. There is no tokenization, transliteration, accent folding, email search or AMKA search.

Limit defaults to 20 and accepts 1 through 100. Offset defaults to zero and accepts 0 through 2147483647. Sort order is ascending patient ID. Total counts clinic-scoped matches before pagination, including when offset produces an empty page. Count and items use separate queries and may observe different snapshots under concurrent writes.

## Storage, update and concurrency

Alembic migration c62f8b4e19a0 follows a807f733a8e3. It creates the patients table, a restrictive clinic foreign key, a clinic-and-ID listing index, and named input checks. The named UNIQUE constraint on (clinic_id, amka) permits repeated NULLs and independently allows the same non-null AMKA in different clinics. Concurrent same-clinic duplicates cannot both commit. Clinic isolation is enforced by the application query scope. There is no PostgreSQL row-level security policy.

PATCH rejects an empty body. Omission preserves existing values. Explicit null clears phone, email, date_of_birth and amka. The service compares normalized supplied values with stored values. Equal values return 200 without SQL UPDATE and preserve updated_at. A real update sets updated_at using SQLAlchemy onupdate and preserves created_at. PostgreSQL now() uses transaction time. Direct SQL writers must set updated_at explicitly. The timestamp is not a version token.

Create and PATCH share the request-scoped session with authorization. Mutations flush and refresh, construct an allowlisted response DTO, then commit. Failures roll back before error mapping. Reads and no-op updates do not commit. Concurrent updates use last-write-wins for fields written, with no optimistic locking.

## Logging and deferred controls

Uvicorn access records use fixed route templates for numeric Patient collection and detail paths across HTTP methods. Allowlisted static paths retain the known path. All other paths, including malformed or unrecognized targets, use /[redacted]. Query strings and raw path identifiers are omitted. Valid records retain client address, method, HTTP version and status. The filter never reads request bodies. Unrecognized record structures are suppressed.

Reverse proxies, gateways, load balancers and telemetry collectors can see the original request before Uvicorn. Each deployed layer needs independent redaction and verification. This filter is not a mutation audit trail. Audit attribution and retention, storage encryption and key custody, production hardening, and real-data approval remain separate work.

## Traceability

See SEC-003, SEC-006 and SEC-009 through SEC-013 for staff and tenant authorization. SEC-017 through SEC-022 cover validation, integrity, data minimization, availability and logging. SEC-030 through SEC-032 cover data-use scope and review. Relevant verification includes CHK-008 through CHK-015, CHK-020, CHK-024 through CHK-031, CHK-039 and CHK-046 through CHK-048. Related threats include TM-005, TM-006, TM-008 through TM-013 and TM-015.

- [System specification](../system-specification.md)
- [Security requirements](../security/SECURITY-REQUIREMENTS.md)
- [Security architecture](../security/SECURITY-ARCHITECTURE.md)
- [Security checklist](../security/SECURITY-CHECKLIST.md)
- [Threat model](../security/THREAT-MODEL.md)

## Closeout verification

Baseline 2b20d0517bb3e544f7a2d4c8a17deb253273ec2a plus the Patient closeout changes. Full python -m pytest run via docker-compose.test.yml in a unique temporary Compose project, with a read-only backend mount and disposable PostgreSQL 15. Python 3.11.16, pytest 8.4.2, FastAPI 0.165.0, Pydantic 2.14.4 and Uvicorn 0.52.4.

Final result was 433 passed, 2 warnings in 12.40s, with zero failures or skips. The warnings concern class-based Pydantic configuration in UserOut and Starlette TestClient's httpx integration.

- Applied migrations to c62f8b4e19a0, downgraded to a807f733a8e3, checked that patients was removed and clinic memberships remained, then reapplied the Patient migration and inspected the AMKA constraint.
- Used independent PostgreSQL connections for simultaneous same-clinic AMKA inserts. PostgreSQL reported the second writer waiting on the first. After the first committed, the second received SQLSTATE 23505 on the named local uniqueness constraint. The test verified rollback recovery and exactly one persisted row.
- Verified runtime rejection of null names and the matching optional string fields in OpenAPI. Live Uvicorn tests covered valid and malformed access-log targets.
- The concurrency test verifies inserts at the database layer. It does not simulate concurrent HTTP updates or establish an optimistic concurrency guarantee. Proxy logging and production controls remain outside the evidence.
