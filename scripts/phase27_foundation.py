#!/usr/bin/env python3
"""Week 11 zero-direct-charge proof. Only a reviewed disposable stack + public ACM request."""
import argparse, datetime as dt, hashlib, json, os, pathlib, re, subprocess, sys, time, uuid
ROOT=pathlib.Path(__file__).resolve().parents[1]
REGION='ap-southeast-2'; PROFILE='cloudvault-personal'; EXPECTED_SUFFIX='9902'
HOST='app.mycloudvault.tech'
TEMPLATE=ROOT/'infrastructure'/'foundation-proof.json'
DIGEST='283ceb4a1853d8ab3e913b9bd898afbed802c9ae99c6e823f559252bda4f5271'
TYPES={'AWS::EC2::VPC','AWS::EC2::InternetGateway','AWS::EC2::VPCGatewayAttachment','AWS::EC2::RouteTable','AWS::EC2::Route','AWS::EC2::Subnet','AWS::EC2::SubnetRouteTableAssociation','AWS::EC2::VPCEndpoint','AWS::EC2::SecurityGroup','AWS::EC2::SecurityGroupIngress','AWS::IAM::Role','AWS::IAM::InstanceProfile'}
READ={('sts','get-caller-identity'),('freetier','get-account-plan-state'),('ec2','describe-availability-zones'),('ec2','describe-vpc-endpoint-services'),('ec2','describe-subnets'),('ec2','describe-vpc-endpoints'),('ec2','describe-security-groups'),('ec2','describe-route-tables'),('cloudformation','validate-template'),('cloudformation','describe-stacks'),('cloudformation','list-stack-resources'),('cloudformation','describe-stack-events'),('iam','get-role'),('iam','get-instance-profile'),('iam','get-role-policy'),('acm','list-certificates'),('acm','describe-certificate')}
class AwsError(Exception):
    pass

def emit(status,label,detail=''):
    print(f'[{status}] {label}'+(f' | {detail}' if detail else ''),flush=True)

def template_check():
    raw=TEMPLATE.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=DIGEST: raise ValueError('Reviewed template digest mismatch')
    d=json.loads(raw)
    if d.get('Transform') or any(r['Type'] not in TYPES for r in d['Resources'].values()): raise ValueError('Unexpected resource type')
    if any(r.get('DeletionPolicy') or r.get('UpdateReplacePolicy') for r in d['Resources'].values()): raise ValueError('Retention is forbidden in disposable proof')
    for r in d['Resources'].values():
        if r['Type']=='AWS::EC2::VPCEndpoint' and r['Properties'].get('VpcEndpointType')!='Gateway': raise ValueError('Only gateway endpoints allowed')
    return d

class AWS:
    def __init__(self): self.approved=False; self.owned_stack=None; self.stack_name=None
    def call(self,*args):
        op=tuple(args[:2]); args=list(args)
        def val(k): return args[args.index(k)+1] if k in args else None
        if op not in READ:
            if not self.approved: raise ValueError('Mutation not authorised')
            if op==('cloudformation','create-stack'):
                template_check()
                if val('--stack-name')!=self.stack_name or val('--template-body')!='file://infrastructure/foundation-proof.json' or '--disable-rollback' in args: raise ValueError('Unexpected stack creation')
            elif op==('cloudformation','delete-stack'):
                if not self.owned_stack or val('--stack-name')!=self.owned_stack: raise ValueError('Refusing deletion of unowned stack')
            elif op==('acm','request-certificate'):
                if val('--domain-name')!=HOST or val('--validation-method')!='DNS' or val('--options')!='Export=DISABLED,CertificateTransparencyLoggingPreference=ENABLED': raise ValueError('Unexpected certificate request')
            else: raise ValueError('Mutation not allowed: '+str(op))
        cmd=['aws','--profile',PROFILE,'--region',REGION,'--no-cli-pager','--no-cli-auto-prompt','--cli-connect-timeout','10','--cli-read-timeout','30','--output','json',*args]
        env=dict(os.environ,AWS_PAGER='',AWS_CLI_AUTO_PROMPT='off',PYTHONUTF8='1')
        try: p=subprocess.run(cmd,cwd=ROOT,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=90)
        except subprocess.TimeoutExpired: raise AwsError('Timeout') from None
        except OSError: raise AwsError('CLIUnavailable') from None
        if p.returncode:
            m=re.search(r'An error occurred \(([A-Za-z0-9._-]+)\)',p.stderr)
            code=m.group(1) if m else 'CLIError'
            if code=='ValidationError' and 'does not exist' in p.stderr.lower(): code='StackNotFound'
            raise AwsError(code)
        return json.loads(p.stdout or '{}')

