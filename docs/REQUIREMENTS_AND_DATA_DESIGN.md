# CloudVault — application requirements and data design
Version 0.1 | 2026-12-05 | Proposed implementation baseline, not as-built

## Scope and actors
A small team document workspace using Flask/Jinja, S3 and DynamoDB on AWS EC2. Owner and recipient are document-level relationships, not separate global administrator roles. Seed two synthetic demo users; no public registration, password reset, real personal documents, public share links, full-text indexing or collaborative editing in MVP. User provisioning is a controlled operator task. Keep UI responsive and consistent. Deployment uses personal Free Plan Sydney subject to remaining gates.

## Functional requirements and acceptance checks
| ID | Requirement | Acceptance criterion |
|---|---|---|
| FR01 | Sign in/out | Valid demo account succeeds; invalid password rejected; logout clears session; protected routes deny unauthenticated requests. |
| FR02 | Dashboard and document listing | Owner and recipient see only their permitted documents, paginated; empty and error states shown. |
| FR03 | Upload | Valid synthetic file <= 10 MiB is stored privately with opaque object key; matching metadata exists; invalid/oversized requests rejected. |
| FR04 | Download | Authorised user retrieves exact original bytes; non-recipient denied; no public S3 object access. |
| FR05 | Search/filter | Match normalised filename/title within the user's authorised metadata, with pagination and no unbounded table scans. |
| FR06 | Versions | Owner uploads a replacement with new immutable object key; old version remains retrievable; concurrent update cannot silently overwrite another version. |
| FR07 | Share/revoke | Owner grants/revokes read access to a known demo user; new download requests after revocation denied; recipient cannot reshare or modify. |
| FR08 | Rename/remove | Owner updates metadata or soft-deletes document; deleted documents disappear from ordinary listings and downloads; retained recovery data handled by explicit policy. |
| FR09 | Health and diagnostics | Lightweight /health for ALB; restricted diagnostic endpoint identifies serving instance; no credentials, internal tokens or full metadata exposed. |

10 MiB is a proposed MVP limit, not an AWS limit. Download via authenticated application proxy for MVP to enforce current authorisation and avoid bearer-link revocation delays; benchmark memory, latency and traffic. Upload stream with bounded size; reject unsupported types and path traversal, store outside webroot, attachment downloads. Use synthetic data until trusted TLS is verified.

## Data design and access patterns
| Table | Keys | Access patterns / attributes |
|---|---|---|
| Users | PK user_id | User record with normalised login and salted password hash; LOGIN#normalised mapping record conditionally created in same table transaction for uniqueness. No public signup. |
| Documents | PK doc_id; SK META or VERSION#zero-padded number | META: owner_id, title, current version, revision, deleted flag, timestamps. VERSION: object key, S3 version ID, content type, bytes, SHA-256, creation time. GSI owner_id + stable document sort key on META only; query versions by PK and prefix. |
| Shares | PK recipient_id; SK doc_id | Query recipient's shares, check grant with direct key lookup; owner authorisation verified against current META. Optional reverse GSI only if required by share management UI; query by doc_id for owner listing/revocation. |
| S3 | opaque doc/version/upload IDs | Private, SSE-S3, versioning. No user-controlled keys or public permissions. |

Access decisions always use current authoritative META/share records, not GSI projections alone. For listing, retrieve candidate owned/shared records and check current permissions/deleted state before displaying. Search is metadata-only over bounded authorised pages; explain pagination semantics in UI. No claim of full-text search. Shared session signing key across instances, secure secret distribution pending permitted AWS mechanism; use only user_id in session, recheck authorisation on every protected request. Secure/HttpOnly/SameSite cookies and CSRF on state-changing requests. TLS mandatory for real login data; local test uses synthetic credentials.

