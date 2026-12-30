# MyCloudVault | Edge handover and upload recovery

UploadFix completed 18 AWS workflow checks on 30 December. A PermissionError stopped the launcher before the operator received control of Edge. Its own result remains INCOMPLETE. The temporary stack was removed at 18:33 MYT. Do not run UploadFix again. Keep phase3/private/uploadfix-result.json and the previous evidence in place.

Handover keeps the same application and compute template. Before it creates compute, it checks the existing encrypted S3 release against the local build. If the object is missing or different, it stops. The cloud test still creates a QA account and test data. Local accounts and documents stay on the device.

## What changed

- A two-second local Edge rehearsal checks the timer and report updates. A separate test writes and verifies 16 checkpoints in the Windows profile before compute starts.
- During the cloud session, progress goes to %LOCALAPPDATA%/CloudVault/handover-v1-20261230/handover-result.json. Short file locks get bounded retries. Persistent failures of progress writes are recorded in memory. The deployment and cleanup journal remains mandatory.
- The interactive session counts only after Edge is connected, the handover is announced and the session ends. A two-second local rehearsal cannot satisfy the AWS check. Leave Edge open for the full 15 minutes to prove the duration. Closing all managed tabs early records window_closed with actual elapsed time.
- After cleanup the launcher exports phase3/private/handover-result.json. If this name is locked, it tries a fresh suffix and prints the saved name. If the synced folder is unavailable, use the local copy. Confirm the report contains the final cleanup result. Never share the entire profile folder.
- CloudWatch collection attempts to read the minimum healthy target count per minute for both the previous and current trials. A healthy snapshot and an alarm can overlap. Check the timestamps and do not infer that the alarm cleared from a single snapshot.

## What to verify

1. Select a file above 10 MiB or JSON above 2 MiB. The inline warning shows the filename, size and limit. Upload remains disabled. Choose another file without leaving the current page. At exactly the limit an otherwise valid file is accepted.
2. Select one valid file and one oversized file. Keep the valid file, review the list and upload. The large file stays on the device. A rejected replacement does not replace the saved version.
3. Pick a damaged image. The server checks the content even if the extension looks right. The error appears inside the panel. Correct the selection and try again. The server also rejects invalid files if scripting is disabled.
4. A batch saves each file separately. Check the saved, rejected and unattempted names. If an upload is unconfirmed, check Documents and the version history before choosing any file again. No automatic write retry occurs in the browser.
5. The HTML fallback offers a safe return to Documents, the document, the recycle bin or a fresh form. Session expiry, stale forms, conflicts, ZIP selection limits, rate limits and storage failures have distinct guidance. Unexpected failures retain an opaque reference without exposing exception details.

The automated checks create oversized selections in Edge memory only. Windows local checks cover empty, unsupported, excessive and oversized JSON selections plus rejected PNG contents. Both the local and AWS workflow check the blocked file, retained valid CSV, upload, version warning and byte-for-byte download. The local test suite also submits direct large bodies against a temporary Flask test client. A successful AWS verdict requires the two new browser checks. Use only non-sensitive files for any screenshots.

## One command on Windows

Save MyCloudVault_Handover.zip in Downloads. In the same Git Bash window run the ZIP directly. Leave it compressed.

```bash
aws login --profile cloudvault-personal && py -3.13 -I "$HOME/Downloads/MyCloudVault_Handover.zip" open
```

Run open once. The installer uses a separate handover directory and refuses conflicting files. Keep the existing Phase 3 environment, app, deploy, scripts and earlier private records. No manual extraction is necessary. It runs the offline suite, loopback load checks, local Edge checks, AWS preflight and one billable session with automatic compute cleanup. Stay on the same network, leave Git Bash open and keep the PC awake through cleanup.

For automated testing without a cloud launch, run `py -3.13 -I "$HOME/Downloads/MyCloudVault_Handover.zip" check`. Use local instead of check for everyday device use. Stop the previous server on port 5050 first. Open http://mycloudvault.localhost:5050 and sign in with your existing device account. The first launch with existing data makes a backup in %LOCALAPPDATA%/MyCloudVault/before-workspace.sqlite3 before adding two SQLite tables. Keep this backup private. There is no session handover timer locally. The app retains the 30-minute sign-in lifetime and two-account device limit. Local documents stay on this PC. AWS uses separate accounts and storage. Ctrl+C stops the local server.

