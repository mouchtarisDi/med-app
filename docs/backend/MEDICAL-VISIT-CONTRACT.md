# Medical Visit and patient medical record contract

## Scope and authorization

FR-MED-001 through FR-MED-006 govern the staff clinical workflow. An Appointment represents a scheduled encounter. A MedicalVisit represents a documented clinical encounter, including walk-ins. The patient medical record is an aggregate of authorized clinical entities. It has no separate MedicalRecord table or copied clinical content. Visit data is exposed through clinical routes only. FR-PAT-007 is served through the record and detailed visit history. The project is synthetic-data only.

OWNER and DOCTOR keep the approved clinic-local medical_records.read and medical_records.write permissions, including clinic-wide clinical reads and draft creation and editing. SECRETARY without a clinical role is denied. Roles combine within one membership. There is no superuser bypass. An acting user can create or edit a draft on behalf of an eligible responsible doctor. Ownership alone confers neither a doctor identity nor the authority to attest as that doctor. Finalization requires the currently eligible responsible doctor to act personally, consistent with independent staff and responsible-doctor attribution under FR-MED-003 and Security Architecture ?7.1.

## Appointment linkage and timestamps

A visit may be a walk-in or refer to one COMPLETED appointment for the same clinic, patient and responsible doctor. There is at most one visit per appointment. Appointment completion and visit finalization are separate operations. The appointment represents the scheduling outcome and retains its existing rules. Requiring COMPLETED before visit creation excludes cancelled, no-show and still-cancellable appointments. A completed appointment remains terminal. Finalization verifies the linked appointment is still COMPLETED and does not change the schedule.

A visit records the actual encounter time supplied by the user. Past walk-ins are allowed. A linked visit may be recorded retrospectively from the appointment's scheduled start onward. Future times are rejected against the server UTC clock. Inputs use the Appointment contract's offset-aware timestamp format and are normalized to UTC.

Draft creation requires a current eligible doctor profile, active account, same-clinic membership and DOCTOR role. Finalization rechecks all four and matches the actor to that profile. Reads and authorized draft edits preserve the historical association after revocation. They cannot change the assigned doctor. A draft whose responsible doctor loses eligibility cannot be finalized until eligibility is restored. Reassignment and clinical amendment workflows are future work.

## Fields, editing and versioning

The required reason is trimmed and limited to 500 characters, with blank or null rejected. Symptoms, diagnosis, treatment and notes are optional and limited to 4,000 characters each after trimming. Blank optional text normalizes to null. Null explicitly clears optional text; omission preserves it. NUL and invalid Unicode surrogate code points are rejected before database writes. Arbitrary clinical values are kept out of error details. The visit can be finalized with any valid draft, including a draft with only a reason.

PATCH accepts only visited_at and the five clinical text fields plus required expected_version. Finalize accepts expected_version only. Every edit compares the submitted version after taking the visit lock. Mismatches return 409; clients reload before retrying. Creation starts at version 1. A changed draft or finalization increments version once. An identical current-version PATCH is a no-op with 200. A repeat finalize with the current version by the eligible responsible doctor returns 200 without a new event. A stale repeat returns 409. Finalized visits reject ordinary PATCH, including identical submissions. FR-MED does not require editing finalized content. Corrections will require an attributable append-only amendment workflow. No hard-delete endpoint is provided.

## API and history

Under /clinics/{clinic_id}/patients/{patient_id}:

| Method | Path | Required permission |
|---|---|---|
| POST | /visits | medical_records.write |
| GET | /visits | medical_records.read |
| GET | /visits/{visit_id} | medical_records.read |
| PATCH | /visits/{visit_id} | medical_records.write |
| POST | /visits/{visit_id}/finalize | medical_records.write plus responsible-doctor attestation |
| GET | /visits/{visit_id}/history | medical_records.read |
| GET | /medical-record | medical_records.read |

Creation returns 201. Visit details expose visit, patient, doctor and optional appointment IDs, actor IDs, encounter and record timestamps, state, version, and clinical fields. Clinical list summaries include only visit ID, doctor and appointment IDs, encounter time and status. Visits sort by encounter time descending then ID descending. Visit and change history pagination defaults to 20, allows up to 100 and bounds offset at 10,000. The record returns patient ID and names, draft and finalized counts, latest finalized encounter time, and five recent finalized visit summaries. The paginated list and detail routes expose the wider clinical history. Patient and Appointment administrative response shapes stay unchanged.