### Cross-service consistency
1. Authenticate and authorise owner; validate request and expected document revision.
2. Upload to a unique S3 key, compute hash and record version ID.
3. DynamoDB transaction conditionally writes version record and updates META only if current revision matches; first upload conditionally creates document metadata.
4. On definite failure, remove only that upload's unreferenced object/version; on ambiguous network failure, read metadata/transaction result before cleanup. Use bounded reconciliation for orphaned objects. Never delete a referenced version. S3 and DynamoDB do not form one atomic transaction.
5. Download checks current permission and streams referenced bytes; missing object produces controlled error and log, not a false success.

## Non-functional requirements (proposed acceptance targets)
| ID | Requirement | Verification |
|---|---|---|
| NFR01 | Availability | Two healthy EC2 targets in distinct AZs; terminate one instance under controlled continuous traffic; document recovery duration and actual errors. Not a full AZ outage test. |
| NFR02 | Elasticity | Metric-driven ASG 2 -> 3 -> 2 without manually changing desired capacity; calibrate threshold from baseline, record timing and load metrics. |
| NFR03 | Performance | Initial planning target p95 <= 1 s for metadata routes at 5 requests/s with two healthy targets; separate file-transfer measurements; report achieved results and limitations, not guaranteed SLA. |
| NFR04 | Security | Least-privilege instance role, IMDSv2, ALB-only ingress, private encrypted storage, CSRF, password hashing, authorisation tests and no hardcoded secrets. |
| NFR05 | Durability/recovery | File checksum and metadata survive instance replacement; exercise version restore and DynamoDB backup/restore on synthetic data; record actual recovery time. |
| NFR06 | Observability | CloudWatch CPU, credit balance, ALB metrics, target health, ASG activity and high CPU/low healthy-target alarms; collect timestamps and log evidence. |
| NFR07 | Cost | Target USD 0–10 gross, ceiling 20, zero personal spend; no paid upgrade; controlled runtime, preapproved creation, tagged stacks and verified cleanup. |
| NFR08 | Maintainability | Modular routes/services/data adapters; unit tests with fakes and explicit live integration suite; CloudFormation and repeatable scripts; update docs and genuine Git evidence. |

## Traceability to assignment
VMs and availability: FR09/NFR01; integrated storage and database: FR03–08/NFR05; ELB and metric-driven scaling: NFR01–03; IAM and firewall security: FR01/04/07/NFR04; CloudWatch alarms: NFR06; real infrastructure event and secure integration evidence: NFR01/02/05; cost justification: NFR07; architecture and individual contributions: NFR08. These are planned requirements, not executed tests.

## Implementation order
1. Review proposed requirements and align Week 11 PDF with model, tests and cost assumptions.
2. Local Flask app factory, configuration, auth/session, test doubles, unit tests and synthetic fixtures; no live AWS calls by default.
3. Document CRUD, versions, sharing, error states and UI; add S3/DynamoDB adapters and integration tests.
4. CloudFormation persistent data and disposable compute/network stacks; review changes and cost before live execution.
5. Controlled cloud integration, load/scale/failover/recovery evidence, documentation and teardown.

Open gates: real write/PassRole/runtime permissions, trusted TLS at zero personal spend, lecturer read-only evaluation access/required uptime, regional pricing verification. No new infrastructure, dependencies or student commits claimed here.

## v1.0 design baseline addendum — 2026-12-05
See final Architecture & Design DOCX/PDF. ShareDocIndex (doc_id PK, recipient_id SK) selected for owner recipient listing; base table and META authority unchanged. VERSION records include operation ID. Confirmed orphan cleanup is operator-only; runtime has no version purge permission. SSM standard SecureString shared signing key fetched by scoped role; no secret in templates or user data. Session initially 30 min, rate-limit failed login, synthetic test only until trusted TLS. Explicit targets: metadata p95 ≤1s at 5 req/s and ≤1% errors, restore to two healthy instances ≤10 min; sample object recovery ≤5 min, test PITR restore ≤60 min (planning only). Test consistency across tables and S3. No implementation claims.