The last word also accepts test, check, plan, recover or install. Use just one mode at a time. After installation the equivalent individual commands are below.

| Command from phase3 | Effect |
|---|---|
| bash handover/start.sh local | Start the updated device workspace without AWS. |
| bash handover/start.sh test | Run the offline tests, including emulated AWS services and temporary SQLite storage. |
| bash handover/start.sh check | Run the tests and a headless Edge workflow on this PC with two temporary accounts. No AWS resources are created. |
| bash handover/start.sh plan | Run the tests and a read-only AWS preflight. |
| bash handover/start.sh open | Run tests, local Edge checks, AWS preflight, then one billable AWS session and scoped compute cleanup. |
| bash handover/start.sh recover | Retry cleanup for this Handover run only. |

## Organiser controls and acceptance checks

The Actions release passed its earlier automated workflow. Its tests did not cover right-clicking one of several selected files. This package adds that path, the selection bar, drag moves, group marks, ZIP content checks, location highlighting and an upload indicator.

- **All locations** includes nested files. **Home** shows files in the root. A highlighted breadcrumb marks the current location. The sidebar switches across the whole library. Folder counts exclude deeper subfolders. The storage breakdown covers active versions owned by the signed-in account.
- Use the list, compact or grid buttons beside the filters. Tick a file, then Shift-click a second checkbox for a range. Select page covers up to eight files in list or grid and 16 in compact view. Clear deselects them. Navigation starts a new selection.
- Drag a checked row to a folder tile, Home or a parent breadcrumb. Alternatively use the Move selected button or right-click a checked row and choose Move to folder. The confirmation shows the count. An unchecked row acts only on that file. For a touchscreen or keyboard, use the checkboxes and the destination selector.
- Favourites and pins apply to every checked item in the menu. If some already have the mark, Add applies it to all. Once all have the mark, Remove clears it. Mixed selections hide single-file operations. ZIP downloads allow eight files totalling up to 20 MiB. This release keeps deletion individually confirmed.
- A move checks every supplied ID, file version and access before one revision-checked write to personal metadata. A stale selection or conflicting update can require a refresh. It does not lock the underlying documents during the operation. A move changes neither the S3 object nor its sharing permissions.
- Drop files from Windows onto a folder, check the destination and choose Upload file. Folder trees from Windows are unsupported. The spinner covers single uploads and version saves. Batch and folder transfers report progress where available and wait for confirmation. If interrupted, inspect the destination before retrying. Successful individual uploads persist.
- For local acceptance expect EDGE_LOCAL_PASSED, pc_drop_and_loading, grid_and_folder_drop, group_marks_verified and bulk_move_verified. On AWS expect bulk_move_verified plus the website and cleanup verdicts below. The two-file cloud test checks the exact two new documents, moves them, verifies both downloaded payloads, drags both back to Home and removes the empty test folder. It leaves existing files alone.

## File actions and thumbnails

Keep phase3/private/reliability-result.json. The prior AWS website check passed, both dashboard probes returned 200 and temporary compute was removed. An earlier manual registration attempt returned 409. If the username is yours, sign in. Otherwise choose an unused name. Local and cloud accounts are separate.

Right-click anywhere on a file row, tap its three-dot button or focus the file and press Shift+F10. Arrow keys navigate the menu. Escape closes it. Choose Properties to inspect the version, exact byte count, access, location and update time. Open, download, version history, favourite, pin and personal filing work for authorised readers. Owner controls include rename, share and manage access, upload new version, and confirmed removal to the recycle bin. Removal ends grants. Restoring privately does not restore grants.

Choose New folder, enter it and choose New folder again for a subfolder. Use the breadcrumb to navigate back. There are up to 200 folders and six levels per account. The menu shows Move to folder when at least one personal folder exists. Moving a shared document only organises your own view. Use checkboxes for moving multiple items.

