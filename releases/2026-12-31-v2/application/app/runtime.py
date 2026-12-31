"""EC2 entry point, started by Gunicorn after the worker forks."""

import logging
import os
import queue
import secrets
import threading
import time

import boto3
from botocore.config import Config

from . import create_app
from .store import IO_ERRORS
from .store import Vault


class Events(logging.Handler):
    """Best-effort bounded queue. Only app-generated event templates can enter the stream."""

    def __init__(self, client, node):
        super().__init__()
        self.client = client
        self.node = node
        self.events = queue.Queue(maxsize=512)
        self.dropped = 0
        threading.Thread(target=self.flush_events, daemon=True).start()

    def emit(self, record):
        if record.msg not in ("request %s %s %s", "failure %s %s", "ready %s"):
            return
        try:
            self.events.put_nowait(
                {
                    "timestamp": int(record.created * 1000),
                    "message": record.getMessage(),
                }
            )
        except queue.Full:
            self.dropped += 1

    def flush_events(self):
        stream = {
            "logGroupName": "/cloudvault/app",
            "logStreamName": "app-" + self.node,
        }
        opened = False
        while True:
            batch = [self.events.get()]
            time.sleep(1)
            while len(batch) < 250:
                try:
                    batch.append(self.events.get_nowait())
                except queue.Empty:
                    break
            try:
                if not opened:
                    try:
                        self.client.create_log_stream(**stream)
                    except self.client.exceptions.ResourceAlreadyExistsException:
                        pass
                    opened = True
                self.client.put_log_events(
                    **stream, logEvents=sorted(batch, key=lambda e: e["timestamp"])
                )
            except IO_ERRORS:
                self.dropped += len(batch)
                logging.getLogger("gunicorn.error").warning(
                    "CloudWatch delivery failed; dropped total %d", self.dropped
                )


def production():
    region = os.environ["CLOUDVAULT_REGION"]
    if region != "ap-southeast-2":
        raise RuntimeError("Check deployment region")
    session = boto3.Session(region_name=region)
    creds = session.get_credentials()
    if not creds or creds.method != "iam-role":
        raise RuntimeError("An EC2 role is required")
    cfg = Config(
        connect_timeout=3,
        read_timeout=6,
        retries={"total_max_attempts": 3, "mode": "standard"},
    )
    param = session.client("ssm", config=cfg).get_parameter(
        Name=os.environ["CLOUDVAULT_SECRET_PARAMETER"], WithDecryption=True
    )["Parameter"]
    if param["Type"] != "SecureString":
        raise RuntimeError("SecureString required")
    vault = Vault(session, os.environ["CLOUDVAULT_BUCKET"], region)
    node = secrets.token_hex(6)
    app = create_app(vault, param["Value"], node=node)
    app.logger.setLevel(logging.INFO)
    app.logger.addHandler(Events(session.client("logs", config=cfg), node))
    app.logger.info("ready %s", node)
    return app
