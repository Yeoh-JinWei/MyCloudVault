"""Explicit opt-in CLI checks. Never echo raw service output, identifiers or error strings."""

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
REGION = "ap-southeast-2"
PROFILE = "cloudvault-personal"
ALLOWED = {
    ("sts", "get-caller-identity"),
    ("freetier", "get-account-plan-state"),
    ("ec2", "describe-instances"),
    ("ec2", "describe-instance-type-offerings"),
    ("service-quotas", "get-service-quota"),
    ("acm", "list-certificates"),
    ("pricing", "get-products"),
    ("cloudformation", "validate-template"),
    ("dynamodb", "list-tables"),
    ("elbv2", "describe-load-balancers"),
}


def query(service, action, *args):
    if (service, action) not in ALLOWED:
        raise ValueError("Read-only guard")
    region = "us-east-1" if service == "pricing" else REGION
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")}
    env.update(
        AWS_IGNORE_CONFIGURED_ENDPOINT_URLS="true",
        AWS_RETRY_MODE="standard",
        AWS_MAX_ATTEMPTS="2",
    )
    command = [
        "aws",
        "--profile",
        PROFILE,
        "--region",
        region,
        "--no-cli-pager",
        "--no-cli-auto-prompt",
        "--cli-connect-timeout",
        "6",
        "--cli-read-timeout",
        "12",
        "--output",
        "json",
        service,
        action,
        *args,
    ]
    try:
        raw = subprocess.run(
            command, cwd=BASE, env=env, capture_output=True, timeout=40
        )
        if raw.returncode:
            return None
        return json.loads(raw.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def rates():
    output = {}
    for name, service, attributes, baseline, multiplier in json.loads(
        (BASE / "deploy/rates.json").read_text()
    ):
        filters = [
            {"Type": "TERM_MATCH", "Field": k, "Value": v}
            for k, v in dict(attributes, regionCode=REGION).items()
        ]
        res = query(
            "pricing",
            "get-products",
            "--service-code",
            service,
            "--filters",
            json.dumps(filters),
            "--max-items",
            "100",
        )
        values = set()
        if res and not res.get("NextToken"):
            for item in res.get("PriceList", []):
                row = json.loads(item) if isinstance(item, str) else item
                for term in row.get("terms", {}).get("OnDemand", {}).values():
                    for d in term["priceDimensions"].values():
                        price = Decimal(d["pricePerUnit"]["USD"])
                        if price > 0 and d.get("beginRange", "0") == "0":
                            values.add(
                                (
                                    price * multiplier,
                                    d["unit"],
                                    row.get("publicationDate"),
                                )
                            )
        if len(values) == 1:
            usd, unit, publication = values.pop()
            output[name] = {
                "usd": str(usd),
                "per": multiplier,
                "unit": unit,
                "catalogue_date": publication,
                "historical_model": baseline,
            }
        else:
            output[name] = "unknown"
    return output


def run():
    report = {
        "checked_utc": datetime.now(UTC).isoformat(),
        "region": REGION,
        "deployment_authorised": False,
    }
    if not shutil.which("aws"):
        return dict(report, blocked="AWS CLI unavailable")
    identity = query("sts", "get-caller-identity")
    if not identity:
        return dict(report, blocked="Profile unavailable or expired")
    old = BASE.parent / "scripts" / "phase26_check.py"
    control = (
        re.search(
            r"^EXPECTED_SUFFIX\s*=\s*['\"]([0-9]{4})['\"]",
            old.read_text(encoding="utf-8"),
            re.M,
        )
        if old.exists()
        else None
    )
    if not control or not identity.get("Account", "").endswith(control[1]):
        return dict(report, blocked="Prior profile check absent or account mismatch")
    p = query("freetier", "get-account-plan-state") or {}
    report.update(
        plan=p.get("accountPlanType"),
        status=p.get("accountPlanStatus"),
        remaining=p.get("accountPlanRemainingCredits", {}).get("amount"),
        expiry=p.get("accountPlanExpirationDate"),
    )
    if report["plan"] != "FREE" or report["status"] != "ACTIVE":
        return dict(report, blocked="Review plan privately. Do not upgrade.")
    report["quota_vcpu"] = (
        (
            query(
                "service-quotas",
                "get-service-quota",
                "--service-code",
                "ec2",
                "--quota-code",
                "L-1216C47A",
            )
            or {}
        )
        .get("Quota", {})
        .get("Value")
    )
    ec = query(
        "ec2",
        "describe-instances",
        "--filters",
        "Name=instance-state-name,Values=pending,running,stopping",
    )
    report["active_instance_count"] = (
        sum(len(r["Instances"]) for r in ec["Reservations"]) if ec else None
    )
    az = query(
        "ec2",
        "describe-instance-type-offerings",
        "--location-type",
        "availability-zone",
        "--filters",
        "Name=instance-type,Values=t3.micro",
    )
    report["offered_both_zones"] = (
        {REGION + "a", REGION + "c"}
        <= {x["Location"] for x in az["InstanceTypeOfferings"]}
        if az
        else None
    )
    cert = query("acm", "list-certificates", "--certificate-statuses", "ISSUED")
    report["issued_domain_listed"] = (
        any(
            "app.mycloudvault.tech"
            in [i["DomainName"], *i.get("SubjectAlternativeNameSummaries", [])]
            for i in cert["CertificateSummaryList"]
        )
        if cert
        else None
    )
    ddb = query("dynamodb", "list-tables")
    report["existing_project_tables"] = (
        len(
            set(ddb["TableNames"])
            & {"cloudvault-users", "cloudvault-documents", "cloudvault-shares"}
        )
        if ddb
        else None
    )
    lbs = query("elbv2", "describe-load-balancers")
    report["regional_load_balancers"] = len(lbs["LoadBalancers"]) if lbs else None
    for template in ["compute", "data"]:
        report[template + "_template_validated"] = (
            query(
                "cloudformation",
                "validate-template",
                "--template-body",
                "file://deploy/" + template + ".json",
            )
            is not None
        )
    report["regional_rates"] = rates()
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
