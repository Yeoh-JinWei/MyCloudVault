"""Keep private AWS identifiers out of the exported results."""

import json
import threading
from datetime import UTC, datetime

from workflow import now, require


def shape(asg, alb, out):
    a = asg.describe_auto_scaling_groups(AutoScalingGroupNames=[out["AsgName"]])[
        "AutoScalingGroups"
    ]
    require(
        len(a) == 1
        and a[0]["MinSize"] == 2
        and a[0]["MaxSize"] == 3
        and a[0]["DesiredCapacity"] in (2, 3)
        and a[0]["TargetGroupARNs"] == [out["TargetGroupArn"]],
        "Group constraints differ",
    )
    nodes = a[0]["Instances"]
    live = {i["InstanceId"] for i in nodes if i["LifecycleState"] == "InService"}
    targets = alb.describe_target_health(TargetGroupArn=out["TargetGroupArn"])[
        "TargetHealthDescriptions"
    ]
    healthy = {
        x["Target"]["Id"] for x in targets if x["TargetHealth"]["State"] == "healthy"
    }
    return dict(
        utc=now(),
        desired=a[0]["DesiredCapacity"],
        in_service=len(live),
        healthy=len(healthy),
        aligned=live == healthy,
        zones=sorted(i["AvailabilityZone"] for i in nodes if i["InstanceId"] in live),
    ), nodes


def stable(x, n):
    return (
        x["desired"] == x["healthy"] == x["in_service"] == n
        and x["aligned"]
        and len(set(x["zones"])) == 2
    )


class Watch:
    def __init__(self, r, s, state, out, report):
        self.r, self.s, self.state, self.out, self.report = r, s, state, out, report
        self.asg = r.client(s, "autoscaling")
        self.alb = r.client(s, "elbv2")
        self.nodes = {}
        self.events = report["capacity"] = []
        self.errors = 0
        self.end = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def poll(self):
        row, nodes = shape(self.asg, self.alb, self.out)
        for i in nodes:
            require(
                i.get("InstanceType", "t3.micro") == "t3.micro",
                "Unexpected instance class",
            )
            self.nodes.setdefault(i["InstanceId"], "vm" + str(len(self.nodes) + 1))
        row["members"] = {
            self.nodes[i["InstanceId"]]: i["LifecycleState"] for i in nodes
        }
        if not self.events or any(
            row[k] != self.events[-1][k] for k in ("healthy", "desired", "in_service")
        ):
            self.r.say(
                "Desired / in service / healthy: "
                + "/".join(str(row[k]) for k in ("desired", "in_service", "healthy"))
            )
        self.events.append(row)
        self.errors = 0

    def loop(self):
        while not self.end.wait(12):
            try:
                self.poll()
            except Exception as e:
                self.errors += 1
                self.report.setdefault("sampling_warnings", []).append(
                    dict(utc=now(), reason=self.r.code(e))
                )

    def close(self):
        self.end.set()
        self.thread.join(55)

    def guard(self):
        self.r.alive(self.state, 88)
        require(
            self.errors < 3
            and self.thread.is_alive()
            and (
                datetime.now(UTC) - datetime.fromisoformat(self.events[-1]["utc"])
            ).total_seconds()
            < 85,
            "Sampling interrupted",
        )


def metric_specs(out, res, nodes):
    label = res["Alb"].split("loadbalancer/")[1]
    lb = {"LoadBalancer": label}
    both = {**lb, "TargetGroup": out["TargetGroupArn"].split(":")[-1]}
    for name, stat in [
        ("RequestCountPerTarget", "Sum"),
        ("HealthyHostCount", "Minimum"),
        ("HTTPCode_Target_5XX_Count", "Sum"),
        ("TargetResponseTime", "Average"),
    ]:
        yield name, "AWS/ApplicationELB", name, both, stat, 60
    for name in ["RequestCount", "HTTPCode_ELB_5XX_Count"]:
        yield name, "AWS/ApplicationELB", name, lb, "Sum", 60
    for name in [
        "GroupDesiredCapacity",
        "GroupInServiceInstances",
        "GroupPendingInstances",
    ]:
        yield (
            name,
            "AWS/AutoScaling",
            name,
            {"AutoScalingGroupName": out["AsgName"]},
            "Maximum",
            60,
        )
    for instance, alias in nodes.items():
        for metric in ("CPUUtilization", "CPUCreditBalance"):
            yield (
                alias + "_" + metric,
                "AWS/EC2",
                metric,
                {"InstanceId": instance},
                "Average",
                300,
            )


