"""One bounded MyCloudVault website session, Windows only."""

import argparse
import ipaddress
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import boto3
import requests
import web
from botocore.config import Config
from botocore.exceptions import ClientError
from workflow import HOST, Stop, digest, now, require

import records

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REGION = "ap-southeast-2"
AZ = [REGION + "a", REGION + "c"]
PROFILE = "cloudvault-personal"
DEADLINE = datetime(2027, 1, 3, 15, 59, tzinfo=UTC)
PARAM = "/cloudvault/session-key"
LOG = "/cloudvault/app"
RELEASE = "4dc2bf34e30e6d5ceee0b724bf16edc135fe29a48fc27f498286cfd2921729ac"
CLOUD_TEMPLATE = "f00ab5ff8198180f0c1df2a2616f691ae41e160e21b1e7752253ad9966e3c3f1"
DEVICE_RELEASE = "d20d75b7f914ab2b0057a42d24692f7e61fb354578ee47229d0a360950148bf2"
BASE_RELEASE = "0feaf14cb851e856d526bbff210161cddeb0ad69428ee500e117b1ea0b4fec76"
PINS = {
    "data": "0c8a21896b9ea19c3cd5ad683ad68ce752a0797b11e5bdea6bf91db74a97fec3",
    "compute": "72d0e5691dd2e59b18abb48ae513133f7b1c083574b9cc6677f0d717f275ad59",
}
TABS = {
    "Users": "cloudvault-users",
    "Documents": "cloudvault-documents",
    "Shares": "cloudvault-shares",
}
OLD = Path(os.environ.get("LOCALAPPDATA", "")) / "CloudVault" / "integration-20261229"
HOME = OLD.parent / "handover-v1-20261230"
STATE = HOME / "run.json"
PUBLIC = ROOT / "private" / "handover-result.json"
LOGICAL = "cloudvault-runtime"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    records.write(path, data)


def local_report():
    return HOME / "handover-result.json"


def checkpoint(report):
    records.checkpoint(local_report(), report)


def finalise(report):
    local = local_report()
    available = False
    try:
        save(local, report)
        available = True
    except OSError as exc:
        report["local_write_issue"] = records.diagnostic(exc)
    copied = records.export(PUBLIC, report)
    if copied:
        say("Review phase3/private/" + copied.name + " before sharing.")
    if available:
        say(
            "Private backup in %LOCALAPPDATA%/CloudVault/handover-v1-20261230/handover-result.json"
        )
    require(
        available or copied is not None,
        "Report could not be saved. Keep the cleanup output. Do not rerun open.",
    )


def names(token, kind):
    require(
        re.fullmatch("[0-9a-f]{16}", token) and kind in ["compute", "data"],
        "invalid scope",
    )
    return (
        "cloudvault-int-data-" if kind == "data" else "cloudvault-handover-compute-"
    ) + token


def tags(response):
    return {i["Key"]: i["Value"] for i in response.get("Tags", [])}


def outputs(s):
    return {i["OutputKey"]: i["OutputValue"] for i in s["Outputs"]}


def code(e):
    if isinstance(e, Stop):
        return str(e)
    if isinstance(e, ClientError):
        return e.operation_name + " / " + e.response["Error"]["Code"]
    return type(e).__name__


def say(message):
    print(datetime.now().strftime("%H:%M:%S"), message, flush=True)


def template(kind):
    text = (ROOT / "deploy" / (kind + ".json")).read_bytes().replace(b"\r\n", b"\n")
    require(digest(text) == PINS[kind], "Template differs from validated release")
    if kind == "compute":
        from bundle import compute

        body = compute(text)
        require(digest(body.encode()) == CLOUD_TEMPLATE, "Unrecognised cloud policy")
        return body
    return text.decode()


def verify_source():
    for name, sha in read(HERE / "pins.json").items():
        p = ROOT / name
        require(
            not p.is_symlink()
            and p.resolve().is_relative_to(ROOT)
            and digest(p.read_bytes().replace(b"\r\n", b"\n")) == sha,
            "Phase 3 code differs. Review the release first.",
        )
    for k in PINS:
        template(k)
    sys.path.insert(0, str(ROOT))
    from scripts.build import build

    path, sha = build()
    require(sha == DEVICE_RELEASE, "Release does not match Windows verification")
    checks = sorted((ROOT / "private").glob("check-*.json"))
    require(checks, "Run the Phase 3 Windows check first")
    check = read(checks[-1])
    require(
        check.get("release_sha256") == DEVICE_RELEASE
        and check["tests"] == len(set(check["passed"])) == 33
        and not check["failed"]
        and not check["skipped"],
        "Windows tests or release differ",
    )
    require(
        check["template_sha256"] == {k + ".json": v for k, v in PINS.items()},
        "Windows template digest differs",
    )
    from bundle import bundle

    require(digest(bundle()) == RELEASE, "Cloud package mismatch")
    for name in (
        "performance",
        "resilience",
        "access",
        "workspace",
        "quality",
        "reliability",
        "actions",
        "organiser",
        "uploadfix",
    ):
        old = read(ROOT / "private" / (name + "-result.json"))
        require(
            old.get("cleanup", {}).get("status") == "COMPUTE_REMOVED",
            "Missing earlier compute cleanup",
        )
    return path


def alive(state, limit=44):
    age = time.time() - state["start"]
    require(0 <= age < limit * 60, "Time reserve reached. Ending trial.")