History records CREATED, UPDATED and FINALIZED with actor, resulting version and timestamp, ordered by resulting version. It stores no clinical text or request bodies. These are attributable change events with the same clinical access boundary as their visit. Failed and no-op operations produce no events. This history is append-only through the API and does not provide comprehensive or tamper-proof audit.

## Transactions and constraints

Linked creation first locks the scoped appointment and checks its current terminal state; creation then takes shared locks on doctor eligibility before inserting a visit. Walk-ins take doctor eligibility locks without touching appointments. Updates and finalization lock the scoped visit before checking state and version. Finalization reads its immutable completed appointment, when linked, and takes shared locks on doctor eligibility. Booking and clinical finalization hold the eligibility locks until commit. A revocation that commits first denies finalization. If finalization locks first, revocation waits and the finalized visit remains valid. Staff authorization is evaluated at request time.

Visits and change events commit together. The database enforces scoped patient and doctor links, the complete appointment reference, one visit per appointment, finalized metadata and unique history versions. Named conflicts are mapped to generic errors. Unexpected failures and deadlocks roll back without automatic retry. There is no clinic-wide lock. Uvicorn uses fixed clinical route templates and excludes submitted paths, query strings and bodies. Proxies and telemetry require independent configuration.

[System specification](../system-specification.md) ? [Security requirements](../security/SECURITY-REQUIREMENTS.md) ? [Security architecture](../security/SECURITY-ARCHITECTURE.md) ? [Patient contract](PATIENT-CONTRACT.md) ? [Appointment contract](APPOINTMENT-CONTRACT.md)

## Persistence and operational limits

Migration b437d8a9f021 follows e53c74a618bd. It creates medical_visits and medical_visit_events and adds uq_appointments_visit_identity as the parent key for the four-column appointment reference. fk_medical_visits_appointment_identity checks clinic, patient, doctor and appointment together. uq_medical_visits_appointment is unique for non-null appointment IDs and permits independent walk-ins. Restrictive patient, doctor, appointment and user references protect historical identity. A patient-history index starts with clinic and patient and supports the encounter-time and ID sort. Downgrade removes the two clinical tables and their data while retaining appointments.

The medical record counts, latest time and five recent summaries use one database statement and therefore one snapshot. Clinical summary queries select only summary columns. Clinical route responses specify Cache-Control: no-store. Full visit text is available only on the explicitly authorized clinical detail and write responses.

The database enforces relational identity and uniqueness. Appointment state eligibility, responsible-doctor attestation, optimistic version checks and finalized edit protection are service rules. Direct writers can bypass those service rules. The event table records who changed a visit and when, with the resulting version. It contains no prior clinical text or reconstructable revisions. Audit retention, database privileges, proxy redaction and clinical amendment policy remain separate deployment and design work.

## Verification record

The implementation was verified on baseline 17e067af523066a336aed5d5143bc584e8247276. The full backend pytest suite through docker-compose.test.yml returned 573 passed, 2 warnings in 22.14s, with zero failures or skips. Python 3.11.16 and disposable PostgreSQL 15 ran with a read-only backend mount and synthetic data. The test project was removed afterward. The development database was never contacted. The warnings were the existing Pydantic UserOut configuration and Starlette TestClient httpx deprecations.

The migration tests upgraded, downgraded to e53c74a618bd and reapplied the medical migration. They compared ORM and migrated column types and nullability, named constraints, referenced key columns, restrictive deletion policies and indexes. Existing appointment migration regressions also passed.

Eight clinical concurrency cases used independent PostgreSQL connections and confirmed blocking with pg_blocking_pids. The tests covered two service writers linking one appointment, two direct insert writers contending on the database uniqueness constraint, competing finalizations, an edit waiting for finalization, two competing draft edits, cancellation racing with linked creation, and both finalization-versus-role-revocation orderings. Direct duplicate insertion returned SQLSTATE 23505 on uq_medical_visits_appointment. Injected change-history write failures rolled back creation, edits and finalization.