Image thumbnails use the existing access-checked endpoint. A browser with JavaScript enabled can also draw an MP4 frame, a first-page PDF, a short audio waveform (up to five minutes) and a small text excerpt. Office and OpenDocument packages use a recognised embedded cover where available, then an excerpt. No document macros run. Unknown codecs, missing content, large images, unsupported PDF features or a decoding error can leave a file-type icon. The allowed formats and 10 MiB limit are unchanged.

The browser generates extra thumbnails only for rows that enter view, two at a time. Media and PDF previews may read an entire authorised file and add network traffic. Data saver skips the PDF and media tiles on browsers that expose this setting. There is no permanent thumbnail database. PDF.js 5.6.205 from the Mozilla Foundation is bundled under Apache 2.0 in pdfjs.js and pdfworker.js with PDFJS_LICENSE.md. The modules are local copies of the legacy distribution with .js filenames.

The automated local rehearsal uses temporary data to check thumbnail pixels, keyboard access, favourites, pins, moving to a subfolder, renaming and cancelling or confirming removal. The two-account workflow includes owner and reader menus, CSV thumbnails, file properties and the exact pixels and download of a small generated MP4. On AWS the test removes its new clip to the private bin after confirming its identity. The original data stack retains recovery copies and any new QA accounts.

## Reliability checks

Keep phase3/private/quality-result.json in place. That trial ended with one HTTP 502 after 14 recorded checks. This launcher uses its own handover directory and run record. No local documents are migrated.

The earlier Reliability release changed the Gunicorn gthread keep-alive from its default two seconds to 75 seconds. This exceeds the load balancer default idle timeout of 60 seconds. The worker timeout is separate and remains 60 seconds. This tests a plausible explanation for the 502. It cannot establish the cause of the earlier failure. See https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-troubleshooting.html and https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html.

The browser records up to 30 incidents by UTC time, stage, number of checks completed, role and category. A 5xx also records a coarse route, resource type, method and server hint where available. Only a 12-character lowercase hex application request reference is accepted. No URL, query, cookie, credentials, full headers or script text are included in those incidents. An awselb server header is a clue, and does not establish the underlying fault.

The local rehearsal remains strict. AWS will only continue past a recorded workflow error when all workflow assertions completed and the only incident was a single GET 502. In that case the new account must work and the authenticated dashboard must pass two fresh reads 3.2 seconds apart before interactive access. The script never replays an upload, registration or other write to recover from a browser failure. Any recorded 5xx or uncaught page error keeps the verdict INCOMPLETE. A failed assertion can still end the trial immediately. No 15-minute handover is promised when checks fail.

The script saves the cleanup outcome before trying to read delayed CloudWatch data. It compares the same load balancer across early and delayed snapshots. The delayed read requests the interval ending at cleanup start. CloudWatch periods are one minute and can straddle boundaries. Compare browser_incidents and checks with load_balancer_errors_recheck. A positive 5xx count in either current snapshot prevents a clean verdict. A missing series or failed export is inconclusive. Historical counts do not fail this trial. All clocks in new incident records are UTC. Add eight hours for Malaysia time.

## Layout and file naming

The interactive window uses the actual Edge client area even when maximised or resized. Test contexts still use controlled screen sizes. The page and header keep their centred maximum width. The dashboard is checked at 390, 1366 and 1920 CSS pixels. The new-account window and fallback window both disable fixed viewport emulation. A separate native-window check runs before the 15-minute handover.

When creating files, a duplicate within an owner's folder gets a suffix before the extension. For example, three uploads of Budget.pdf become Budget.pdf, Budget (1).pdf and Budget (2).pdf. Comparisons ignore case and normalise Unicode. Another account or folder can use the same name. Existing duplicates receive distinct list labels without rewriting history. Their underlying document details and downloads keep their old names. Manually renamed documents and restored versions retain their saved names. Use Upload new version to extend the history of a single file.

Local creation and folder assignment use one SQLite write transaction. Cloud creation uses a conditional preferences write with a short list of document IDs still waiting for the owner index. Concurrent name conflicts are retried using the same staged object. The application remains designed for small workspaces. The list and name checks use memory proportional to account size.

## Repeatable checks