def account():
    # Use only the previously verified named local profile. No pasted credentials.
    for k in list(os.environ):
        if k.upper().startswith("AWS_"):
            os.environ.pop(k)
    os.environ.update(
        AWS_EC2_METADATA_DISABLED="true",
        AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true",
        AWS_MAX_ATTEMPTS="2",
    )
    s = boto3.Session(profile_name=PROFILE, region_name=REGION)
    creds = s.get_credentials()
    require(creds and creds.method == "login", "Use the named AWS login profile")
    ident = client(s, "sts").get_caller_identity()
    require(
        digest(ident["Account"].encode())
        == read(ROOT / "resilience" / "identity.json")["sha256"],
        "Account mismatch",
    )
    return s, ident["Account"]


def client(s, name):
    return s.client(
        name,
        config=Config(
            connect_timeout=5,
            read_timeout=12,
            retries={"total_max_attempts": 2, "mode": "standard"},
            ignore_configured_endpoint_urls=True,
        ),
    )


def absent(call, notfound, **params):
    try:
        call(**params)
    except ClientError as e:
        if e.response["Error"]["Code"] == notfound:
            return
        raise
    raise Stop("A reserved name already exists. No overwrite.")


def plan(s):
    p = client(s, "freetier").get_account_plan_state()
    require(
        p.get("accountPlanType") == "FREE" and p.get("accountPlanStatus") == "ACTIVE",
        "Free plan check failed",
    )
    remaining = float(p["accountPlanRemainingCredits"]["amount"])
    expires = p["accountPlanExpirationDate"]
    if isinstance(expires, str):
        expires = datetime.fromisoformat(expires)
    require(
        remaining >= 1 and expires > DEADLINE, "Insufficient plan duration or credits"
    )
    return round(remaining, 4)


def inspect(s):
    credits = plan(s)
    ec = client(s, "ec2")
    q = client(s, "service-quotas").get_service_quota(
        ServiceCode="ec2", QuotaCode="L-1216C47A"
    )["Quota"]["Value"]
    require(q >= 6, "Insufficient vCPU quota")
    active = ec.describe_instances(
        Filters=[
            {
                "Name": "instance-state-name",
                "Values": ["running", "pending", "stopping"],
            }
        ]
    )
    require(
        not active["Reservations"] and not active.get("NextToken"),
        "Unexpected current EC2 use",
    )
    offers = ec.describe_instance_type_offerings(
        LocationType="availability-zone",
        Filters=[{"Name": "instance-type", "Values": ["t3.micro"]}],
    )
    require(
        set(AZ) <= {x["Location"] for x in offers["InstanceTypeOfferings"]},
        "Missing zone offering",
    )
    acm = client(s, "acm")
    certs = [
        c
        for page in acm.get_paginator("list_certificates").paginate(
            CertificateStatuses=["ISSUED"]
        )
        for c in page["CertificateSummaryList"]
        if HOST in [c["DomainName"], *c.get("SubjectAlternativeNameSummaries", [])]
    ]
    require(len(certs) == 1, "Expected one issued application certificate")
    cert = acm.describe_certificate(CertificateArn=certs[0]["CertificateArn"])[
        "Certificate"
    ]
    require(
        HOST in cert["SubjectAlternativeNames"]
        and cert["NotAfter"] > DEADLINE
        and cert["Status"] == "ISSUED",
        "Certificate mismatch",
    )
    ssm = client(s, "ssm")
    ami = ssm.get_parameter(
        Name="/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
    )["Parameter"]["Value"]
    imgs = ec.describe_images(Owners=["amazon"], ImageIds=[ami])["Images"]
    require(
        len(imgs) == 1
        and imgs[0]["Architecture"] == "x86_64"
        and imgs[0]["State"] == "available"
        and imgs[0]["Name"].startswith("al2023-ami-"),
        "Unexpected AMI",
    )
    require(
        ssm.get_parameter(Name=PARAM, WithDecryption=False)["Parameter"]["Type"]
        == "SecureString",
        "Expected retained SecureString",
    )
    iam = client(s, "iam")
    absent(iam.get_role, "NoSuchEntity", RoleName=LOGICAL)
    absent(iam.get_instance_profile, "NoSuchEntity", InstanceProfileName=LOGICAL)
    require(
        not any(
            x["logGroupName"] == LOG
            for x in client(s, "logs").describe_log_groups(logGroupNamePrefix=LOG)[
                "logGroups"
            ]
        ),
        "Log group collision",
    )
    require(
        not client(s, "elbv2").describe_load_balancers()["LoadBalancers"],
        "Unexpected load balancer",
    )
    cf = client(s, "cloudformation")
    for k in PINS:
        cf.validate_template(TemplateBody=template(k))
    with requests.Session() as http:
        http.trust_env = False
        raw = http.get(
            "https://checkip.amazonaws.com/", timeout=8, allow_redirects=False
        )
        require(raw.status_code == 200, "Cannot confirm client IPv4")
        ip = ipaddress.IPv4Address(raw.text.strip())
        require(ip.is_global, "Public client IPv4 required")
    return {
        "ApprovedClientCidr": str(ip) + "/32",
        "CertificateArn": cert["CertificateArn"],
        "AmiId": ami,
    }, credits