def preflight(a):
    account=str(a.call('sts','get-caller-identity').get('Account',''))
    if not re.fullmatch(r'\d{12}',account) or not account.endswith(EXPECTED_SUFFIX): raise ValueError('Unexpected account; no writes')
    plan=a.call('freetier','get-account-plan-state')
    if plan.get('accountPlanType')!='FREE' or plan.get('accountPlanStatus')!='ACTIVE': raise ValueError('Active Free Plan required')
    credits=float(plan.get('accountPlanRemainingCredits',{}).get('amount',0))
    if credits<10: raise ValueError('Credit reserve below USD 10')
    emit('PASS','Account and plan guard',f'expected suffix; FREE / ACTIVE; credits USD {credits:.2f}')
    return account

def describe(a,name):
    try:return a.call('cloudformation','describe-stacks','--stack-name',name)['Stacks'][0]
    except AwsError as e:
        if str(e)=='StackNotFound':return None
        raise

def wait_for(a,name,goal,seconds=540):
    end=time.monotonic()+seconds; previous=None
    while time.monotonic()<end:
        d=describe(a,name)
        if d is None:
            if goal=='DELETE_COMPLETE': return goal
            time.sleep(8); continue
        s=d['StackStatus']
        if s!=previous: emit('INFO','Stack status',s);previous=s
        if s==goal:return s
        if s.endswith('_FAILED') or (goal=='CREATE_COMPLETE' and ('ROLLBACK' in s or s=='DELETE_COMPLETE')):return s
        time.sleep(10)
    return 'TIMEOUT'

def validate_resources(a,stack):
    resources=a.call('cloudformation','list-stack-resources','--stack-name',stack)['StackResourceSummaries']
    expected=template_check()['Resources']
    if {x['LogicalResourceId']:x['ResourceType'] for x in resources}!={k:v['Type'] for k,v in expected.items()} or any(x['ResourceStatus']!='CREATE_COMPLETE' for x in resources): raise ValueError('Resource status mismatch')
    for x in sorted(resources,key=lambda x:x['LogicalResourceId']):
        emit('CREATED',x['LogicalResourceId'],x['ResourceType']+' | '+x['ResourceStatus'])
    outputs={x['OutputKey']:x['OutputValue'] for x in describe(a,stack)['Outputs']}
    role=a.call('iam','get-role','--role-name',outputs['RoleName'])['Role']
    profile=a.call('iam','get-instance-profile','--instance-profile-name',outputs['ProfileName'])['InstanceProfile']
    policy=a.call('iam','get-role-policy','--role-name',outputs['RoleName'],'--policy-name','cloudvault-runtime')['PolicyDocument']
    trust=role['AssumeRolePolicyDocument']['Statement']
    assert any(s.get('Principal',{}).get('Service')=='ec2.amazonaws.com' and s.get('Action')=='sts:AssumeRole' for s in trust), 'EC2 trust mismatch'
    assert any(x['RoleName']==role['RoleName'] for x in profile['Roles']), 'Profile attachment mismatch'
    assert policy['Statement'] and all(s.get('Action')!='*' and s.get('Resource')!='*' for s in policy['Statement']), 'Unexpected unscoped policy'
    emit('PASS','Actual IAM role, inline policy and instance profile',f"{len(policy['Statement'])} statements; EC2 trust and profile membership confirmed")
    sub=a.call('ec2','describe-subnets','--subnet-ids',outputs['SubnetA'],outputs['SubnetB'])['Subnets']
    assert len(sub)==2 and len({x['AvailabilityZoneId'] for x in sub})==2 and all(x['VpcId']==outputs['VpcId'] for x in sub), 'AZ or VPC mismatch'
    emit('PASS','Two created subnets in distinct AZ IDs',', '.join(sorted(x['AvailabilityZone'] for x in sub)))
    endpoints=a.call('ec2','describe-vpc-endpoints','--vpc-endpoint-ids',outputs['S3Endpoint'],outputs['DdbEndpoint'])['VpcEndpoints']
    assert len(endpoints)==2 and all(x['VpcEndpointType']=='Gateway' and x['State']=='available' and x['RouteTableIds'] for x in endpoints), 'Gateway endpoint verification failed'
    emit('PASS','Actual S3/DynamoDB gateway endpoints','available; route table association present')
    groups=a.call('ec2','describe-security-groups','--group-ids',outputs['AppSg'],outputs['AlbSg'])['SecurityGroups']
    app=next(x for x in groups if x['GroupId']==outputs['AppSg']); alb=next(x for x in groups if x['GroupId']==outputs['AlbSg'])
    assert len(app['IpPermissions'])==1,'Unexpected application ingress'
    rule=app['IpPermissions'][0]
    assert rule['IpProtocol']=='tcp' and rule['FromPort']==rule['ToPort']==8000 and not rule.get('IpRanges') and not rule.get('Ipv6Ranges') and not rule.get('PrefixListIds') and [p['GroupId'] for p in rule.get('UserIdGroupPairs',[])]==[alb['GroupId']], 'App ingress mismatch'
    emit('PASS','Actual app security group','TCP 8000 only from ALB security group; no public or SSH ingress')
    return True