The check and open modes run the automated suite. Local HTTP testing creates a temporary database, signs in and issues 24, 48 and 80 mixed requests with 1, 4 and 8 client threads. It checks dashboard content, details, thumbnail dimensions and exact download bytes. The JSON records valid requests per second, p95 latency and failures. This bounded check cannot measure AWS capacity or find a breaking point. No high-volume traffic is sent to AWS. A failing test stops the launch.

The Edge workflow includes an invalid image, duplicate upload with different bytes, two accounts, permissions, sharing, recovery and automatic checks for uncaught JavaScript errors and same-origin HTTP 5xx responses. Expected validation and permission errors are checked separately. Future features require new assertions. There is no background monitoring.

| File under phase3/private | Meaning |
|---|---|
| handover-load.json | Local HTTP checks |
| handover-edge-check.json | Local Windows Edge checks |
| handover-preflight.json | Read-only plan or stopped AWS preflight |
| handover-result.json | AWS session, duplicate check, interactive layout, alarm snapshots and compute cleanup |

The uploadfix, organiser, actions, reliability, quality and workspace results are needed for the previous cleanup check. Keep the previous package and records. AWS collection attempts to retrieve per-minute load balancer 5xx counts for both the previous session and this one. Empty series, delayed metrics and unavailable historical data do not prove zero errors. The 5xx total overlaps the individual status series. Never sum them together. This report does not assign a cause to the previous alarm.

## Working with documents

Select Name, Type, Access, Updated or Size to sort. Select the same heading again to reverse direction. Name uses the document title and compares embedded numbers naturally. Type uses the current filename extension. Updated, file history, activity and bin times use Malaysian time (UTC+8). Stored timestamps and audit evidence retain UTC. A rename or restore can also change this time. Size uses exact current-version bytes. The initial view shows pins first, then newest first. Explicit sorting takes priority.

Select a format or group, date range and size band, then Apply. On narrow screens the sort and direction menus are also available. Search by title or current filename and combine with All files, My files or Shared with me. Filters and sorting apply across the full authorised result before pagination. Compact view shows 16 rows per page instead of eight. The footer totals the current versions matching the filters across all pages. It does not measure total S3 usage or historical versions.

Select a title for history, sharing, rename and removal. The download icon retrieves the current version. Use checkboxes for a ZIP containing up to eight files and 20 MiB in total. Selection applies to the current page and is cleared on navigation. The header checkbox selects that page, so deselect excess items in compact view. The server checks permissions, current versions and checksums. Archive entries receive numbered, simplified filenames to avoid duplicate paths. If a version changes, refresh first. Uploading ZIP archives is disabled.

## Organise, preview and recover

- Choose New folder at Home or inside a folder. Select a folder to see its direct contents. All locations includes nested files. Each user has their own folder tree, with up to six levels, 200 folders and 48 characters per name. Select files and Move selected, or use Move on a file page. Removing a folder moves files to its parent. Remove its subfolders first. A folder never grants access.
- Drop files onto Documents or choose Upload file. Select up to eight at once. The browser sends them sequentially with the same server checks as a single upload. Each successful upload persists independently. If a request fails, review the status and retry only missing files. A single new version still accepts one file at a time.
- Images have lazy thumbnails. Open the file for a larger preview. The server checks the current share and saved hash on every preview request. Download retains the original bytes. Image previews use a resized still frame. A labelled icon is the fallback when thumbnail generation is unavailable. PDF viewing and selected media playback depend on the browser. Office and OpenDocument files show limited text where available. Spreadsheets may show only shared strings or values and presentations may show only the first slide. Text excerpts do not reproduce document formatting.
- Use Favourite or Pin to top in file details. Both are personal. Active storage counts current versions you own. Recycle bin shows the separate current-version total for removed files. Historical versions remain stored. Neither figure is a billing measurement.
- Open a version's SHA-256 checksum and choose Verify version. File activity shows the latest 30 recorded changes for the owner when recorded by a compatible release. It covers uploads, title changes, sharing, revocation, version changes, removal and recovery. This is a change history, not a complete access log. Older change records stay in storage.
- Use Remove document, tick the confirmation and choose Confirm removal. Open Recycle bin and Recover file. The owner must have the latest revision. Recovery verifies the current bytes and restores access to all saved versions privately. Previous recipients need a new grant. No permanent erasure or automatic expiry is provided. Allow a few seconds for the DynamoDB index to refresh.
- Cloud folder metadata and change records use the documents table. Moves update personal metadata without copying objects. A recovery increments a document's sharing generation so that old grants can no longer authorise reads. Older AWS builds do not enforce this check. Do not redeploy them against recovered data. Already downloaded copies remain outside the system.