def scope(stack, state, kind, acct):
    token = state["token"]
    n = names(token, kind)
    arn = stack["StackId"]
    require(
        arn.startswith(
            "arn:aws:cloudformation:" + REGION + ":" + acct + ":stack/" + n + "/"
        )
        and stack["StackName"] == n,
        "Wrong stack identity",
    )
    require(
        tags(stack).get("CloudVaultRun") == token
        and tags(stack).get("Project") == "CloudVault",
        "Stack tag mismatch",
    )
    if state.get(kind):
        require(arn == state[kind], "Stack ID changed")
    require(
        stack["CreationTime"].timestamp() >= state["start"] - 180,
        "Stack predates this trial",
    )
    if kind == "compute":
        params = {
            x["ParameterKey"]: x.get("ParameterValue")
            for x in stack.get("Parameters", [])
        }
        require(
            params.get("ReleaseSha256") == RELEASE
            and params.get("CapacityMode") in ("fixed", "adaptive")
            and params.get("BucketName") == state["bucket"],
            "Unexpected deployment parameters",
        )
    return arn


def fetch(cf, state, kind, acct):
    try:
        r = cf.describe_stacks(
            StackName=state.get(kind) or names(state["token"], kind)
        )["Stacks"][0]
    except ClientError as e:
        if (
            e.response["Error"]["Code"] == "ValidationError"
            and "does not exist" in e.response["Error"]["Message"]
        ):
            return None
        raise
    scope(r, state, kind, acct)
    return r


def inventory(cf, arn):
    return {
        i["LogicalResourceId"]: i.get("PhysicalResourceId", "")
        for page in cf.get_paginator("list_stack_resources").paginate(StackName=arn)
        for i in page["StackResourceSummaries"]
    }


def trace(cf, arn):
    rows = cf.describe_stack_events(StackName=arn)["StackEvents"]
    return [
        {
            "logical": r["LogicalResourceId"]
            if r["ResourceType"] != "AWS::CloudFormation::Stack"
            else "Stack",
            "state": r["ResourceStatus"],
            "utc": r["Timestamp"].isoformat(),
        }
        for r in rows
        if r.get("ResourceStatus", "").endswith("FAILED")
    ][:12]


def deploy(s, acct, state, kind, params, report):
    require(
        kind == "compute" and not state.get("compute_attempt"),
        "Only one temporary compute create allowed",
    )
    alive(state, 3)
    cf = client(s, "cloudformation")
    name = names(state["token"], kind)
    params = {**params, "DeploymentApproval": "REVIEWED"}
    args = dict(
        StackName=name,
        TemplateBody=template(kind),
        Parameters=[
            {"ParameterKey": k, "ParameterValue": v} for k, v in params.items()
        ],
        Tags=[
            {"Key": "Project", "Value": "CloudVault"},
            {"Key": "CloudVaultRun", "Value": state["token"]},
        ],
        ClientRequestToken=name,
        TimeoutInMinutes=14,
        OnFailure="ROLLBACK",
    )
    if kind == "compute":
        args["Capabilities"] = ["CAPABILITY_NAMED_IAM"]
    require(
        params["BucketName"] == state["bucket"]
        and params["CapacityMode"] == "adaptive"
        and params["ReleaseSha256"] == RELEASE,
        "Unapproved create parameters",
    )
    state[kind + "_attempt"] = time.time()
    save(STATE, state)
    say("Starting new " + kind + " stack.")
    r = cf.create_stack(**args)
    state[kind] = r["StackId"]
    save(STATE, state)
    while True:
        alive(state, 18)
        desc = fetch(cf, state, kind, acct)
        if desc:
            status = desc["StackStatus"]
            report[kind + "_status"] = status
            if status == "CREATE_COMPLETE":
                report[kind + "_ready_utc"] = now()
                return desc
            if status != "CREATE_IN_PROGRESS":
                report[kind + "_failed_events"] = trace(cf, desc["StackId"])
                raise Stop(kind + " stack entered " + status)
        time.sleep(10)


