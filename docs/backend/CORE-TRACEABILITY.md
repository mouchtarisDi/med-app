# Core backend requirements traceability

Evidence applies to the synthetic staff workflow and disposable PostgreSQL. The approved scope and requirement text are in the system specification.

| Requirement | Status | Evidence or gap |
|---|---|---|
| FR-AUTH-001-005 | Implemented and tested for staff bearer auth | Login, current-user identity, expiring JWT and clinic-local role resolution. Public registration exists and sanitized invalid input is exercised; happy-path and concurrent registration are unverified in this run. Browser token storage is memory-only. Server-side logout/revocation and account recovery are absent. |
| FR-CLINIC-001-003, FR-USER-002-005 | Implemented and tested | Clinics, independently scoped domain data, active staff accounts, memberships, additive roles, doctor profiles and authenticated membership discovery. |
| FR-CLINIC-004, FR-USER-001 | Partial | Public account registration, demo provisioning and doctor-profile activation exist. Clinic settings and authorized staff invitation, membership administration and initial-owner onboarding APIs are absent. |
| FR-PAT-001-005 | Implemented and tested | Clinic-scoped create, read, update, search and AMKA input. |
| FR-PAT-006-007 | Implemented and tested for authorized staff | Patient-filtered bounded appointment lists, authenticated medical record and visit lists. |
| FR-APPT-001-011 | Implemented and tested for staff | Booking, rescheduling, cancellation, assigned-doctor completion, no-show, overlap prevention, scoped reads and lifecycle history. |
| FR-MED-001-006 | Implemented and tested for staff | Draft visits, finalization, responsible-doctor and actor attribution, clinic/patient scope, patient medical history and optimistic versioning. Changes to finalized content await an amendment workflow. |
| FR-PAY-001-008 | Implemented and tested | Charges, partial payments, corrections, scoped financial history and summaries. |
| FR-STAT-001-004 | Implemented and tested for basic reporting | Dashboard derives schedule, clinical and financial metrics from operational rows. Doctor/service revenue breakdown and advanced analytics are subsequent features. |
| FR-PORTAL-001-006 | Planned, outside this milestone | Separate AMKA+OTP authentication, limited session, upcoming appointment access, cancellation and rescheduling. |
| FR-NOT-001-002 | Planned, outside this milestone | Appointment reminder scheduling and delivery. |
| FR-NOT-003-004, FR-PRES-001-003 | Planned, outside this milestone | Follow-up notifications and prescriptions. |
| IFR-NS-001-003, IFR-SA-001-003, IFR-PA-001-003 | Planned, outside this milestone | No-show estimation, smart availability, and patient alerts. AI Assistant is a later thesis workstream. |

## December 23 core milestone

The staff API and its role-specific workflows are ready for frontend integration. Completing the approved core still requires staff screens and browser end-to-end checks, plus the Patient Portal and appointment reminders listed in specification section 26. The demo provides reproducible clinic memberships and staff accounts. General onboarding and staff or clinic administration still require backend work if expected in the December acceptance flow.

[System specification](../system-specification.md) | [Staff API integration](../frontend/API-INTEGRATION.md) | [Dashboard contract](DASHBOARD-CONTRACT.md)
