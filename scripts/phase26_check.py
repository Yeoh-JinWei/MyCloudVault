#!/usr/bin/env python3
"""Read-only AWS probes + EC2 DryRun. No stack, IAM resource, DNS or certificate is created."""
import argparse, datetime as dt, json, os, pathlib, re, shutil, subprocess, sys
from decimal import Decimal
ROOT = pathlib.Path(__file__).resolve().parents[1]
PROFILE = 'cloudvault-personal'
REGION = 'ap-southeast-2'
EXPECTED_SUFFIX = '9902'

class AwsError(Exception):
    def __init__(self, code): self.code = code; super().__init__(code)

def aws(*args, region=REGION):
    # Defense in depth: only explicitly permitted operations, plus mandatory EC2 dry-run.
    allowed = {('sts','get-caller-identity'), ('freetier','get-account-plan-state'),
        ('ec2','describe-vpc-endpoint-services'), ('ec2','describe-instance-type-offerings'),
        ('ec2','describe-instances'), ('ec2','describe-availability-zones'),
        ('ec2','describe-vpcs'), ('cloudformation','validate-template'),
        ('iam','get-role'), ('iam','simulate-principal-policy'),
        ('acm','list-certificates'), ('route53','list-hosted-zones'),
        ('pricing','get-products'), ('service-quotas','get-service-quota')}
    if tuple(args[:2]) not in allowed and not (tuple(args[:2]) == ('ec2','create-vpc') and '--dry-run' in args):
        raise ValueError('Operation not allowed by read-only guard')
    env = dict(os.environ, AWS_PAGER='', AWS_CLI_AUTO_PROMPT='off', PYTHONUTF8='1')
    command = ['aws','--profile',PROFILE,'--region',region,'--no-cli-pager','--no-cli-auto-prompt',
               '--cli-connect-timeout','10','--cli-read-timeout','30','--output','json',*args]
    try:
        p = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=100)
    except subprocess.TimeoutExpired: raise AwsError('Timeout') from None
    except OSError: raise AwsError('CLIUnavailable') from None
    if p.returncode:
        m = re.search(r'An error occurred \(([A-Za-z0-9._-]+)\)', p.stderr)
        raise AwsError(m.group(1) if m else 'CLIError')
    try: return json.loads(p.stdout or '{}')
    except json.JSONDecodeError: raise AwsError('InvalidJSON') from None

def emit(status, label, detail=''):
    print(f'[{status}] {label}' + (f' | {detail}' if detail else ''), flush=True)

def probe(label, fn):
    try: return fn()
    except AwsError as exc: emit('UNKNOWN',label,exc.code); return None

def dry_run():
    try: aws('ec2','create-vpc','--cidr-block','10.42.0.0/16','--dry-run')
    except AwsError as exc:
        if exc.code == 'DryRunOperation': emit('PASS','EC2 CreateVpc authorization dry-run','no VPC created')
        elif exc.code in {'UnauthorizedOperation','AccessDenied','AccessDeniedException'}: emit('DENIED','EC2 CreateVpc authorization dry-run',exc.code)
        else: emit('UNKNOWN','EC2 CreateVpc authorization dry-run',exc.code)
    else: emit('UNKNOWN','EC2 dry-run','unexpected response; inspect account locally')

def simulate(principal, label, actions, resources, contexts=()):
    # Exact future role/profile names are simulated; they do not have to exist.
    context = [{'ContextKeyName':'aws:RequestedRegion','ContextKeyValues':[REGION],'ContextKeyType':'string'},*contexts]
    result = probe(label,lambda: aws('iam','simulate-principal-policy','--policy-source-arn',principal,
                      '--action-names',*actions,'--resource-arns',*resources,'--context-entries',json.dumps(context)))
    if result is None: return
    for row in result.get('EvaluationResults',[]):
        action = row.get('EvalActionName','unknown'); decision = row.get('EvalDecision','unknown')
        missing = len(row.get('MissingContextValues',[]))
        emit('SIMULATED',f'{label}: {action}',f'{decision}; missing context keys={missing}')
    if not result.get('EvaluationResults'): emit('UNKNOWN',label,'no evaluation rows')