def validate_data(s, stack, bucket, report):
    out = outputs(stack)
    require(
        out["BucketName"] == bucket
        and all(out[n + "Table"] == t for n, t in TABS.items()),
        "Unexpected data outputs",
    )
    obj = client(s, "s3")
    require(
        obj.get_bucket_versioning(Bucket=bucket).get("Status") == "Enabled",
        "Versioning",
    )
    block = obj.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]
    require(len(block) == 4 and all(block.values()), "Public access settings")
    enc = obj.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"][
        "Rules"
    ][0]
    require(
        enc["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256",
        "Bucket encryption",
    )
    require(
        not obj.get_bucket_policy_status(Bucket=bucket)["PolicyStatus"]["IsPublic"],
        "Bucket policy",
    )
    db = client(s, "dynamodb")
    for name in TABS.values():
        t = db.describe_table(TableName=name)["Table"]
        require(
            t["TableStatus"] == "ACTIVE"
            and t["DeletionProtectionEnabled"]
            and all(
                i["IndexStatus"] == "ACTIVE"
                for i in t.get("GlobalSecondaryIndexes", [])
            ),
            "Table or index not ready",
        )
        p = db.describe_continuous_backups(TableName=name)[
            "ContinuousBackupsDescription"
        ]
        require(
            p["PointInTimeRecoveryDescription"]["PointInTimeRecoveryStatus"]
            == "ENABLED",
            "PITR not ready",
        )
    report["data_controls"] = {
        "versioning": True,
        "public_access_block": True,
        "sse_s3": True,
        "bucket_policy_nonpublic": True,
        "tables_with_pitr": 3,
        "deletion_protection": True,
    }


def ready(s, stack, state, report):
    out = outputs(stack)
    alb = client(s, "elbv2")
    asg = client(s, "autoscaling")
    ec = client(s, "ec2")
    history = report["health_samples"] = []
    while True:
        alive(state, 21)
        groups = asg.describe_auto_scaling_groups(
            AutoScalingGroupNames=[out["AsgName"]]
        )["AutoScalingGroups"]
        require(
            len(groups) == 1 and groups[0]["DesiredCapacity"] == 2,
            "Expected two desired servers",
        )
        instances = [
            row["InstanceId"]
            for row in groups[0]["Instances"]
            if row["LifecycleState"] == "InService"
        ]
        desc = alb.describe_target_health(TargetGroupArn=out["TargetGroupArn"])[
            "TargetHealthDescriptions"
        ]
        healthy = [
            x["Target"]["Id"] for x in desc if x["TargetHealth"]["State"] == "healthy"
        ]
        history.append(
            {
                "at": now(),
                "in_service": len(instances),
                "healthy": len(healthy),
                "desired": 2,
            }
        )
        if len(history) % 4 == 1:
            say("Healthy targets: " + str(len(healthy)) + "/2")
        if len(healthy) == 2 and set(healthy) == set(instances):
            nodes = [
                row
                for res in ec.describe_instances(InstanceIds=healthy)["Reservations"]
                for row in res["Instances"]
            ]
            require(
                len(nodes) == 2
                and {x["Placement"]["AvailabilityZone"] for x in nodes} == set(AZ),
                "Expected two zones",
            )
            require(
                all(
                    x["InstanceType"] == "t3.micro"
                    and x["MetadataOptions"]["HttpTokens"] == "required"
                    and x.get("IamInstanceProfile", {})
                    .get("Arn", "")
                    .endswith("/cloudvault-runtime")
                    for x in nodes
                ),
                "Instance settings differ",
            )
            state["nodes"] = healthy
            save(STATE, state)
            report["target_zones"] = sorted(AZ)
            report["instance_profile_and_imdsv2"] = True
            return out["AlbDnsName"]
        time.sleep(12)


def error_counts(cw, arn, start, end):
    # Return only aggregate counts, never the load balancer ARN.
    path = arn.partition(":loadbalancer/")[2]
    require(
        re.fullmatch(r"app/[a-zA-Z0-9-]+/[a-f0-9]+", path),
        "Unexpected load balancer identifier",
    )
    require(timedelta(0) < end - start < timedelta(hours=2), "Invalid metrics window")
    series = {}
    for code in ("5XX", "500", "502", "503", "504"):
        points = cw.get_metric_statistics(
            Namespace="AWS/ApplicationELB",
            MetricName="HTTPCode_ELB_" + code + "_Count",
            Dimensions=[{"Name": "LoadBalancer", "Value": path}],
            StartTime=start,
            EndTime=end,
            Period=60,
            Statistics=["Sum"],
        )["Datapoints"]
        series[code] = [
            {"utc": p["Timestamp"].astimezone(UTC).isoformat(), "count": int(p["Sum"])}
            for p in sorted(points, key=lambda x: x["Timestamp"])
        ]
    return series


def delayed_metrics(s, acct, report):
    """Re-read aggregate data after cleanup without keeping compute alive."""
    end_record = report["cleanup"]
    if end_record.get("status") != "COMPUTE_REMOVED":
        return
    try:
        arn = read(STATE)["alb"]
        require(
            arn.startswith(
                "arn:aws:elasticloadbalancing:"
                + REGION
                + ":"
                + acct
                + ":loadbalancer/app/"
            ),
            "Unexpected metrics scope",
        )
        start = datetime.fromisoformat(report["trial_started_utc"])
        end = datetime.fromisoformat(end_record["started_utc"])
        report["load_balancer_errors_recheck"] = error_counts(
            client(s, "cloudwatch"), arn, start, end
        )
        report["metrics_rechecked_utc"] = now()
    except Exception as issue:
        report["metrics_recheck_warning"] = type(issue).__name__
    # A positive point from either read matters. Series overlap across reads and codes.
    positive = any(
        row["count"] > 0
        for key in ("load_balancer_errors", "load_balancer_errors_recheck")
        for rows in report.get(key, {}).values()
        for row in rows
    )
    report["alb_5xx_evidence"] = (
        "observed" if positive else "no positive point observed"
    )
    if positive:
        say("Load balancer 5xx data recorded. Review timestamps and browser_incidents.")
        if report.get("status") == "WEBSITE_CHECKS_PASSED":
            report.update(
                status="INCOMPLETE",
                reason="Load balancer 5xx metric during trial window",
            )


def health_series(cw, alb, target, start, end):
    lb = alb.partition(":loadbalancer/")[2]
    tg = target.partition(":targetgroup/")[2]
    require(
        re.fullmatch("app/[a-zA-Z0-9-]+/[a-f0-9]+", lb)
        and re.fullmatch("[a-zA-Z0-9-]+/[a-f0-9]+", tg)
        and timedelta(0) < end - start < timedelta(hours=2),
        "Unexpected health series scope",
    )
    points = cw.get_metric_statistics(
        Namespace="AWS/ApplicationELB",
        MetricName="HealthyHostCount",
        Dimensions=[
            {"Name": "LoadBalancer", "Value": lb},
            {"Name": "TargetGroup", "Value": "targetgroup/" + tg},
        ],
        StartTime=start,
        EndTime=end,
        Period=60,
        Statistics=["Minimum"],
    )["Datapoints"]
    return [
        {
            "utc": r["Timestamp"].astimezone(UTC).isoformat(),
            "minimum": float(r["Minimum"]),
        }
        for r in sorted(points, key=lambda x: x["Timestamp"])
    ]


def prior_health(s, acct, prior, before, report):
    # Read only metadata for the previous, deleted UploadFix stack if still available.
    arn = before["compute"]
    require(
        re.fullmatch("[a-f0-9]{16}", before["token"])
        and arn.startswith(
            "arn:aws:cloudformation:"
            + REGION
            + ":"
            + acct
            + ":stack/cloudvault-uploadfix-compute-"
            + before["token"]
            + "/"
        )
        and prior["release_sha256"] == RELEASE
        and prior["cleanup"]["status"] == "COMPUTE_REMOVED",
        "Unexpected previous stack",
    )
    resources = inventory(client(s, "cloudformation"), arn)
    require(
        resources.get("Alb") == before["alb"]
        and resources["TargetGroup"].startswith(
            "arn:aws:elasticloadbalancing:" + REGION + ":" + acct + ":targetgroup/"
        ),
        "Unexpected target group",
    )
    report["previous_health_minimum"] = health_series(
        client(s, "cloudwatch"),
        resources["Alb"],
        resources["TargetGroup"],
        datetime.fromisoformat(prior["trial_started_utc"]),
        datetime.fromisoformat(prior["cleanup"]["started_utc"]),
    )


def capture(s, state, report):
    # Export allowlisted fields only. Never write raw events, instance IDs or stack ARNs into the return report.
    cf = client(s, "cloudformation")
    resources = inventory(cf, state["compute"])
    if resources.get("TargetGroup"):
        targets = client(s, "elbv2").describe_target_health(
            TargetGroupArn=resources["TargetGroup"]
        )["TargetHealthDescriptions"]
        report["final_targets"] = [
            {
                "state": x["TargetHealth"]["State"],
                "reason": x["TargetHealth"].get("Reason"),
            }
            for x in targets
        ]
    alarms = [
        resources.get(k)
        for k in ["CpuAlarm", "HealthAlarm", "ErrorAlarm", "LoadBalancerErrorAlarm"]
        if resources.get(k)
    ]
    if alarms:
        cw = client(s, "cloudwatch")
        report["alarms"] = [
            {
                "metric": a["MetricName"],
                "period": a["Period"],
                "threshold": a["Threshold"],
                "state": a["StateValue"],
                "changed_utc": a["StateUpdatedTimestamp"].astimezone(UTC).isoformat()
                if a.get("StateUpdatedTimestamp")
                else None,
            }
            for a in cw.describe_alarms(AlarmNames=alarms)["MetricAlarms"]
        ]

    if resources.get("Alb") and resources.get("TargetGroup"):
        try:
            report["health_minimum"] = health_series(
                client(s, "cloudwatch"),
                resources["Alb"],
                resources["TargetGroup"],
                datetime.fromisoformat(report["trial_started_utc"]),
                datetime.now(UTC),
            )
        except Exception as exc:
            report["health_warning"] = type(exc).__name__
    if resources.get("Alb"):
        report["load_balancer_errors"] = error_counts(
            client(s, "cloudwatch"),
            resources["Alb"],
            datetime.fromtimestamp(state["start"], UTC),
            datetime.now(UTC),
        )


def retained(s, acct, report):
    import win32crypt

    previous = read(OLD / "run.json")
    prior = read(ROOT / "private" / "integration-result.json")
    require(
        previous.get("data")
        and previous.get("compute")
        and prior.get("status") == "WORKFLOW_VERIFIED"
        and prior.get("release_sha256") == BASE_RELEASE
        and prior["templates"] == PINS
        and prior.get("retained_data_stack_created")
        and prior.get("stored_versions_verified") == 3
        and prior.get("grant_removed")
        and read(OLD / "done.json") == prior["cleanup"]
        and prior["cleanup"]["status"] == "COMPUTE_REMOVED",
        "Original integration and cleanup proof required",
    )
    stack = fetch(client(s, "cloudformation"), previous, "data", acct)
    require(
        stack and stack["StackStatus"] == "CREATE_COMPLETE",
        "Retained stack unavailable",
    )
    bucket = "cloudvault-int-" + previous["token"]
    validate_data(s, stack, bucket, report)
    key = "releases/" + BASE_RELEASE + ".tar.gz"
    obj = client(s, "s3").get_object(Bucket=bucket, Key=key, ExpectedBucketOwner=acct)
    with obj["Body"] as stream:
        require(
            obj.get("VersionId") not in (None, "null")
            and digest(stream.read(5000000)) == BASE_RELEASE,
            "Retained release mismatch",
        )
    password = json.loads(
        win32crypt.CryptUnprotectData(
            (OLD / "demo.dpapi").read_bytes(), None, None, None, 1
        )[1]
    )
    require(
        all(
            isinstance(password.get(u), str) and len(password[u]) >= 16
            for u in ("alex", "sam")
        ),
        "Both protected AWS logins required",
    )
    report["retained_release_verified"] = True
    return bucket, password


def verify_release(store, acct, bucket, report):
    # The UploadFix run already published this exact immutable object.
    from bundle import bundle

    raw = bundle()
    require(digest(raw) == RELEASE, "Cloud release changed")
    kwargs = dict(
        Bucket=bucket, Key="releases/" + RELEASE + ".tar.gz", ExpectedBucketOwner=acct
    )
    obj = store.get_object(**kwargs)
    with obj["Body"] as stream:
        require(
            obj.get("VersionId") not in [None, "null"]
            and obj.get("ServerSideEncryption") == "AES256"
            and stream.read(len(raw) + 1) == raw,
            "Cloud release readback failed",
        )
    report["cloud_release_verified"] = True


def qa_account():
    # Keep one randomly named QA account accessible only to the same Windows user.
    import win32crypt

    info = {
        "login": "check" + secrets.token_hex(7),
        "password": secrets.token_urlsafe(24),
    }
    raw = json.dumps(info).encode()
    blob = win32crypt.CryptProtectData(raw, "MyCloudVault QA", None, None, None, 1)
    dest = HOME / "qa.dpapi"
    with dest.open("xb") as out:
        out.write(blob)
    require(
        win32crypt.CryptUnprotectData(dest.read_bytes(), None, None, None, 1)[1] == raw,
        "Windows profile storage failed",
    )
    return info


def check_rates(report):
    from scripts.preflight import rates

    rows = rates()
    report["regional_rates"] = rows
    for key in ("EC2 t3.micro", "gp3 storage", "ALB hours", "ALB LCU", "In-use IPv4"):
        row = rows.get(key)
        require(
            isinstance(row, dict)
            and 0 < float(row["usd"]) <= float(row["historical_model"]) * 1.10,
            "Check current AWS pricing for " + key,
        )

    def price(k):
        return float(rows[k]["usd"])

    report["one_hour_core_model_usd"] = round(
        3 * price("EC2 t3.micro")
        + price("ALB hours")
        + price("ALB LCU")
        + 5 * price("In-use IPv4")
        + 24 * price("gp3 storage") / 730,
        5,
    )
    require(report["one_hour_core_model_usd"] < 0.2, "Hourly price review needed")


def trial(s, acct, state, report, params, password):

    verify_release(client(s, "s3"), acct, state["bucket"], report)
    checkpoint(report)

    stack = deploy(
        s,
        acct,
        state,
        "compute",
        {
            **params,
            "BucketName": state["bucket"],
            "ReleaseKey": "releases/" + RELEASE + ".tar.gz",
            "ReleaseSha256": RELEASE,
            "AzA": AZ[0],
            "AzB": AZ[1],
            "CapacityMode": "adaptive",
            "TargetRequests": "300",
            "SecretParameterName": PARAM,
        },
        report,
    )
    dns = ready(s, stack, state, report)
    checkpoint(report)
    say(
        "Two healthy targets. Running the Edge checks. Leave the windows alone until prompted."
    )
    web.run(
        dns,
        password,
        report,
        qa_account,
        say,
        lambda: checkpoint(report),
        state["start"],
    )


def audit(s, state, cf):
    # The stack must be gone AND a second inspection must find no compute remnants.
    ec = client(s, "ec2")
    key = names(state["token"], "compute")
    f = [{"Name": "tag:aws:cloudformation:stack-name", "Values": [key]}]
    results = {}
    groups = client(s, "autoscaling")
    if state.get("group"):
        results["groups"] = len(
            groups.describe_auto_scaling_groups(AutoScalingGroupNames=[state["group"]])[
                "AutoScalingGroups"
            ]
        )
    if state.get("alb"):
        try:
            results["load_balancers"] = len(
                client(s, "elbv2").describe_load_balancers(
                    LoadBalancerArns=[state["alb"]]
                )["LoadBalancers"]
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "LoadBalancerNotFound":
                raise
            results["load_balancers"] = 0
    results["vpcs"] = len(ec.describe_vpcs(Filters=f)["Vpcs"])
    if state.get("vpc"):
        vf = [{"Name": "vpc-id", "Values": [state["vpc"]]}]
        results["interfaces"] = len(
            ec.describe_network_interfaces(Filters=vf)["NetworkInterfaces"]
        )
        results["instances"] = sum(
            len(r["Instances"])
            for r in ec.describe_instances(
                Filters=vf
                + [
                    {
                        "Name": "instance-state-name",
                        "Values": [
                            "pending",
                            "running",
                            "stopping",
                            "stopped",
                            "shutting-down",
                        ],
                    }
                ]
            )["Reservations"]
        )
    results["volumes"] = len(ec.describe_volumes(Filters=f)["Volumes"])
    for function, field, args, error in [
        ("get_role", "role", dict(RoleName=LOGICAL), "NoSuchEntity"),
        (
            "get_instance_profile",
            "profile",
            dict(InstanceProfileName=LOGICAL),
            "NoSuchEntity",
        ),
    ]:
        try:
            getattr(client(s, "iam"), function)(**args)
            results[field] = 1
        except ClientError as e:
            if e.response["Error"]["Code"] != error:
                raise
            results[field] = 0
    if state.get("volumes"):
        results["observed_root_disks"] = len(
            ec.describe_volumes(
                Filters=[{"Name": "volume-id", "Values": state["volumes"]}]
            )["Volumes"]
        )
    return results


def remember(s, cf, arn, state):
    res = inventory(cf, arn)
    require(
        set(res) <= set(json.loads(template("compute"))["Resources"]),
        "Unexpected compute resource. Inspect locally.",
    )
    for k, key in [("Vpc", "vpc"), ("Asg", "group"), ("Alb", "alb")]:
        if res.get(k):
            state[key] = res[k]
    save(STATE, state)
    if state.get("vpc"):
        nodes = client(s, "ec2").describe_instances(
            Filters=[{"Name": "vpc-id", "Values": [state["vpc"]]}]
        )
        state["volumes"] = sorted(
            set(state.get("volumes", []))
            | {
                dev["Ebs"]["VolumeId"]
                for group in nodes["Reservations"]
                for inst in group["Instances"]
                for dev in inst["BlockDeviceMappings"]
                if "Ebs" in dev
            }
        )
        save(STATE, state)


def cleanup(s, acct, state):
    if not state.get("compute_attempt"):
        return {"status": "NO_COMPUTE_ATTEMPT"}
    cf = client(s, "cloudformation")
    seen = False
    started = time.monotonic()
    requested = False
    result = {"started_utc": now()}
    while time.monotonic() - started < 840:
        current = fetch(cf, state, "compute", acct)
        if (
            current is None
            and not state.get("compute")
            and time.time() - state["compute_attempt"] < 75
        ):
            time.sleep(8)
            continue
        if current is None or current["StackStatus"] == "DELETE_COMPLETE":
            if current is None and state.get("compute") and not seen:
                raise Stop("Missing stack history. Verify compute deletion privately.")
            result["stack"] = "DELETE_COMPLETE" if current else "NO_STACK_RETURNED"
            result["remaining"] = audit(s, state, cf)
            if any(result["remaining"].values()):
                time.sleep(12)
                continue
            result["status"] = (
                "COMPUTE_REMOVED" if current else "NO_COMPUTE_STACK_FOUND"
            )
            result["finished_utc"] = now()
            return result
        seen = True
        arn = scope(current, state, "compute", acct)
        state["compute"] = arn
        if current["StackStatus"] == "DELETE_FAILED":
            result["failed_events"] = trace(cf, arn)
            result["status"] = "DELETE_FAILED"
            return result
        if current["StackStatus"] != "DELETE_IN_PROGRESS" and not requested:
            try:
                remember(s, cf, arn, state)
            except Stop:
                raise
            except Exception as e:
                result["inventory_warning"] = code(e)
            if (
                current["StackStatus"] in ["ROLLBACK_IN_PROGRESS", "CREATE_IN_PROGRESS"]
                and time.monotonic() - started < 90
            ):
                time.sleep(10)
                continue
            try:
                cf.delete_stack(
                    StackName=arn, ClientRequestToken="finish-" + state["token"]
                )
                requested = True
            except ClientError as e:
                if e.response["Error"]["Code"] != "ValidationError":
                    raise
        time.sleep(10)
    result["status"] = "UNCONFIRMED"
    return result


GOOD = {"COMPUTE_REMOVED", "NO_COMPUTE_ATTEMPT", "NO_COMPUTE_STACK_FOUND"}


def finish(s, acct):
    # A single Windows file lock serialises the normal and fallback cleanup paths.
    import msvcrt

    with (HOME / "cleanup.lock").open("a+b") as f:
        f.seek(0, 2)
        if not f.tell():
            f.write(b"0")
            f.flush()
        for _ in range(920):
            try:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(1)
        else:
            raise Stop("Cleanup lock is busy")
        try:
            state = read(STATE)
            if (HOME / "done.json").exists():
                return read(HOME / "done.json")
            try:
                out = cleanup(s, acct, state)
            except Exception as e:
                out = {"status": "UNCONFIRMED", "reason": code(e)}
            save(HOME / "cleanup.json", out)
            if out["status"] in GOOD:
                save(HOME / "done.json", out)
            return out
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def watch():
    start = read(STATE)["start"]
    save(HOME / "monitor.json", {"ready": True})
    end = time.monotonic() + max(0, 47 * 60 - (time.time() - start))
    while time.monotonic() < end:
        if (HOME / "done.json").exists():
            return
        time.sleep(5)
    for _ in range(3):
        try:
            s, acct = account()
            if finish(s, acct)["status"] in GOOD:
                return
        except Exception as e:
            save(HOME / "watch-warning.json", {"warning": code(e)})
        time.sleep(20)


def monitor():
    p = subprocess.Popen(
        [sys.executable, str(HERE / "runner.py"), "--watch"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    for _ in range(40):
        if (HOME / "monitor.json").exists() and p.poll() is None:
            return
        time.sleep(0.5)
    raise Stop("Local fallback monitor did not start. No deployment.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "mode", nargs="?", choices=["plan", "open", "recover"], default="plan"
    )
    parser.add_argument("--watch", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    require(os.name == "nt" and HOME.is_absolute(), "Use Windows Git Bash")
    if args.watch:
        watch()
        return 0
    if args.mode == "recover":
        require(STATE.exists(), "No trial record to recover")
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        status = finish(*account())
        source = local_report() if local_report().is_file() else PUBLIC
        report = read(source) if source.exists() else {"status": "INTERRUPTED"}
        report["cleanup"] = status
        say("Cleanup check: " + status["status"])
        finalise(report)
        return 0 if status["status"] in GOOD else 2
    verify_source()
    require(
        datetime.now(UTC) + timedelta(hours=2) < DEADLINE, "Trial window has closed"
    )
    require(
        not HOME.exists() and not PUBLIC.exists(),
        "One-run record already exists. Do not repeat. Use recover for cleanup.",
    )
    report = {
        "started_utc": now(),
        "release_sha256": RELEASE,
        "templates": {**PINS, "compute": CLOUD_TEMPLATE},
        "mode": "adaptive 2-3 nodes, private Edge session",
        "region": REGION,
        "public_dns_changed": False,
        "transport": "certificate-verified hostname with direct ALB routing",
        "status": "PREFLIGHT",
    }
    try:
        s, acct = account()
        params, credits = inspect(s)
        # The previous release used the same ALB metrics. Historical reads are best effort.
        try:
            prior = read(ROOT / "private" / "uploadfix-result.json")
            before = read(OLD.parent / "uploadfix-v1-20261230" / "run.json")
            require(
                prior["cleanup"]["status"] == "COMPUTE_REMOVED"
                and before["alb"].startswith(
                    "arn:aws:elasticloadbalancing:"
                    + REGION
                    + ":"
                    + acct
                    + ":loadbalancer/app/"
                ),
                "Previous trial unavailable",
            )
            report["prior_load_balancer_errors"] = error_counts(
                client(s, "cloudwatch"),
                before["alb"],
                datetime.fromisoformat(prior["trial_started_utc"]),
                datetime.fromisoformat(prior["finished_utc"]),
            )
            try:
                prior_health(s, acct, prior, before, report)
            except Exception as issue:
                report["prior_health_warning"] = type(issue).__name__
        except Exception as issue:
            report["prior_metrics_warning"] = type(issue).__name__
        bucket, password = retained(s, acct, report)
        verify_release(client(s, "s3"), acct, bucket, report)
        report["credits_before"] = credits
        check_rates(report)
        import socket

        try:
            socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
            report["client_resolves_host"] = True
        except OSError:
            report["client_resolves_host"] = False
        say(
            "Client DNS resolved the website before launch: "
            + str(report["client_resolves_host"])
        )
        say(
            "One-hour core estimate with three nodes, USD "
            + str(report["one_hour_core_model_usd"])
            + ". Excludes variable services. Planning allowance USD 1."
        )
    except Exception as e:
        report.update(status="STOPPED_BEFORE_CREATION", reason=code(e))
        save(ROOT / "private" / "handover-preflight.json", report)
        raise
    say("Account, quota, /32 client, certificate, templates and names checked.")
    if args.mode == "plan":
        say("READ_ONLY_READY. No AWS resources created.")
        report["status"] = "READ_ONLY_READY"
        save(ROOT / "private" / "handover-preflight.json", report)
        return 0
    records.probe(HOME.parent)
    HOME.mkdir(parents=True, exist_ok=False)
    state = {"token": secrets.token_hex(8), "start": time.time(), "bucket": bucket}
    save(STATE, state)
    report.update(status="STARTED", trial_started_utc=now(), planning_allowance_usd=1)
    save(local_report(), report)
    try:
        monitor()
        trial(s, acct, state, report, params, password)
        require(
            report.get("registration") == "REGISTERED_AND_SIGNED_IN",
            "Registration was not verified",
        )
        require(
            web.completed(report.get("interactive", {})), "Handover was not completed"
        )
        require(
            report.get("mixed_upload_verified")
            and report.get("version_warning_verified"),
            "Missing upload recovery checks",
        )
        require(report.get("bulk_move_verified"), "Missing bulk check")
        require(report.get("mp4_frame_verified"), "Missing video frame check")
        require(report.get("actions_verified"), "Missing file menu checks")
        require(report.get("explorer_verified"), "Missing file browser checks")
        require(report.get("recovery_verified"), "Missing private recovery check")
        require(
            report.get("duplicate_verified") and report.get("interactive_layout"),
            "New workflow checks incomplete",
        )
        report["status"] = "WEBSITE_CHECKS_PASSED"
    except BaseException as e:
        report.update(
            status="INCOMPLETE", reason=code(e), diagnostics=records.diagnostic(e)
        )
        say("Stopped: " + code(e))
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            if state.get("compute") and time.time() - state["start"] < 44 * 60:
                capture(s, state, report)
        except Exception as e:
            report["export_warning"] = code(e)
        try:
            checkpoint(report)
        except Exception as exc:
            report["checkpoint_issue"] = records.diagnostic(exc)
        say("Checking the temporary stack for scoped cleanup. Keep this PC awake.")
        result = finish(s, acct)
        report["cleanup"] = result
        report["existing_data_preserved_by_design"] = True
        report["finished_utc"] = now()
        checkpoint(report)
        say("Cleanup check: " + result["status"])
        delayed_metrics(s, acct, report)
        finalise(report)
    say("Website checks: " + report["status"])
    if result["status"] not in GOOD:
        say(
            "URGENT: cleanup unconfirmed. Use recover and inspect the temporary compute stack."
        )
        return 2
    return 0 if report["status"] == "WEBSITE_CHECKS_PASSED" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print("Stopped:", code(error), flush=True)
        print(
            "If creation was attempted, check the local record and run recover. Do not repeat open blindly."
        )
        sys.exit(2)