def foundation(a,account):
    name='cloudvault-w11-proof-'+uuid.uuid4().hex[:12]; a.stack_name=name
    d=template_check(); emit('PASS','Reviewed template SHA-256',DIGEST);emit('INFO','Disposable stack',name)
    zones=a.call('ec2','describe-availability-zones','--filters','Name=state,Values=available')['AvailabilityZones']
    zones=sorted([z for z in zones if z.get('ZoneType')=='availability-zone'],key=lambda z:z['ZoneId'])
    if len(zones)<2:raise ValueError('Fewer than two available AZs')
    a.call('cloudformation','validate-template','--template-body','file://infrastructure/foundation-proof.json');emit('PASS','AWS ValidateTemplate','foundation only')
    # Unique name, never update/import an existing stack.
    if describe(a,name) is not None:raise ValueError('Generated stack name collision')
    result=False; clean=False; attempted=False
    try:
        attempted=True
        response=a.call('cloudformation','create-stack','--stack-name',name,'--template-body','file://infrastructure/foundation-proof.json','--capabilities','CAPABILITY_IAM','--parameters',f'ParameterKey=DeploymentApproval,ParameterValue=REVIEWED',f'ParameterKey=AzA,ParameterValue={zones[0]["ZoneName"]}',f'ParameterKey=AzB,ParameterValue={zones[1]["ZoneName"]}',f'ParameterKey=BucketName,ParameterValue=cloudvault-{account}-sydney','--tags','Key=Project,Value=CloudVault','Key=Purpose,Value=Week11Foundation','Key=ProofRun,Value='+name,'--client-request-token',name,'--timeout-in-minutes','10')
        a.owned_stack=response['StackId']
        status=wait_for(a,a.owned_stack,'CREATE_COMPLETE')
        if status!='CREATE_COMPLETE':raise ValueError('Create outcome '+status)
        emit('PASS','Real CloudFormation stack creation','CREATE_COMPLETE')
        result=validate_resources(a,a.owned_stack)
    except (Exception,KeyboardInterrupt) as e:
        emit('FAIL','Foundation creation/verification',str(e) if isinstance(e,(AwsError,ValueError,AssertionError)) else type(e).__name__)
    finally:
        if attempted:
            try:
                # Recover an ambiguous create response only if tag exactly identifies this run.
                if not a.owned_stack:
                    found=describe(a,name)
                    if found:
                        tags={x['Key']:x['Value'] for x in found.get('Tags',[])}
                        if tags.get('ProofRun')!=name:raise ValueError('Ownership tag mismatch; no deletion')
                        a.owned_stack=found['StackId']
                    else:
                        emit('UNKNOWN','No stack visible after create attempt','Check named stack in CloudFormation console for delayed creation')
                if a.owned_stack:
                    try:
                        events=a.call('cloudformation','describe-stack-events','--stack-name',a.owned_stack)['StackEvents']
                        for ev in events:
                            if ev['ResourceStatus'].endswith('FAILED'):emit('FAIL',ev['LogicalResourceId'],ev['ResourceStatus']+' (reason suppressed; inspect console)')
                    except Exception:pass
                    a.call('cloudformation','delete-stack','--stack-name',a.owned_stack)
                    clean=wait_for(a,a.owned_stack,'DELETE_COMPLETE')=='DELETE_COMPLETE'
                    emit('PASS' if clean else 'FAIL','Disposable stack cleanup','DELETE_COMPLETE' if clean else 'Cleanup not confirmed; inspect named stack '+name)
            except (Exception,KeyboardInterrupt) as e:emit('FAIL','Cleanup not confirmed',name+' | '+type(e).__name__)
    return result and clean