## Upload policy

| Group | Extensions |
|---|---|
| Documents | PDF, DOCX, ODT, TXT, MD, LOG |
| Spreadsheets | XLSX, ODS, CSV, TSV |
| Presentations | PPTX, ODP |
| Images | JPG, JPEG, PNG, GIF, WEBP, BMP |
| Media | MP4, M4A, WAV |
| Data | JSON |

Each upload is limited to 10 MiB. JSON has a 2 MiB limit. Text must be UTF-8. Images have a 16-million-pixel limit. Office documents must be unencrypted and pass package checks, including limits on expanded content, entry count, compression ratio and XML structure. Macros, embedded programs, linked external data and unsupported objects may cause rejection. Legacy DOC, XLS and PPT, generic archives, executable programs and scripts are outside this release. Some large or feature-rich files with supported extensions can fail validation.

The Download button saves an attachment. Container checks do not establish that a document is harmless or a media stream is playable. There is no malware scanner or video transcoder. Only upload non-confidential material you are authorised to use. Avoid opening untrusted files. The file upload controls follow the allowlist approach in https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html.

## AWS checks and cleanup

An earlier Workspace trial on 30 December verified cloud registration and sign-in. Its last snapshot recorded two healthy targets and an active load balancer error alarm. The scoped cleanup succeeded. Run open only once for this update. Use check for repeated local tests.

The local Edge preflight uses a temporary database and checks sign-up, sign-in, nested folders, two-file upload, thumbnail, favourite, pin, CSV preview, access denial, sharing, download, revocation, version restoration, rename, search, sorting, filtering, ZIP contents, private recovery, blocked recipient access after recovery and logout. A successful run prints EDGE_LOCAL_PASSED. If this fails before launch, no compute cleanup is needed. Keep the short error and source line numbers. Avoid sending credentials or unreviewed private logs.

The AWS run uses a Sydney ALB and an adaptive group of two to three EC2 servers. The USD 1 allowance is a planning estimate. It does not cap charges. Rates and credits are rechecked. The client IP restriction remains. Only the isolated Edge window uses the application hostname mapping. DNS is unchanged. The original S3 and DynamoDB resources, releases, accounts and earlier file versions remain after compute cleanup.

Wait for “Edge is yours”. A new QA account is created and verified if possible. Its random credentials are stored using Windows DPAPI. If registration fails, the launcher attempts the existing Alex account and keeps the test incomplete. To create your own cloud account, sign out and select Create account. No invitation is needed. The dashboard timer runs for 15 minutes unless the managed browser windows close early. Keep the PC awake, Git Bash open and the network connected through cleanup.

Check private/handover-result.json for mixed_upload_verified, version_warning_verified, bulk_move_verified, actions_verified, mp4_frame_verified, duplicate_verified, interactive_layout, browser_errors, explorer_verified, recovery_verified, REGISTERED_AND_SIGNED_IN, WEBSITE_CHECKS_PASSED and COMPUTE_REMOVED. Check the manual form responses and actual interactive duration separately. If cleanup is missing, run recover from phase3. The local watchdog needs connectivity and valid credentials. If the login expired, use aws login --profile cloudvault-personal on your PC before recovery. Preserve %LOCALAPPDATA%/CloudVault/handover-v1-20261230 and inspect only the corresponding cloudvault-handover-compute- stack in Sydney if needed. Never delete the retained data stack to retry this test.

## Evidence for the report

Capture size ordering in both directions with unequal file sizes, a date or type filter, a two-file download, a denied request after revocation, and successful cloud registration and cleanup. Exclude private usernames and filenames. Keep offline results separate from observed AWS results. Earlier load and failover results refer to the previous release. The file list is sorted in application memory, so large collections would require further evaluation of database indexes and pagination.


