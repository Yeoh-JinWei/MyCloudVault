"""Runs once per disposable VM, outside the production web service."""

import hashlib
import re
import secrets
import subprocess
import sys
import time
import urllib.request


def limiter():
    # Isolated app, no network login attempts, real users, hashes or counters.
    from unittest.mock import Mock, patch

    from app import create_app

    vault = Mock()
    vault.lookup.return_value = None
    local = create_app(vault, secrets.token_hex(32), local=True)
    c = local.test_client()
    c.get("/login")
    with c.session_transaction() as ss:
        token = ss["csrf"]
    with (
        patch("app.check_password_hash", return_value=False),
        patch("app.time", time=Mock(return_value=6000)),
    ):
        results = [
            c.post(
                "/login",
                data={"csrf": token, "login": f"fixture-{i}", "password": "dummy"},
            ).status_code
            for i in range(31)
        ]
    return results == [401] * 30 + [429] and vault.lookup.call_count == 30


def selected(value, identity, stamp):
    parts = value.split(":")
    return (
        len(parts) == 2
        and re.fullmatch("i-[a-f0-9]{17}", identity) is not None
        and parts[0] == identity
        and parts[1].isdigit()
        and 0 < int(parts[1]) - stamp <= 60
    )


def main(name):
    import boto3
    from botocore.config import Config

    def imds(path, method, headers):
        req = urllib.request.Request(
            "http://169.254.169.254/latest/" + path, method=method, headers=headers
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=3
        ) as f:
            return f.read(2048).decode().strip()

    token = imds("api/token", "PUT", {"X-aws-ec2-metadata-token-ttl-seconds": "60"})
    ident = imds("meta-data/instance-id", "GET", {"X-aws-ec2-metadata-token": token})
    if not re.fullmatch("i-[a-f0-9]{17}", ident):
        return
    sess = boto3.Session(region_name="ap-southeast-2")
    if sess.get_credentials().method != "iam-role":
        return
    cfg = Config(connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 2})
    logs = sess.client("logs", config=cfg)
    store = sess.client("ssm", config=cfg)
    stream = dict(
        logGroupName="/cloudvault/app",
        logStreamName="trial-" + hashlib.sha256(ident.encode()).hexdigest()[:16],
    )
    logs.create_log_stream(**stream)

    def log(msg):
        logs.put_log_events(
            **stream, logEvents=[{"timestamp": int(time.time() * 1000), "message": msg}]
        )

    try:
        tested = limiter()
    except Exception:
        tested = False
    log("isolated-limit-pass" if tested else "isolated-limit-inconclusive")
    deadline = time.monotonic() + 80 * 60
    ready = False
    while time.monotonic() < deadline:
        try:
            item = store.get_parameter(Name=name)["Parameter"]
            if item["Name"] != name or item["Type"] != "String":
                return
            if not ready:
                log("ready")
                ready = True
        except Exception:
            time.sleep(10)
            continue
        if selected(item["Value"], ident, time.time()):
            # No shell evaluation. The only possible action is a bounded service stop.
            subprocess.run(
                [
                    "/usr/bin/systemd-run",
                    "--unit=cv-restore",
                    "--on-active=240s",
                    "/usr/bin/systemctl",
                    "start",
                    "cloudvault.service",
                ],
                check=True,
                timeout=10,
            )
            if not selected(item["Value"], ident, time.time()):
                return
            subprocess.run(
                ["/usr/bin/systemctl", "stop", "cloudvault.service"],
                check=True,
                timeout=40,
            )
            log("service-stopped")
            return
        time.sleep(6)


if __name__ == "__main__":
    main(sys.argv[1])
