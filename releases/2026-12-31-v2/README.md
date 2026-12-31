# MyCloudVault | 31 December 2026 release snapshot

This folder records the files inside the updated application bundle and the two infrastructure definitions. The earlier Phase 3 checkout remains the build input. This folder does not update a running service. No credentials, journals, account tables or documents are supplied. The stage template depends on the existing resources, a reviewed launch template ID and explicit running version. Do not deploy it as a standalone stack.

## Request path

The public HTTPS listener routes the application hostname to port 8000. Gunicorn starts app.runtime.production(). The Flask request checks, document routes and file validation are in app/__init__.py and app/formats.py. The account module handles the five registration slots, session generation and cumulative upload reservations. The storage module checks authorisation against DynamoDB and stores version bytes in S3. The server enforces access even when a browser hides an action. The code retains a configured previous member identity. There is no automatic stack shutdown.

## Verification boundary

Git baseline 65298c7. The staged application archive has SHA-256 f66407a4010eddaa991b71b76c755ed5634d1105380fb688b3d12b0d72e95a18. The local browser and account tests used this archive with emulated services. At 19:36 MYT AWS reported launch version 2 for the stack declaration, the group and both instances. The original member inventory passed. A role check initially stopped before creating a file. The repeat desktop test passed at 19:48 MYT with the assigned accounts. The former recipient lost access to both versions while the owner retained both after a fresh sign-in. This result is separate from the first release and from independent network verification.

## Attribution

Yeoh JinWei ran the Windows and AWS trials, reported defects and selected validation cases. ChatGPT provided substantial application, infrastructure and test code, Linux checks, analysis and documentation. See application/app/static/PDFJS_LICENSE.md for third-party attribution.