def metrics(cw, specs, start):
    queries = []
    series = {}
    for i, (key, ns, name, dims, stat, period) in enumerate(specs):
        series[key] = dict(period_s=period, stat=stat, points=[])
        queries.append(
            dict(
                Id="q" + str(i),
                MetricStat=dict(
                    Metric=dict(
                        Namespace=ns,
                        MetricName=name,
                        Dimensions=[dict(Name=k, Value=v) for k, v in dims.items()],
                    ),
                    Period=period,
                    Stat=stat,
                ),
                ReturnData=True,
            )
        )
    response = cw.get_metric_data(
        MetricDataQueries=queries,
        StartTime=start,
        EndTime=datetime.now(UTC),
        ScanBy="TimestampAscending",
    )
    require(not response.get("NextToken"), "Metric export truncated")
    for row in response["MetricDataResults"]:
        rec = series[specs[int(row["Id"][1:])][0]]
        rec["status"] = row["StatusCode"]
        rec["points"] = [
            [t.isoformat(), v]
            for t, v in zip(row["Timestamps"], row["Values"], strict=True)
        ]
    return series


def evidence(w, res, report):
    r = w.r
    cw = r.client(w.s, "cloudwatch")
    start = datetime.fromtimestamp(w.state["compute_attempt"], UTC)

    def activity():
        data = report["activities"] = []
        for a in w.asg.describe_scaling_activities(
            AutoScalingGroupName=w.out["AsgName"], MaxRecords=50
        )["Activities"]:
            cause = a.get("Cause", "").lower()
            desc = a.get("Description", "").lower()
            data.append(
                dict(
                    start=a["StartTime"].isoformat(),
                    end=a["EndTime"].isoformat() if a.get("EndTime") else None,
                    status=a["StatusCode"],
                    action="launch"
                    if "launch" in desc
                    else "terminate"
                    if "terminat" in desc
                    else "other",
                    policy_mentioned="policy" in cause,
                    alarm_mentioned="alarm" in cause,
                    health_mentioned="health" in cause,
                    elb_mentioned="elb" in cause or "load balanc" in cause,
                )
            )

    def alarms():
        names = {
            res[k]: k for k in ("HealthAlarm", "CpuAlarm", "ErrorAlarm") if res.get(k)
        }
        for policy in w.asg.describe_policies(AutoScalingGroupName=w.out["AsgName"])[
            "ScalingPolicies"
        ]:
            for i, item in enumerate(policy.get("Alarms", [])):
                names[item["AlarmName"]] = "Tracking" + str(i + 1)
        transitions = report["alarm_history"] = []
        for a in cw.describe_alarms(AlarmNames=list(names))["MetricAlarms"]:
            entry = dict(
                label=names[a["AlarmName"]],
                metric=a.get("MetricName"),
                comparison=a.get("ComparisonOperator"),
                threshold=a.get("Threshold"),
                period=a.get("Period"),
                evaluation_periods=a.get("EvaluationPeriods"),
                snapshot=a["StateValue"],
                changes=[],
            )
            transitions.append(entry)
            for item in cw.describe_alarm_history(
                AlarmName=a["AlarmName"],
                HistoryItemType="StateUpdate",
                StartDate=start,
                MaxRecords=50,
            )["AlarmHistoryItems"]:
                h = json.loads(item["HistoryData"])
                entry["changes"].append(
                    [
                        item["Timestamp"].isoformat(),
                        h.get("oldState", {}).get("stateValue"),
                        h.get("newState", {}).get("stateValue"),
                    ]
                )

    def series():
        report["metrics"] = metrics(cw, list(metric_specs(w.out, res, w.nodes)), start)

    for func in (activity, alarms, series):
        try:
            r.alive(w.state, 93)
            func()
        except Exception as e:
            report.setdefault("export_warnings", {})[func.__name__] = r.code(e)