def price_lookup(name, service, filters, expected, unit_multiplier=1):
    # The pricing endpoint is in Virginia; regionCode filters products to Sydney.
    f = [{'Type':'TERM_MATCH','Field':k,'Value':v} for k,v in {'regionCode':REGION,**filters}.items()]
    data = probe('Price List '+name,lambda: aws('pricing','get-products','--service-code',service,
                                                '--filters',json.dumps(f),'--max-items','100',region='us-east-1'))
    if data is None: return
    values = set(); dates=set(); skus=set()
    for item in data.get('PriceList',[]):
        item = json.loads(item) if isinstance(item,str) else item
        for term in item.get('terms',{}).get('OnDemand',{}).values():
            for d in term.get('priceDimensions',{}).values():
                rate = Decimal(d.get('pricePerUnit',{}).get('USD','0'))
                if rate > 0 and d.get('beginRange','0') == '0':
                    values.add((rate*Decimal(unit_multiplier), d.get('unit','?')))
                    dates.add(item.get('publicationDate','unknown')); skus.add(item.get('product',{}).get('sku','unknown'))
    if data.get('NextToken') or len(values)!=1:
        emit('UNKNOWN','Price List '+name,'ambiguous/no positive first-tier rate or truncated query; do not substitute'); return
    (rate,unit), = values
    match = abs(rate-Decimal(str(expected))) <= Decimal('0.00000001')
    emit('MATCH' if match else 'DIFF','Price List '+name,f'USD {rate.normalize():f} per {unit_multiplier} {unit}; model {expected}; SKU(s) {",".join(sorted(skus)[:4])}; publication {",".join(sorted(dates))}')

