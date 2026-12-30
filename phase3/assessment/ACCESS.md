# Assessment access record

**30 December 2026, 19:14 MYT.** This describes the recorded environment. It is not a live service monitor.

| Required item | Evidence and next check |
|---|---|
| Application URL | The issuing certificate for app.mycloudvault.tech was valid through 22 June 2027 and its validation CNAME matched. No Sydney load balancer remained. The client could not resolve the application address. A normal browser on the intended network must reach the live application during the agreed window. |
| Application test login | Registration and sign-in worked during Handover. A dedicated assessor login still needs to be tested and delivered privately. Do not supply the operator's account or generated QA secrets. |
| Console review | Confirm the lecturer's accepted method. The project-based AWS experience limits ordinary IAM identities to programmatic use. Never invite the assessor as an administrator as a substitute for read-only access. Offer supervised inspection and redacted exports if accepted. |
| Source | [Private repository](https://github.com/Yeoh-JinWei/MyCloudVault). Confirm that the assessor can open the published commit using their own account. |

The read-only check found the versioned, encrypted application release and a non-public S3 bucket with public access blocks enabled. All three DynamoDB tables were active with active indexes, deletion protection and point-in-time recovery enabled. No document contents were inspected. The earlier health alarm history returned only the ALARM transition at 18:49:30 MYT before cleanup.

## Demonstration

- Agree the assessment time, whether independent access is needed and which network will be used. A one-to-one session on the operator's PC and an independent remote login require different access arrangements.
- For an independent session, keep the ACM validation record. After a reviewed launch, point the application record to the current load balancer only. Check DNS, the certificate, sign-in, file access and sign-out using an ordinary browser without hostname overrides on the intended network. Keep network access restricted. Retire the application record before removing that load balancer.
- For a supervised session, trace one upload from the HTTPS listener to an EC2 target, the versioned S3 object and DynamoDB document record. Show read-only sharing, revocation and recovery. Use the dated results to explain the capacity increase, service interruption and three-table restore.
- Allow a start-up buffer. The recorded trial took 8 minutes 54 seconds to reach handover and 4 minutes 34 seconds to clean up compute. Neither interval is guaranteed. Check the stack, residual resource counts and final cost separately.
- If connectivity fails, label the local walkthrough clearly. Use the saved AWS results to demonstrate the earlier cloud behaviour. Do not describe a local run as live cloud access.

References include the CSC3074 brief under Group Submissions item 2, design §7.3 and Appendix A.2, and the [AWS sign-up comparison](https://docs.aws.amazon.com/accounts/latest/reference/sign-up-for-aws.html).
