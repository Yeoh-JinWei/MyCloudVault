# MyCloudVault

A private document workspace with version history, read-only sharing and file recovery. The assessed build runs on EC2 in Sydney. The last verified AWS session ended on 30 December 2026 and its temporary compute stack was removed. The address https://app.mycloudvault.tech requires a scheduled deployment and a verified route from the assessment network.

## Review the tested build

Start here for the current code. The older Phase 3 guides describe earlier runs. The original cloud launchers depend on private operator records, can incur charges and have been retained for audit. Do not run their open, deploy or recover commands for a local review.

In a fresh checkout, use Python 3.13 and Windows Git Bash. The initial setup installs dependencies. The verification and local workspace need no AWS credentials, cloud resources or pre-existing private records.

```bash
py -3.13 -m venv .venv &&
.venv/Scripts/python.exe -m pip install -r phase3/requirements-local.txt &&
.venv/Scripts/python.exe phase3/assessment/review.py check
```

The check runs 33 base tests and 108 Handover tests in an isolated temporary copy. Some checks cover related behaviour. It verifies the application archive and effective compute template, then runs a short local HTTP workload. The Linux equivalent uses python3.13 and .venv/bin/python.

```bash
.venv/Scripts/python.exe phase3/assessment/review.py local
```

Open http://mycloudvault.localhost:5050 in Edge. Create two accounts in separate browser profiles. Use disposable files. This review mode uses a temporary database. Press Ctrl+C to stop the server and discard the temporary workspace. It does not open the operator's saved device database.

1. Create a folder, upload two files and drag both into the folder. Add a file above 10 MiB and confirm the valid selection can still be uploaded.
2. Share a document with the other account. Check the recipient can download the same bytes but cannot edit. Revoke access, then retry from the second account.
3. Upload a new version and restore the original. Remove the document and recover it from the recycle bin. Confirm the former recipient still cannot open the recovered document.

## Code and infrastructure

| Path | Purpose |
|---|---|
| [phase3/handover/bundle.py](phase3/handover/bundle.py) | Builds the exact cloud application from the base Flask files and reviewed changes. Also constructs the effective compute template. |
| [phase3/handover](phase3/handover) | Registration, file handling, interface, storage adapters, Edge automation and tests. The README in this directory is the historical operator guide. |
| [phase3/deploy/data.json](phase3/deploy/data.json) | Persistent S3 bucket and DynamoDB tables for users, documents and shares. |
| [Effective compute template](phase3/assessment/compute.json) | Byte-for-byte deployment input after the IAM, endpoint and load balancer alarm changes. Runtime parameters are supplied separately. |
| [Recorded results](phase3/assessment/results.html) | Download and open offline for the dated results and their limitations. |
| [Assessment access](phase3/assessment/ACCESS.md) | Access status and one-to-one demonstration checklist. |

The HTTPS listener forwarded requests to EC2 across ap-southeast-2a and ap-southeast-2c. Both instances used the same S3 objects and DynamoDB metadata. A request could therefore reach a different instance after a failure. Target tracking adjusted desired capacity between two and three instances. The cloud runtime, application role and storage policies differ from the temporary local SQLite adapter.

## Evidence boundaries

The 29 December trials used the earlier application at commit cd2f9b1. Both fixed and adaptive runs served 7,920 valid dashboard reads. Scaling occurred, but adaptive p95 was 3.395 ms higher. Stopping the service caused 14 HTTP 502 responses. The two recovery times were 184.67 and 324.56 seconds. The data restore verification took 246.1 seconds. These results have not been repeated against the 30 December application.

The 30 December Windows operator verified all 18 cloud workflows on the Handover build. The interactive session lasted 74.5 seconds. The final two targets were healthy, although no alarm clearance was recorded before cleanup. Private records, user data, account identifiers, passwords and live certificates are excluded from this release.

The operator ran the Windows and AWS trials. ChatGPT generated substantial application, infrastructure and test code and assisted with diagnosis, packaging, analysis and documentation. The release commit groups previously tested changes. It does not establish individual authorship of every line. PDF.js is distributed under the [included licence](phase3/handover/PDFJS_LICENSE.md).