def main():
    print('CloudVault Phase 2.6 | '+dt.datetime.now(dt.timezone.utc).isoformat(),flush=True)
    print('Scope: read-only APIs and CreateVpc --dry-run. No resource provisioning. Simulation is advisory.',flush=True)
    if not shutil.which('aws'): emit('STOP','AWS CLI unavailable'); return 2
    identity = probe('AWS identity',lambda: aws('sts','get-caller-identity'))
    if not identity or not str(identity.get('Account','')).endswith(EXPECTED_SUFFIX):
        emit('STOP','Wrong or unavailable AWS identity'); return 2
    account=identity['Account']; emit('PASS','Expected personal account suffix matched','full ID suppressed')
    plan=probe('Free Plan',lambda: aws('freetier','get-account-plan-state'))
    if not plan or plan.get('accountPlanType')!='FREE' or plan.get('accountPlanStatus')!='ACTIVE':
        emit('STOP','Free Plan not confirmed active'); return 2
    emit('PASS','FREE / ACTIVE',f"credits USD {plan.get('accountPlanRemainingCredits',{}).get('amount','unknown')}; expiry {plan.get('accountPlanExpirationDate','unknown')}")
    for filename in ('data.json','compute.json'):
        path=ROOT/'infrastructure'/filename
        if not path.is_file(): emit('FAIL','Missing template '+filename); continue
        result=probe('CloudFormation syntax '+filename,lambda:aws('cloudformation','validate-template','--template-body','file://infrastructure/'+filename))
        if result is not None: emit('PASS','CloudFormation syntax '+filename,'capabilities '+','.join(result.get('Capabilities',[]))+'; no stack created')
    dry_run()
    endpoints=probe('Gateway endpoint service discovery',lambda:aws('ec2','describe-vpc-endpoint-services'))
    if endpoints is not None:
        services=set(endpoints.get('ServiceNames',[])); needed={f'com.amazonaws.{REGION}.s3',f'com.amazonaws.{REGION}.dynamodb'}
        emit('PASS' if needed<=services else 'UNKNOWN','S3 and DynamoDB endpoint offerings','not proof of creation permission')
    offerings=probe('t3.micro AZ offerings',lambda:aws('ec2','describe-instance-type-offerings','--location-type','availability-zone','--filters','Name=instance-type,Values=t3.micro'))
    if offerings is not None: emit('INFO','t3.micro AZ offering count',str(len(offerings.get('InstanceTypeOfferings',[]))))
    active=probe('Regional pending/running EC2 inventory',lambda:aws('ec2','describe-instances','--filters','Name=instance-state-name,Values=pending,running'))
    if active is not None: emit('INFO','Regional pending/running instances',str(sum(len(r.get('Instances',[])) for r in active.get('Reservations',[])))+'; inspect vCPU use before deployment')
    certs=probe('ACM inventory',lambda:aws('acm','list-certificates'))
    if certs is not None: emit('INFO','ACM certificate summaries',str(len(certs.get('CertificateSummaryList',[])))+'; no domain/control proof')
    zones=probe('Route 53 hosted zones',lambda:aws('route53','list-hosted-zones',region='us-east-1'))
    if zones is not None: emit('INFO','Public hosted zones',str(sum(not z.get('Config',{}).get('PrivateZone',False) for z in zones.get('HostedZones',[])))+'; hosted zone alone does not prove domain ownership')
    rolematch=re.search(r':assumed-role/([^/]+)/',identity.get('Arn',''))
    if rolematch:
        caller=probe('Current IAM role inspection',lambda:aws('iam','get-role','--role-name',rolematch.group(1)))
        if caller and caller.get('Role',{}).get('Arn'):
            principal=caller['Role']['Arn']; base=f'arn:aws:iam::{account}:'
            role=base+'role/cloudvault-runtime'; ip=base+'instance-profile/cloudvault-runtime'
            simulate(principal,'Runtime role',['iam:CreateRole','iam:PutRolePolicy','iam:TagRole','iam:DeleteRolePolicy','iam:DeleteRole'],[role])
            simulate(principal,'Instance profile',['iam:CreateInstanceProfile','iam:AddRoleToInstanceProfile','iam:RemoveRoleFromInstanceProfile','iam:DeleteInstanceProfile'],[ip])
            simulate(principal,'PassRole to EC2',['iam:PassRole'],[role],[{'ContextKeyName':'iam:PassedToService','ContextKeyValues':['ec2.amazonaws.com'],'ContextKeyType':'string'}])
            simulate(principal,'CloudFormation stack',['cloudformation:CreateStack','cloudformation:CreateChangeSet','cloudformation:ExecuteChangeSet','cloudformation:DeleteStack'],[f'arn:aws:cloudformation:{REGION}:{account}:stack/cloudvault-feasibility/*'])
            simulate(principal,'ALB/ASG/endpoint create screening',['elasticloadbalancing:CreateLoadBalancer','elasticloadbalancing:CreateTargetGroup','autoscaling:CreateAutoScalingGroup','ec2:CreateVpcEndpoint'],['*'])
            simulate(principal,'Data/secret create screening',['s3:CreateBucket','dynamodb:CreateTable','ssm:PutParameter','acm:RequestCertificate'],['*'])
        else: emit('UNKNOWN','IAM simulations','caller role ARN unavailable; no guess')
    else: emit('UNKNOWN','IAM simulations','caller is not an assumed role')
    # Query official price catalog, not the customer's bill or calculator quote.
    for row in [
        ('EC2 t3.micro','AmazonEC2',{'instanceType':'t3.micro','operatingSystem':'Linux','tenancy':'Shared','preInstalledSw':'NA','capacitystatus':'Used','operation':'RunInstances'},.0132,1),
        ('gp3 storage','AmazonEC2',{'usagetype':'APS2-EBS:VolumeUsage.gp3'},.096,1),
        ('ALB hours','AWSELB',{'usagetype':'APS2-LoadBalancerUsage','operation':'LoadBalancing:Application'},.0252,1),
        ('ALB LCU','AWSELB',{'usagetype':'APS2-LCUUsage','operation':'LoadBalancing:Application'},.008,1),
        ('S3 Standard storage','AmazonS3',{'usagetype':'APS2-TimedStorage-ByteHrs'},.025,1),
        ('S3 Tier1 requests','AmazonS3',{'usagetype':'APS2-Requests-Tier1'},.0055,1000),
        ('S3 Tier2 requests','AmazonS3',{'usagetype':'APS2-Requests-Tier2'},.00044,1000),
        ('DynamoDB storage','AmazonDynamoDB',{'usagetype':'APS2-TimedStorage-ByteHrs'},.285,1),
        ('DynamoDB WRU','AmazonDynamoDB',{'usagetype':'APS2-WriteRequestUnits'},.71,1000000),
        ('DynamoDB RRU','AmazonDynamoDB',{'usagetype':'APS2-ReadRequestUnits'},.1425,1000000),
    ]: price_lookup(*row)
    print('END: No live creation or role passing executed. UNKNOWN/DIFF/denials require review; simulations do not establish session/SCP/resource conditions or successful deployment. TLS, lecturer approval and actual writes remain gated.',flush=True)
    return 0

if __name__=='__main__': sys.exit(main())