## Assessor access

This is a private one-run verification session. The Edge hostname mapping expires when the window closes. It does not provide independent access from a lecturer's computer. Confirm the assessment time and whether independent access is required. For separate assessment access, verify DNS and HTTPS from the intended network, a dedicated account with non-sensitive files, a restricted read-only console identity and the repository invitation. Share access only through the approved channel. Keep the personal AWS profile and DPAPI files private. Do not remove retained data before the agreed assessment period ends.

## One-to-one walkthrough · rehearsal target 2 January

Use the application and report. Prepare a separate assessor session because this test launcher has a one-run guard, a restricted network and a limited interactive window. Confirm the date and any formal upload requirement with the lecturer. Allow 10–12 minutes for start-up as a planning buffer. Watch the actual timer, which begins at Edge handover. Have a sanitised report, recorded results and backup screenshots open before starting. Close managed tabs only after questions and watch the console through cleanup.

1. **0–1 minute** · Trace an upload through the architecture diagram. Explain the ALB, both EC2 targets, their IAM role, the object in S3 and the DynamoDB records.
2. **1–4 minutes** · Upload two small files to a folder. Select both, drag to a subfolder and download the ZIP. Share a file with an authorised second account, show read-only access, revoke it and show denial. Recover a removed file privately. Rehearse both accounts first.
3. **4–6 minutes** · Show the original performance comparison in the report. Fixed and adaptive p95 were 124.410 and 127.805 ms at 11 reads/s. Capacity went 2 → 3 → 2. The trial demonstrated scaling without a measured latency improvement. Contrast T06A at 184.67 s and 223/223 valid reads with T06B at 324.56 s and 348/362 valid reads. The latter lost 14 reads despite eventual recovery.
4. **6–7 minutes** · Show the separate 246.1-second historical recovery check using three restored tables. Explain why this differs from the recycle bin. Use saved evidence for the disruptive trials. Reserve remaining time for questions.

**Questions to rehearse.** Why can a different VM serve the file? Shared cloud state and a fresh permission check. Why can a move be fast? It changes the user's location mapping without transferring the file. What does recovery prove? The specified historical records, grant and referenced object were checked. A full site or region restore was outside that test. What if AWS is unavailable? Show a labelled local workflow and contemporaneous AWS evidence and explain the limitation.

## What to demonstrate

| Brief | Short evidence sequence | Limits |
|---|---|---|
| Application functionality, 15 marks, Appendix 1 | In the cloud, upload a PNG and CSV into a subfolder. Share one file, save a second version and check its SHA-256. Recover it from the bin. Show both versions and refused access for the previous recipient. | Show the actual run result, including any failed checks. A bin restore and a DynamoDB point-in-time restore answer different questions. |
| Architecture and monitoring, sections 3.3–3.4 | Separate the 14 invalid reads in the T06B failover trial from the single Quality 502. Check the alarm list and state in the new JSON. | All four alarms were OK in the later Reliability snapshot. Compare it with the timed metrics if available. No new failure injection is scheduled. |
| Presentation, 7 marks | Show the same file across versions and accounts, then explain the recovery permission change, MYT conversion and storage figure. | Use the earlier failover and scaling results only with their original release labels. |

If the Windows tests stop with a sharing violation, keep the failing file name and traceback. The earlier files.db test handles now close explicitly and the suite renames the temporary database before removing it. Stop any old local process using port 5050 if local mode cannot bind. No AWS cleanup is necessary for a failure before the launcher creates resources. For an interrupted AWS run, use `bash handover/start.sh recover` from phase3 and confirm COMPUTE_REMOVED. The one-run record prevents accidental repeat spending. The budget model omits variable requests, retained storage, CloudWatch alarms, logs and transfer. A temporary compute cleanup does not remove persistent data or settle the bill.

Keep genuine Git diffs and test results for your personal report. This update includes AI-assisted source code, tests and operating guidance. Follow your lecturer's disclosure requirements and explain only changes and tests you actually made or ran.
