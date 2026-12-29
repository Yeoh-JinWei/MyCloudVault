"""Region-level billing evidence. Never attribute a shared bill to this project alone."""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from botocore.config import Config
from runner import REGION, code
from workflow import now, require


def price(s):
    p = s.client(
        "pricing",
        region_name="us-east-1",
        config=Config(
            connect_timeout=5, read_timeout=12, retries={"total_max_attempts": 2}
        ),
    )
    ret = p.get_products(
        ServiceCode="AmazonDynamoDB",
        Filters=[
            dict(Type="TERM_MATCH", Field=k, Value=v)
            for k, v in [
                ("regionCode", REGION),
                ("usagetype", "APS2-RestoreDataSize-Bytes"),
            ]
        ],
        MaxResults=100,
    )
    vals = set()
    for doc in ret.get("PriceList", []):
        x = json.loads(doc)
        for term in x["terms"]["OnDemand"].values():
            for dim in term["priceDimensions"].values():
                val = Decimal(dim["pricePerUnit"]["USD"])
                if val > 0:
                    vals.add((str(val), dim["unit"]))
    require(
        not ret.get("NextToken") and len(vals) == 1,
        "DynamoDB restore rate ambiguous or unavailable",
    )
    rate, unit = vals.pop()
    require(
        Decimal(rate) <= 2 and "GB" in unit.upper(),
        "Restore rate outside planning bound",
    )
    return {"usd": rate, "unit": unit}


def snapshot(s):
    day = datetime.now(UTC).date()
    end = min(day + timedelta(days=1), day.fromisoformat("2027-01-04"))
    out = dict(
        at=now(),
        start="2026-12-29",
        end_exclusive=str(end),
        scope="Sydney region, all account usage. No resource-level attribution. Data can lag.",
    )
    try:
        ce = s.client(
            "ce",
            region_name="us-east-1",
            config=Config(
                connect_timeout=5, read_timeout=20, retries={"total_max_attempts": 1}
            ),
        )
        response = ce.get_cost_and_usage(
            TimePeriod={"Start": out["start"], "End": str(end)},
            Granularity="DAILY",
            Metrics=["UnblendedCost"],
            Filter={"Dimensions": {"Key": "REGION", "Values": [REGION]}},
            GroupBy=[
                {"Type": "DIMENSION", "Key": k} for k in ["SERVICE", "RECORD_TYPE"]
            ],
        )
        out["truncated"] = bool(response.get("NextPageToken"))
        out["days"] = []
        for d in response["ResultsByTime"]:
            row = dict(
                date=d["TimePeriod"]["Start"], estimated=d.get("Estimated"), groups=[]
            )
            for g in d.get("Groups", []):
                svc, kind = g["Keys"]
                m = g["Metrics"]["UnblendedCost"]
                if Decimal(m["Amount"]) != 0:
                    row["groups"].append(
                        dict(
                            service=svc,
                            record_type=kind,
                            amount=m["Amount"],
                            unit=m["Unit"],
                        )
                    )
            out["days"].append(row)
        out["status"] = (
            "regional snapshot"
            if any(x["groups"] for x in out["days"])
            else "no nonzero records returned, spending unconfirmed"
        )
    except Exception as e:
        out.update(status="unavailable", reason=code(e))
    return out