def certificate(a):
    matches=[x for x in a.call('acm','list-certificates')['CertificateSummaryList'] if x.get('DomainName')==HOST]
    usable=[]
    for x in matches:
        c=a.call('acm','describe-certificate','--certificate-arn',x['CertificateArn'])['Certificate']
        if c.get('Type')=='AMAZON_ISSUED' and c.get('Options',{}).get('Export')=='DISABLED' and c.get('Status') in ('PENDING_VALIDATION','ISSUED') and any(v.get('ValidationMethod')=='DNS' for v in c.get('DomainValidationOptions',[])):usable.append(c)
    if matches and len(usable)!=1:raise ValueError('Existing certificate candidates ambiguous/incompatible; no new request')
    if usable:arn=usable[0]['CertificateArn'];emit('INFO','Reusing existing compatible ACM certificate',HOST)
    else:
        arn=a.call('acm','request-certificate','--domain-name',HOST,'--validation-method','DNS','--options','Export=DISABLED,CertificateTransparencyLoggingPreference=ENABLED','--idempotency-token','cloudvaultw11tls','--tags','Key=Project,Value=CloudVault','Key=Purpose,Value=Week11TLS')['CertificateArn']
        emit('CREATED','ACM public certificate requested',HOST+' | non-exportable; retain for later use')
    for _ in range(12):
        c=a.call('acm','describe-certificate','--certificate-arn',arn)['Certificate']; status=c['Status']
        records=[x['ResourceRecord'] for x in c.get('DomainValidationOptions',[]) if x.get('ResourceRecord')]
        if records or status=='ISSUED':break
        time.sleep(5)
    emit('PASS' if status=='ISSUED' else 'PENDING','Certificate status',status)
    for r in records:
        print('DNS record type: '+r['Type']+'\nDNS record name: '+r['Name']+'\nDNS record value: '+r['Value'],flush=True)
    if not records and status!='ISSUED':emit('PENDING','DNS record not ready','Open ACM Sydney later; do not request a second certificate')
    return status in ('ISSUED','PENDING_VALIDATION')

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--execute-zero-cost-proof',action='store_true');ap.add_argument('--request-certificate',action='store_true');args=ap.parse_args()
    print('CloudVault Week 11 foundation | '+dt.datetime.now(dt.timezone.utc).isoformat(),flush=True)
    try:
        template_check(); a=AWS(); account=preflight(a)
        if not args.execute_zero_cost_proof:emit('STOP','No write approval flag; no resources created');return 0
        a.approved=True
        ok=foundation(a,account)
        if args.request_certificate and ok:
            preflight(a);ok=certificate(a) and ok
        emit('PASS' if ok else 'FAIL','Week 11 run finished','No billable resource types provisioned by this script; certificate may remain pending. No real EC2 role pass or application integration tested.')
        return 0 if ok else 2
    except (Exception,KeyboardInterrupt) as e:emit('STOP','Run interrupted or failed',str(e) if isinstance(e,(AwsError,ValueError,AssertionError)) else type(e).__name__);return 2
if __name__=='__main__':sys.exit(main())