## Phase 2.6 design addendum
Concrete data.json uses Documents PK doc_id / SK sk, sparse OwnerIndex owner_id / owner_sort, Shares recipient_id / doc_id with ShareDocIndex. Users user_id key and operator-only user/login provisioning. Runtime IAM scopes Users to GetItem, Documents to GetItem/Query/PutItem/UpdateItem/ConditionCheckItem (soft-delete only), Shares to GetItem/Query/PutItem/DeleteItem/ConditionCheckItem, index Query only; S3 documents and exact release key scoped; role and endpoints subject to live validation. data stack retained; compute draft requires distinct AZs, restricted CIDR, certificate and immutable release checksum. TLS path existing authorised or free student domain, ACM validation CNAME and ALB CNAME; no public auth until verified. App release/install.sh, runtime tests and actual deployment not yet implemented. See v1.1 document for scope and feasibility appendix.

## 2026-12-05 — Phase 2.6 student evidence and Week 11 v1.2
No functional/data schema changes. Student selects scheduled assessment availability rather than continuous operation. Keep secure TLS gate, app subdomain and registrar DNS conditional on zero-cost authorised domain. App test credentials and supervised infrastructure inspection proposed; lecturer acceptance still required. Actual account validation evidence informs design, not implemented feature status.


## Week 11 Phase 2.7
Student explicitly prioritises Week 11 (11 Dec 2026 23:59 MYT); no full app development until design submission is complete. Student reports mycloudvault.tech registered, expiry 5 Dec 2027; selected app.mycloudvault.tech, receipt/cost/DNS control not independently verified. Authorised non-billable proof only; no billable deployment until separately approved (proposed USD 1 gross within USD 8.03 estimate). PoC endpoints are synthetic validation only, not final FR01–FR09; full app design unchanged.


## 2026-12-06 — Week 11 v1.4 / TLS issuance verified
No feature scope or schema change. Domain and certificate now validated; actual app HTTPS listener and DNS mapping deferred to deployment. Foundation created/deleted successfully. No full app work before Week 11 submission.


## 2026-12-06 — Phase 2.8 Week 11 PoC prepared (NOT executed)
Phase 2.8 is a distinct synthetic architectural experiment: versioned S3 and one Documents table with OwnerIndex, narrower runtime policy, shared canary and per-node writes; final schema and feature requirements unchanged. No final application auth/sharing/PITR or final recovery guarantees in proof.


## 6 December 2026 — Phase 2.8 executed / Week 11 final review

PoC evidence: synthetic connectivity, two AZs, TLS and one instance replacement verified. Full functional requirements, production session controls, backup restore and metric-driven scale-out/in remain planned; no change to final schema or requirements.


## 6 December 2026 — Week 11 v1.6 independent QA / current controlling checkpoint

v1.6 refinement: NFR01 restore two healthy targets ≤10 min; NFR03 p95 ≤1s and ≤1% errors at aggregate 5 rps metadata workload. FR05 authorized paginated metadata search. Strong/transactional authorization reads; no stream recall. Signed cookies are not encrypted; 30-min absolute lifetime, copied-cookie replay risk. Proposed known-user shared THROTTLE#user UUID counter within Users; operator login map and password records read-only; scope IAM/endpoint update rights to throttle keys, unknown attempts capped per node; test before production. No new table or implemented auth. Historical production draft not updated/deployed; gate noted.


## 2026-12-06 — v1.8 final audit checkpoint (latest)

v1.8 design addendum supersedes older inconsistent proposal: conditional single S3 PUT and exact version/hash on ambiguous response; stable transaction operation ID; authoritative base records, transaction read for shared permission, full Query pagination; scoped THROTTLE# updates and unknown username protection; trust ALB appended client IP, allowlist fallback; SSM aws/ssm key and exact parameter scope; public DNS lifecycle; independent dependency probe; measure production startup and add explicit ASG dependencies. All production changes pending implementation.


## v1.9 consistency addendum (supersedes v1.8 where conflicting)
Production grace 420 s, default warm-up 180 s; calibrate actual application. Both drafts already have six explicit startup dependencies; retain and verify readiness. Public 443 fallback requires separately reviewed template change, current guard remains. All other design/implementation gates remain. No feature scope change or new deployment.
