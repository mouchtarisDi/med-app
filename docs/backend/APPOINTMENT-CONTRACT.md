# Appointment Management contract

**Status:** Implemented staff scheduling foundation, lifecycle commands and appointment history.

**Sources:** [System specification](../system-specification.md#11-appointment-management), [Security requirements](../security/SECURITY-REQUIREMENTS.md), [Security architecture](../security/SECURITY-ARCHITECTURE.md), and the [Patient contract](PATIENT-CONTRACT.md).

## Authorization, scheduling eligibility and clinical attribution

OWNER retains the existing clinic-local grants, including medical_records.read and medical_records.write even without DOCTOR. This milestone does not change the permission catalog or implement clinical endpoints. Roles combine within the same clinic membership. There is no superuser bypass.

A responsible doctor must have an active staff account, current clinic membership, the current DOCTOR role in that clinic and an active DoctorProfile. OWNER alone cannot be assigned as a doctor. OWNER combined with DOCTOR can be assigned once all four conditions hold. The acting staff user and responsible doctor are independent identities.

FR-APPT-007 lists possible statuses and does not require CONFIRMED, so the implemented lifecycle uses CHECKED_IN. FR-APPT-009 allows an explicitly authorized override workflow but does not require one. The implemented foundation provides no override.

## Doctor identity and tenant integrity

DoctorProfile has a stable primary key, clinic ID, staff user ID and active flag. UNIQUE (clinic_id, user_id) makes the profile stable across membership removal and rejoining. Restrictive foreign keys link it to Clinic and User. A membership or DOCTOR role can be removed without deleting the profile or changing historical appointment references. Future rejoining with DOCTOR restores eligibility only when the user and profile are also active.

An OWNER uses PUT /clinics/{clinic_id}/doctor-profiles/{user_id} with no body, authorized by clinic.manage_members. The target must already be an active staff user with a current same-clinic DOCTOR role. The operation creates or reactivates the same profile atomically and returns 200 with id, user_id and is_active. It never grants a role. The caller obtains the existing user ID from a trusted clinic administration workflow. This slice includes no staff bootstrap, role assignment, user directory or profile deactivation endpoint.

Staff use GET /clinics/{clinic_id}/doctor-profiles with appointments.read to discover currently eligible doctors. OWNER and SECRETARY see the clinic directory. DOCTOR-only callers see their own profile when eligible. The response is sorted by profile ID and includes only id and full_name. Profile IDs from discovery are the IDs submitted to the Appointment API.

Appointment stores id, clinic_id, patient_id, doctor_profile_id, starts_at, ends_at, status, created_at and updated_at. Composite foreign keys (clinic_id, patient_id) and (clinic_id, doctor_profile_id) reference unique parent pairs. These keys reject cross-clinic associations even for direct SQL writes. Deletion of referenced users, clinics, patients and doctor profiles is restricted. Membership and role removal do not cascade into appointments. The API exposes no hard deletion.

### Booking and eligibility revocation

At PostgreSQL's default READ COMMITTED isolation, booking selects the eligible profile using FOR SHARE on the matching profile, user, membership and DOCTOR role rows. Locks are held through the appointment commit. Shared locks let multiple bookings proceed concurrently. A concurrent update or delete of a locked eligibility row waits. If revocation commits first, PostgreSQL rechecks the eligibility predicate and creation fails with 404. If booking locks the rows first, it may commit, and the subsequent revocation leaves that appointment intact. This ordering is enforced for assigned-doctor eligibility. It does not make all acting-staff permission checks serializable.

Provisioning takes shared locks on the eligible user, membership and role and uses a unique-key UPSERT for the profile. Multi-row lifecycle transactions should use a consistent lock order; conflicting lock acquisition can still cause PostgreSQL to abort a transaction. Unexpected database errors roll back and return a generic 500. There is no automatic retry. Reads use current query snapshots, and no lock cancels an already committed booking when eligibility changes. Direct SQL writers must follow the eligibility protocol if they need that guarantee; the foreign keys and exclusion constraint remain database-enforced regardless.

## Staff authorization

Require active staff authentication, clinic membership, then appointments.read or appointments.manage. Apply assignment scope in the service and database queries. OWNER and SECRETARY have clinic-wide administrative scheduling authority. DOCTOR alone can view and manage only appointments assigned to their eligible same-clinic profile. Combined roles add scope within the same clinic. A superuser has no bypass.

The first two endpoints use the same clinic context as Patients. A DOCTOR-only list applies the caller's doctor filter even when no explicit filter is supplied. An explicit different-doctor filter or create assignment yields the same generic 404 as an inaccessible doctor. An active member with no permitted role receives 403. An OWNER or SECRETARY can schedule another eligible doctor without being a doctor themselves. Status actions are administrative appointment operations and confer no additional clinical authority.

## Lifecycle

New bookings start SCHEDULED. The server accepts a start at or after its UTC clock reading after eligibility checks. Ordinary booking provides no historical import or backdating. Existing appointments remain intact.

| Command | Allowed state | Result and timing |
|---|---|---|
| Reschedule | SCHEDULED | Remains SCHEDULED. A changed slot requires the current start to be in the future and the new start to be at or after the server clock. Revalidate assigned-doctor eligibility. Patient, clinic and doctor remain fixed. |
| Check in | SCHEDULED | CHECKED_IN during the scheduled interval, including the start and excluding the end. |
| Complete | CHECKED_IN | COMPLETED after check-in in transaction order. Completion may occur after the scheduled end and requires the acting staff user to be the current eligible assigned doctor. |
| Cancel | SCHEDULED or CHECKED_IN | CANCELLED. Scheduled appointments may be cancelled before the end; checked-in appointments can be cancelled even after the end. |
| Mark no-show | SCHEDULED | NO_SHOW at or after the scheduled end. |

COMPLETED, CANCELLED and NO_SHOW are terminal. After authorization, repeating a status command whose target already equals the current status returns 200 with the current record and creates no event. Resubmitting the exact normalized slot on a SCHEDULED appointment is also a 200 no-op, subject to current eligibility. A command in a different disallowed state or time window returns a generic 409. An invalid or past proposed start returns 422. There are no idempotency keys; a repeated create is a new booking attempt and is subject to the overlap constraint.

Completion requires the assigned eligible DOCTOR even for clinic-wide scheduling roles. Checking in, cancelling, rescheduling and marking no-show use the existing scheduler scope. Clinic-wide staff may still read all clinic appointments and their history. DOCTOR-only staff must have their eligible profile and assignment. Other clinic or inaccessible appointment IDs respond with the same 404. A clinic-wide scheduler without the required completion assignment receives 403.

### Transaction order and history

Lifecycle writes first lock the scoped Appointment with SELECT FOR UPDATE and reload its current values. They then acquire shared locks on the eligibility rows when required by the command. New booking starts with shared eligibility locks and inserts a new row. Neither operation acquires a clinic-wide mutex. State and time gates are evaluated after the needed row locks. PostgreSQL's exclusion constraint coordinates slot changes with bookings and other reschedules. Cancellation frees the slot at commit; a concurrent booking can wait on the cancellation and succeed if it commits. Deadlocks or unexpected database errors roll back and return a generic 500. No automatic retry is performed.

AppointmentEvent stores the clinic, appointment, acting user, event type, previous and resulting statuses and slot timestamps, and event time. A scoped foreign key and restrictive actor reference preserve association and staff attribution after membership removal. Events are inserted in the same transaction as creation or lifecycle changes. Successful no-ops leave both timestamps and history untouched. Events are returned by ascending event ID for deterministic per-appointment ordering, with default limit 20, maximum 100 and offset at most 10000.

The migration leaves existing appointments without synthetic creation events or invented actors. History reports has_creation_event separately from the event page. A false value means creation is unverified by this history, even if later verified events exist. History is append-only through the API and is not a tamper-proof audit log. It stores no raw requests, AMKA, clinical notes, or names.

## Time and overlap

Accept offset-aware RFC 3339 timestamps with uppercase T and Z or a numeric offset, and up to six fractional-second digits. Reject naive local timestamps, malformed offsets, invalid dates and unknown offset -00:00. A supplied offset identifies an instant even during a daylight-saving fold. Clinic-local UI conversions use Europe/Athens and must disambiguate folds and reject nonexistent wall-clock times before sending an instant. Store PostgreSQL timestamptz and serialize in UTC. Expected duration is a strict integer from 5 to 480 minutes. Compute the end from the UTC start plus elapsed minutes. A database check enforces the elapsed bounds and whole-minute duration. Use half-open intervals [start, end), so a slot beginning at the preceding slot's end is valid.

SCHEDULED, CHECKED_IN, COMPLETED and NO_SHOW occupy their stored slots. CANCELLED releases its slot. Keeping completed and no-show slots protected preserves the historical schedule. No administrative override applies. The scope is the same doctor profile within the same clinic. Patient overlap and inter-clinic calendars are outside this rule.

The named partial PostgreSQL GiST exclusion constraint ex_appointments_doctor_slot compares clinic_id and doctor_profile_id for equality and tstzrange(starts_at, ends_at, '[)') for overlap. Persist both endpoints so the constraint can build its range directly from stored instants. btree_gist supplies GiST equality support for the integer IDs. An application precheck can improve feedback, but concurrent transactions can both pass it. The exclusion constraint arbitrates at write time. Map SQLSTATE 23P01 only for the named appointment constraint to a privacy-safe 409 after rollback. Adjacent slots and overlapping slots for different doctors are allowed.

Migration d81a9c2e47f0 requires btree_gist to be available and installed by an authorized migration role or provisioned by infrastructure. The migration issues CREATE EXTENSION IF NOT EXISTS. Verify extension availability and migration-role privileges in each environment. Add the parent composite unique keys before adding the appointment foreign keys. Index creation and constraint validation can lock tables and require existing rows to comply. Upgrade and downgrade order must respect dependencies. Downgrade drops the appointment tables and therefore destroys their data. Leave shared btree_gist installed on downgrade so other objects can continue to use it. Exercise the cycle only on disposable PostgreSQL.

### Named constraints and supporting indexes

- uq_doctor_profiles_clinic_user prevents duplicate profiles. uq_doctor_profiles_clinic_id and uq_patients_clinic_id are composite reference targets.
- fk_appointments_clinic_patient and fk_appointments_clinic_doctor enforce the same-clinic references.
- ck_appointments_duration checks finite timestamps and whole-minute elapsed bounds. ck_appointments_status limits stored statuses.
- ix_appointments_clinic_start_id supports date-range sorting. ix_appointments_clinic_doctor_start and ix_appointments_clinic_patient_start support scoped filters and foreign-key checks.

## Booking and schedule API

**POST /clinics/{clinic_id}/appointments** requires appointments.manage. Accept only patient_id and doctor_profile_id as positive bounded integers, starts_at as the timestamp above, and duration_minutes. Ownership and initial status are server-controlled. Validate clinic-local patient and eligible doctor references within the authorized scope. Return 201 after commit.

**GET /clinics/{clinic_id}/appointments** requires appointments.read. Require from and to using the same timestamp format, with from < to and a maximum elapsed span of 31 days. A row matches if starts_at < to and ends_at > from, so an appointment spanning midnight appears in both relevant daily views. Include all matching statuses. Accept optional doctor_profile_id and patient_id filters, always intersected with the clinic scope. Clinic-wide filters can include historical doctors. Unknown or out-of-clinic filters give an empty list; a DOCTOR-only caller's explicit different-doctor filter gives 404. For doctor-only users, a patient filter intersects the caller's assignments without exposing whether an unassigned patient exists. Order by starts_at then id. Limit defaults to 20 and ranges from 1 to 100. Offset defaults to zero and ranges from 0 to 10000. Return items, limit and offset. Offset paging can shift between requests under writes.

An appointment item contains id, patient_id, doctor_profile_id, starts_at, ends_at, duration_minutes and status. Exclude AMKA, contact data, clinical content, actor data and unrelated relationship fields. Use the existing staff 401, 403 and generic scoped 404 conventions, sanitized 422 for invalid input, generic 409 for overlap, and generic 500 for unexpected failures. No conflicting record, SQL details or submitted values appear in errors. Uvicorn uses fixed Appointment, lifecycle, history and DoctorProfile route templates and omits raw IDs, query strings and bodies. Proxy logging remains a separate deployment responsibility. Malformed targets continue to use the generic redaction fallback.

## Detail, commands and history API

GET /clinics/{clinic_id}/appointments/{appointment_id} returns AppointmentRead. GET on its /history subresource returns has_creation_event, items, limit and offset. A history item includes event ID, acting user ID, type, previous and resulting statuses and slot timestamps, and event creation time. Reads require appointments.read and the same assignment scope as listing.

POST on the /reschedule, /cancel, /check-in, /complete and /no-show subresources requires appointments.manage and the command-specific scope described above. Reschedule accepts only starts_at and duration_minutes. Status commands accept no fields. Successful commands return 200 and AppointmentRead. Invalid inputs or dates return sanitized 422 responses. Invalid transitions and named overlap conflicts return sanitized 409 responses. There is no generic PATCH, delete, or event mutation API.

Migration e53c74a618bd adds appointment_events and the composite unique appointment reference key. Named check constraints restrict event type, status pairs and slot snapshots. A partial unique index allows at most one creation event per appointment. The history index starts with clinic and appointment IDs and orders by event ID. The restrictive actor FK preserves identity and prevents deleting a user referenced by history. Downgrading removes event history and its reference key while retaining existing appointment rows.

FR-APPT-001 through FR-APPT-011 are covered by the staff backend. A dedicated patient-history endpoint, general-purpose security audit, medical visits, Portal, AI, billing and frontend work remain outside this milestone. To obtain a given patient's schedule within a bounded interval, authorized staff can already use the patient filter on appointment listing.

## Foundation verification record

Base commit 9d68af40c010fd6dd8d4fffef18ea8c6ac64d9fa plus the uncommitted Appointment foundation. Full backend pytest run using docker-compose.test.yml, Python 3.11.16, pytest 8.4.2 and disposable PostgreSQL 15. The result was 484 passed, 2 warnings in 15.71s, with zero failures or skips. The warnings concern the existing Pydantic UserOut configuration and Starlette TestClient httpx integration.

The suite verified upgrade to d81a9c2e47f0, downgrade to c62f8b4e19a0, preservation of btree_gist, and re-upgrade with the named exclusion constraint in place. The Patient migration cycle also ran and restored the current head.

Seven Appointment concurrency cases used separate PostgreSQL connections. pg_blocking_pids confirmed the overlapping writer waited, then failed with 23P01 and recovered after rollback. The adjacent writer committed while the first transaction remained open. Account deactivation, profile deactivation, role removal and membership removal each blocked an in-flight booking and caused rejection once revocation committed first. In reverse order, role removal waited on the booking and the committed appointment survived revocation.

The suite used synthetic data and a read-only backend mount. The disposable database and network were removed after the run. The development database was never contacted.

## Lifecycle closeout verification

The foundation closeout rerun at the Patient baseline plus the reviewed foundation returned 484 passed, 2 warnings in 15.42s. The first lifecycle run returned 529 passed, 1 failed, 2 warnings in 18.78s. The negative test fixture violated both the slot and status checks. It was corrected to isolate the status check.

The final full backend regression returned 530 passed, 2 warnings in 19.00s, with no failures or skips. It used Python 3.11.16, pytest 8.4.2, disposable PostgreSQL 15 and a read-only backend mount via docker-compose.test.yml. The warnings are the existing Pydantic UserOut configuration and Starlette TestClient httpx deprecations. Only synthetic data was used and the development database was never contacted.

Four independent-connection lifecycle tests observed PostgreSQL blocking with pg_blocking_pids. Cancellation won over a waiting check-in, which returned 409 after observing the terminal state. Two appointments competing for the same replacement slot produced one reschedule and one 409. A booking waited for cancellation to commit and then acquired the released slot. Rescheduling waited for profile deactivation and returned 404 after revocation committed. Tests checked the persisted appointment and history after each race. The foundation's seven booking and eligibility concurrency cases also passed.

The lifecycle migration cycle preserved a seeded legacy appointment with an empty history. Injected history failures left both appointment and history unchanged and the session usable. The transition matrix, assignment rules, HTTP validation and Uvicorn log redaction were exercised through the API.
