"""Add one stack-owned, non-secret signal. Original release and templates stay intact."""

import json
from pathlib import Path


def build(base):
    data = json.loads(base)
    res = data["Resources"]
    res["TrialSignal"] = {
        "Type": "AWS::SSM::Parameter",
        "Properties": {
            "Name": {"Fn::Sub": "/cloudvault/resilience/${AWS::StackName}"},
            "Type": "String",
            "Tier": "Standard",
            "Value": "idle",
        },
    }
    statements = res["RuntimeRole"]["Properties"]["Policies"][0]["PolicyDocument"][
        "Statement"
    ]
    statements.append(
        {
            "Effect": "Allow",
            "Action": "ssm:GetParameter",
            "Resource": {
                "Fn::Sub": "arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:parameter${TrialSignal}"
            },
        }
    )
    ud = res["LaunchTemplate"]["Properties"]["LaunchTemplateData"]["UserData"][
        "Fn::Base64"
    ]
    helper = Path(__file__).with_name("probe.py").read_text(encoding="utf-8")
    if "${" in helper or len(helper) > 10500:
        raise ValueError("Unexpected helper")
    ud["Fn::Sub"] += (
        """cat > /opt/cloudvault/trial_probe.py <<'PYPROBE'
"""
        + helper
        + """
PYPROBE
chmod 0600 /opt/cloudvault/trial_probe.py
systemd-run --unit=cv-trial --working-directory=/opt/cloudvault --setenv=AWS_EC2_METADATA_V1_DISABLED=true /opt/cloudvault/.venv/bin/python /opt/cloudvault/trial_probe.py '${TrialSignal}'
"""
    )
    return json.dumps(data, separators=(",", ":"), ensure_ascii=True)
