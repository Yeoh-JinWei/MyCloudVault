"""Compare identical fixed/adaptive dashboard windows on the same deployment."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

from load_test import Dashboard, accepted, login, window
from observe import Watch, evidence, stable
from workflow import now, require


def change_request(stack, token):
    values = {x["ParameterKey"]: x["ParameterValue"] for x in stack["Parameters"]}
    require(
        values["CapacityMode"] == "fixed" and values["TargetRequests"] == "300",
        "Unexpected policy starting point",
    )
    return dict(
        StackName=stack["StackId"],
        UsePreviousTemplate=True,
        Capabilities=["CAPABILITY_NAMED_IAM"],
        Parameters=[
            dict(ParameterKey=k, ParameterValue="adaptive")
            if k == "CapacityMode"
            else dict(ParameterKey=k, UsePreviousValue=True)
            for k in values
        ],
        ClientRequestToken="adaptive-" + token,
    )


def validate_policy(rows, label):
    require(
        len(rows) == 1
        and rows[0]["PolicyType"] == "TargetTrackingScaling"
        and rows[0].get("Enabled", True),
        "Tracking policy missing",
    )
    config = rows[0]["TargetTrackingConfiguration"]
    metric = config["PredefinedMetricSpecification"]
    require(
        config["TargetValue"] == 300
        and not config.get("DisableScaleIn", False)
        and metric.get("PredefinedMetricType") == "ALBRequestCountPerTarget"
        and metric.get("ResourceLabel") == label,
        "Tracking policy differs",
    )


def enable(w, cf, acct, res):
    r = w.r
    state = w.state
    stack = r.fetch(cf, state, "compute", acct)
    require(
        stack
        and stack["StackStatus"] == "CREATE_COMPLETE"
        and stack["StackId"] == state["compute"],
        "Stack changed",
    )
    body = cf.get_template(StackName=state["compute"], TemplateStage="Original")[
        "TemplateBody"
    ]
    require(
        (json.loads(body) if isinstance(body, str) else body)
        == json.loads(r.template("compute")),
        "Live template differs",
    )
    r.remember(w.s, cf, state["compute"], state)
    w.guard()
    w.report["update_start"] = now()
    rsp = cf.update_stack(**change_request(stack, state["token"]))
    require(rsp["StackId"] == state["compute"], "Unexpected update target")
    end = time.monotonic() + 420
    while True:
        time.sleep(8)
        w.guard()
        current = r.fetch(cf, state, "compute", acct)
        status = current["StackStatus"]
        require(
            time.monotonic() < end
            and status
            in (
                "CREATE_COMPLETE",
                "UPDATE_IN_PROGRESS",
                "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS",
                "UPDATE_COMPLETE",
            ),
            "Update stalled or rolled back",
        )
        if status == "UPDATE_COMPLETE":
            break
    require(
        r.outputs(current) == w.out
        and r.inventory(cf, state["compute"])["Alb"] == res["Alb"],
        "Deployment changed",
    )
    label = (
        res["Alb"].split("loadbalancer/")[1]
        + "/"
        + w.out["TargetGroupArn"].split(":")[-1]
    )
    validate_policy(
        w.asg.describe_policies(AutoScalingGroupName=w.out["AsgName"])[
            "ScalingPolicies"
        ],
        label,
    )
    w.report.update(
        adaptive_enabled_utc=now(), policy_target_per_minute=300, scale_in_enabled=True
    )


def run(r, s, acct, state, report, stack, dns, password):
    cf = r.client(s, "cloudformation")
    res = r.inventory(cf, state["compute"])
    require("ScalePolicy" not in res, "Fixed mode has a scaling policy")
    w = Watch(r, s, state, r.outputs(stack), report)
    require(
        not w.asg.describe_policies(AutoScalingGroupName=w.out["AsgName"])[
            "ScalingPolicies"
        ],
        "Unexpected scaling policy",
    )
    w.poll()
    require(stable(w.events[-1], 2), "Control not ready")
    report["workload"] = (
        "Authenticated GET / · existing soft-deleted fixture, zero visible files · persistent HTTPS · up to 14 client threads · no retry"
    )
    folder = r.PUBLIC.parent / "performance-samples"
    folder.mkdir(exist_ok=False)
    get = Dashboard(dns)
    wins = report["windows"] = {}
    w.thread.start()
    try:
        with ThreadPoolExecutor(max_workers=14) as pool:

            def stage(key, rate, length, stop=lambda: False):
                w.guard()
                r.say(f"{key} · {rate} dashboard reads/s for up to {length} s")
                d = wins[key] = window(
                    pool, get, rate, length, folder, key, w.guard, stop
                )
                r.save(r.PUBLIC, report)
                r.say(
                    f"{key} · {d['success']}/{d['slots']} valid, p95 {d['p95_ms']} ms"
                )
                return d

            get.cookie = login(get.talk, password)
            require(stage("warmup", 5, 10)["success"] == 50, "Warm-up failed")
            baseline = stage("baseline", 5, 300)
            report["t04_client_pass"] = baseline["slots"] == 1500 and accepted(baseline)
            require(report["t04_client_pass"], "T04 acceptance threshold missed")
            require(accepted(stage("calibration", 8, 60)), "Stop before comparison")
            fixed = stage("fixed", 11, 720)
            require(
                accepted(fixed)
                and fixed["goodput_rps"] > 10
                and all(stable(x, 2) for x in w.events),
                "Fixed control unstable",
            )
            r.say("Clearing recent high-traffic periods before activating the policy.")
            stage("settle", 1, 300)
            require(
                r.plan(s) >= 1 and all(stable(x, 2) for x in w.events),
                "Review readiness before enabling scaling",
            )
            r.say("Activating only the reviewed target-tracking condition.")
            enable(w, cf, acct, res)
            get.cookie = login(get.talk, password)
            require(
                stage("adaptive_warmup", 5, 10)["success"] == 50,
                "Adaptive warm-up failed",
            )
            require(
                all(stable(x, 2) for x in w.events), "Adaptive start not comparable"
            )
            adaptive = stage("adaptive", 11, 720)
            report["three_healthy_during_load"] = any(
                stable(x, 3) and x["utc"] >= adaptive["started_utc"] for x in w.events
            )
            r.remember(s, cf, state["compute"], state)

            def returned():
                rows = [x for x in w.events if x["utc"] > adaptive["ended_utc"]]
                return (
                    any(stable(x, 3) for x in w.events)
                    and len(rows) >= 6
                    and all(stable(x, 2) for x in rows[-6:])
                )

            for i in range(2):
                get.cookie = login(get.talk, password)
                stage("low" + str(i + 1), 1, 900, returned)
                if returned() or not any(x["desired"] == 3 for x in w.events):
                    break
            report["sustained_return_to_two_observed"] = returned()
            report["capacity_sequence_observed"] = (
                report["three_healthy_during_load"] and returned()
            )
            r.say("Exporting capacity, activity, alarms and metric history.")
    finally:
        get.close()
        w.close()
        evidence(w, res, report)
