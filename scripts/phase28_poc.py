#!/usr/bin/env python3
"""Week 11 disposable PoC. Real AWS operations only with explicit approval; no paid upgrades.
Local watchdog and elapsed-time guard are not a hard cloud spending cap.
"""
import argparse, collections, concurrent.futures, csv, datetime as dt, hashlib, http.client, ipaddress, json, os, pathlib, re, signal, socket, ssl, subprocess, sys, tarfile, time, urllib.request, uuid
ROOT=pathlib.Path(__file__).resolve().parents[1]
PROFILE='cloudvault-personal'; REGION='ap-southeast-2'; HOST='app.mycloudvault.tech'
ACCOUNT_HASH='bda281dd843f22d4bbd1ed5f22b0d6c988fd446779d467301728f2369fac1e71'
DIGESTS={'poc-compute.json': '66f80262834025bfea0efa8561cd07cdf733fcb90551e2bb3e7f67fbda63314e', 'poc-data.json': '94db8747cf76ad2213177415aa8610fa1d1a8dec60a2d0da95639c2e8b1aa8f1'}
SOURCE_DIGESTS={'app.py': 'c727b2a9e0efe3f43a7bdf08c5dfbe76142b3e93f954882a9aed46c01a510ac1', 'probe.py': 'c3e4576ea608f79ebe6bf826a52a5c910b750edc3be095b4ed85c70d6dbf6f06', 'install.sh': '715e15a55f8ecff199b46d12ff60e4d6084bdc329a9412bda01f3f65f14b9e9e', 'requirements.txt': 'd208915981ce5c668d6df21cc103105d8f55d03eaab3884286ad4b230c2ba8c7'}
STATE=ROOT/'evidence'/'phase28-run.json'; REPORT=ROOT/'evidence'/'phase28-results.json'; WATCH=ROOT/'evidence'/'phase28-watchdog.txt'; SAMPLES=ROOT/'evidence'/'phase28-requests.csv'
LIMIT=40*60; WATCH_AFTER=50*60
READ={'sts get-caller-identity','freetier get-account-plan-state','service-quotas get-service-quota','acm list-certificates','acm describe-certificate','ec2 describe-instances','ec2 describe-images','ec2 describe-instance-type-offerings','ec2 describe-volumes','ec2 describe-network-interfaces','ec2 describe-addresses','ec2 describe-vpcs','ssm get-parameter','iam get-instance-profile','cloudformation validate-template','cloudformation describe-stacks','cloudformation list-stack-resources','cloudformation describe-stack-events','cloudformation list-stacks','elbv2 describe-load-balancers','elbv2 describe-target-health','autoscaling describe-auto-scaling-groups','autoscaling describe-scaling-activities','autoscaling describe-policies','cloudwatch get-metric-statistics','s3api list-object-versions','s3api get-bucket-tagging','s3api list-multipart-uploads','s3api list-buckets','dynamodb describe-table'}
MUTATE={'cloudformation create-stack','cloudformation delete-stack','s3api put-object','s3api delete-object','s3api abort-multipart-upload','dynamodb put-item','ec2 terminate-instances'}
class AwsError(RuntimeError):pass

def log(s): print(s,flush=True)
def utc(): return dt.datetime.now(dt.timezone.utc).isoformat()
def atomic(p,x):
    t=p.with_name(p.name+'.tmp'); t.write_text(json.dumps(x,indent=2)+'\n',encoding='utf-8'); t.replace(p)
def safe_reason(s):
    s=re.sub(r'arn:[^\s,;]+','[ARN]',str(s));return re.sub(r'\b\d{12}\b','[ACCOUNT]',s)[:500]
def validate_templates():
    for n,h in DIGESTS.items():
        b=(ROOT/'infrastructure'/n).read_bytes()
        if hashlib.sha256(b).hexdigest()!=h:raise ValueError('Reviewed template digest mismatch: '+n)
        d=json.loads(b)
        if d.get('Transform') or any(x.get('DeletionPolicy') or x.get('UpdateReplacePolicy') for x in d['Resources'].values()):raise ValueError('Unexpected transform/retention')
    return True

def aws(service,op,*args,write=False):
    action=service+' '+op
    if action not in READ and not (write and action in MUTATE): raise ValueError('Unapproved operation '+action)
    p=subprocess.run(['aws','--profile',PROFILE,'--region',REGION,'--no-cli-pager','--no-cli-auto-prompt','--cli-connect-timeout','8','--cli-read-timeout','20','--output','json',service,op,*map(str,args)],cwd=ROOT,env=dict(os.environ,AWS_PAGER='',AWS_CLI_AUTO_PROMPT='off',AWS_MAX_ATTEMPTS='2',PYTHONUTF8='1'),capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=65)
    if p.returncode:
        m=re.search(r'An error occurred \(([\w.-]+)\)',p.stderr);code=m.group(1) if m else 'CLIError'
        if code=='ValidationError' and 'does not exist' in p.stderr.lower():code='StackNotFound'
        raise AwsError(action+': '+code+' '+safe_reason(p.stderr.splitlines()[-1] if p.stderr.splitlines() else ''))
    return json.loads(p.stdout or '{}')
def identity():
    a=str(aws('sts','get-caller-identity')['Account'])
    if hashlib.sha256(a.encode()).hexdigest()!=ACCOUNT_HASH:raise ValueError('Wrong account; refusing all writes')
    return a
def guard():
    identity(); p=aws('freetier','get-account-plan-state')
    if (p.get('accountPlanType'),p.get('accountPlanStatus'))!=('FREE','ACTIVE'):raise ValueError('Active Free Plan required')
    c=float(p['accountPlanRemainingCredits']['amount'])
    if c<10:raise ValueError('Credit reserve below $10')
    log(f'[PASS] Exact account hash and FREE/ACTIVE guard; credits {c:.6f} USD');return c

def stack(name):
    try:return aws('cloudformation','describe-stacks','--stack-name',name)['Stacks'][0]
    except AwsError as e:
        if 'StackNotFound' in str(e):return None
        raise

def validate_state(m):
    r=m['run']
    if not re.fullmatch('[a-f0-9]{12}',r) or m['bucket']!='cloudvault-w11-'+r or m['data']!='cloudvault-w11-'+r+'-data' or m['compute']!='cloudvault-w11-'+r+'-compute':raise ValueError('Invalid run manifest')
    return m

def owned(name,m):
    if name not in (m['data'],m['compute']):raise ValueError('Unexpected stack')
    d=stack(name)
    if d and d['StackStatus']!='DELETE_COMPLETE':
        tags={t['Key']:t['Value'] for t in d.get('Tags',[])}
        if tags.get('CloudVaultProofRun')!=m['run'] or tags.get('Project')!='CloudVault-Week11-PoC':raise ValueError('Refusing unowned stack')
    return d

def wait_create(name,m,end):
    prev=None
    while time.monotonic()<end:
        d=owned(name,m)
        if d:
            s=d['StackStatus']
            if s!=prev:log(f'[INFO] {name.split("-")[-1]}: {s}');prev=s
            if s=='CREATE_COMPLETE':return {x['OutputKey']:x['OutputValue'] for x in d['Outputs']}
            if 'ROLLBACK' in s or s.endswith('FAILED') or s.startswith('DELETE'):
                try:
                    for e in aws('cloudformation','describe-stack-events','--stack-name',name)['StackEvents'][:40]:
                        if e['ResourceStatus'].endswith('FAILED'):log('[FAIL] '+e['LogicalResourceId']+' '+safe_reason(e.get('ResourceStatusReason','')))
                except Exception:pass
                raise RuntimeError('Stack failed: '+s)
        time.sleep(8)
    raise TimeoutError('Creation deadline exceeded')
def create(name,file,params,m,end,minutes):
    validate_templates();guard()
    if stack(name):raise ValueError('Stack name already exists')
    args=['--stack-name',name,'--template-body','file://infrastructure/'+file,'--parameters',json.dumps([{'ParameterKey':k,'ParameterValue':str(v)} for k,v in params.items()]),'--tags',f'Key=CloudVaultProofRun,Value={m["run"]}','Key=Project,Value=CloudVault-Week11-PoC','--timeout-in-minutes',str(minutes),'--on-failure','ROLLBACK','--client-request-token',m['run']+'-'+file.replace('.json','')]
    if file=='poc-compute.json':args+=['--capabilities','CAPABILITY_IAM']
    m.setdefault('attempted',[]).append(name);atomic(STATE,m)
    aws('cloudformation','create-stack',*args,write=True)
    return wait_create(name,m,end)
def delete_stack(name,m,seconds=600):
    d=owned(name,m)
    # A create API response may be lost; allow eventual visibility before declaring absence.
    if not d and name in m.get('attempted',[]):
        for _ in range(4):
            time.sleep(8);d=owned(name,m)
            if d:break
    if not d or d['StackStatus']=='DELETE_COMPLETE':log('[PASS] No active stack: '+name.split('-')[-1]);return True
    sid=d['StackId'];end=time.monotonic()+seconds;requested=False
    while time.monotonic()<end:
        d=stack(sid)
        if not d or d['StackStatus']=='DELETE_COMPLETE':log('[PASS] DELETE_COMPLETE / absent: '+name.split('-')[-1]);return True
        if d['StackStatus']=='DELETE_FAILED' and requested:raise RuntimeError('DELETE_FAILED: '+name)
        if d['StackStatus']!='DELETE_IN_PROGRESS' and not requested:
            try:aws('cloudformation','delete-stack','--stack-name',sid,write=True);requested=True
            except AwsError as e:log('[WARN] Delete request: '+str(e))
        time.sleep(10)
    raise TimeoutError('Cleanup timeout: '+name)
def empty_owned_bucket(m):
    d=owned(m['data'],m)
    if not d or d['StackStatus']=='DELETE_COMPLETE':return
    # Never empty a bucket by its name alone: require CloudFormation resource ownership + run tag.
    resources=aws('cloudformation','list-stack-resources','--stack-name',d['StackId'])['StackResourceSummaries']
    if not any(x['LogicalResourceId']=='Bucket' and x.get('PhysicalResourceId')==m['bucket'] and x['ResourceStatus'] not in ('DELETE_COMPLETE','CREATE_FAILED') for x in resources):return
    b=m['bucket']; tags=aws('s3api','get-bucket-tagging','--bucket',b)['TagSet']
    if not any(x['Key']=='CloudVaultProofRun' and x['Value']==m['run'] for x in tags):raise ValueError('Bucket ownership tag missing; manual cleanup required')
    data=aws('s3api','list-object-versions','--bucket',b)
    versions=data.get('Versions',[])+data.get('DeleteMarkers',[])
    for v in versions:
        if not (v['Key'].startswith('documents/poc/') or v['Key']=='releases/poc.tar.gz'):raise ValueError('Unexpected object; refusing deletion')
    for v in versions:aws('s3api','delete-object','--bucket',b,'--key',v['Key'],'--version-id',v['VersionId'],write=True)
    for u in aws('s3api','list-multipart-uploads','--bucket',b).get('Uploads',[]):
        if not (u['Key'].startswith('documents/poc/') or u['Key']=='releases/poc.tar.gz'):raise ValueError('Unexpected multipart upload')
        aws('s3api','abort-multipart-upload','--bucket',b,'--key',u['Key'],'--upload-id',u['UploadId'],write=True)
    remaining=aws('s3api','list-object-versions','--bucket',b)
    if remaining.get('Versions') or remaining.get('DeleteMarkers'):raise RuntimeError('Bucket not empty')
    log(f'[PASS] Disposable bucket emptied; {len(versions)} versions/markers removed')
def cleanup(m):
    validate_state(m);identity() # cleanup must work even if plan status changes
    d=owned(m['compute'],m)
    if d and d['StackStatus']!='DELETE_COMPLETE':
        for x in aws('cloudformation','list-stack-resources','--stack-name',d['StackId'])['StackResourceSummaries']:
            if x.get('PhysicalResourceId') and x['ResourceStatus']!='DELETE_COMPLETE':
                if x['LogicalResourceId']=='Alb':m['alb_arn']=x['PhysicalResourceId']
                if x['LogicalResourceId']=='Asg':m['asg']=x['PhysicalResourceId']
        atomic(STATE,m)
    delete_stack(m['compute'],m)
    # Only empty after all writers have stopped.
    empty_owned_bucket(m);delete_stack(m['data'],m)
    if any(owned(n,m) and owned(n,m)['StackStatus']!='DELETE_COMPLETE' for n in (m['compute'],m['data'])):raise RuntimeError('Active stack remains')
    # Independent inventory checks by exact run tags; no sweeping or deleting unknown resources.
    filters=f'Name=tag:CloudVaultProofRun,Values={m["run"]}'
    instances=aws('ec2','describe-instances','--filters',filters,'Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down')
    if any(r['Instances'] for r in instances['Reservations']):raise RuntimeError('Tagged live instances remain')
    vols=aws('ec2','describe-volumes','--filters',filters)['Volumes']
    if vols:raise RuntimeError('Run-tagged volumes remain')
    if aws('ec2','describe-vpcs','--filters',filters)['Vpcs']:raise RuntimeError('Run-tagged VPC remains')
    if aws('ec2','describe-network-interfaces','--filters',filters)['NetworkInterfaces']:raise RuntimeError('Run-tagged ENI remains')
    if any(b['Name']==m['bucket'] for b in aws('s3api','list-buckets')['Buckets']):raise RuntimeError('Disposable S3 bucket remains')
    try:
        aws('dynamodb','describe-table','--table-name','cloudvault-w11-'+m['run']+'-documents');raise RuntimeError('Disposable DynamoDB table remains')
    except AwsError as e:
        if 'ResourceNotFoundException' not in str(e):raise
    if m.get('alb_arn'):
        try:
            aws('elbv2','describe-load-balancers','--load-balancer-arns',m['alb_arn']);raise RuntimeError('PoC load balancer remains')
        except AwsError as e:
            if 'LoadBalancerNotFound' not in str(e):raise
    if m.get('asg') and aws('autoscaling','describe-auto-scaling-groups','--auto-scaling-group-names',m['asg'])['AutoScalingGroups']:raise RuntimeError('PoC ASG remains')
    log('[PASS] Both disposable stacks absent/deleted; no run-tagged live EC2, volumes, VPC or ENIs; S3/table absent; recorded ALB/ASG absent'); m['cleaned']=True;atomic(STATE,m)

def certificate():
    cs=aws('acm','list-certificates','--certificate-statuses','ISSUED')['CertificateSummaryList']; matches=[x for x in cs if x['DomainName']==HOST]
    if len(matches)!=1:raise ValueError('Expected exactly one issued certificate')
    arn=matches[0]['CertificateArn']; c=aws('acm','describe-certificate','--certificate-arn',arn)['Certificate']
    if c['Status']!='ISSUED' or c['DomainName']!=HOST or c.get('Options',{}).get('Export')!='DISABLED':raise ValueError('Certificate guard failed')
    return arn

def public_ip():
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ip=ipaddress.ip_address(opener.open('https://checkip.amazonaws.com/',timeout=10).read().decode().strip())
    if ip.version!=4 or not ip.is_global:raise ValueError('Public IPv4 required')
    return str(ip)+'/32'
class MappedHTTPS(http.client.HTTPSConnection):
    def __init__(self,alb):
        super().__init__(HOST,443,timeout=6,context=ssl.create_default_context());self.alb=alb
    def connect(self):
        self.sock=self._context.wrap_socket(socket.create_connection((self.alb,443),self.timeout),server_hostname=HOST)
def request(alb,path='/proof'):
    start=time.monotonic();at=utc();c=MappedHTTPS(alb)
    try:
        c.connect();tls=c.sock.version(); c.request('GET',path,headers={'Connection':'close','Host':HOST});r=c.getresponse();data=r.read(8192)
        body=json.loads(data) if r.status==200 else {}
        return {'at_utc':at,'status':r.status,'ms':round((time.monotonic()-start)*1000,1),'body':body,'tls':tls}
    except Exception as e:return {'at_utc':at,'status':0,'ms':round((time.monotonic()-start)*1000,1),'error':type(e).__name__,'body':{}}
    finally:c.close()
def summarize(rows):
    times=sorted(r['ms'] for r in rows if r['status']==200);counts=collections.Counter(str(r['status']) for r in rows)
    return {'requests':len(rows),'statuses':dict(counts),'success_p95_ms':times[max(0,(95*len(times)+99)//100-1)] if times else None,'node_tokens':sorted({r['body'].get('node_token') for r in rows if r['body'].get('node_token')})}
def record_samples(stage,rows):
    new=not SAMPLES.exists()
    with SAMPLES.open('a',newline='',encoding='utf-8') as f:
        w=csv.writer(f)
        if new:w.writerow(['stage','at_utc','http_status','client_elapsed_ms','node_token','tls','error'])
        for r in rows:w.writerow([stage,r.get('at_utc',''),r['status'],r['ms'],r.get('body',{}).get('node_token',''),r.get('tls',''),r.get('error','')])

def healthy(o):
    targets=aws('elbv2','describe-target-health','--target-group-arn',o['TargetGroupArn'])['TargetHealthDescriptions']
    ids=[t['Target']['Id'] for t in targets if t['TargetHealth']['State']=='healthy']
    if not ids:return {}
    instances=aws('ec2','describe-instances','--instance-ids',*ids)['Reservations']
    return {i['InstanceId']:i['Placement']['AvailabilityZone'] for r in instances for i in r['Instances']}
def group(o):return aws('autoscaling','describe-auto-scaling-groups','--auto-scaling-group-names',o['AsgName'])['AutoScalingGroups'][0]
def valid_proof(r):return r['status']==200 and all(r['body'].get(k) is True for k in ('all_pass','s3_roundtrip','dynamodb_roundtrip','restricted_read_denied','instance_profile_credentials','shared_persistence'))
def save_result(result):atomic(REPORT,result)
def run_tests(o,m,end,result):
    alb=o['AlbDnsName'];limit=min(end,time.monotonic()+480)
    while time.monotonic()<limit:
        h=healthy(o); row=request(alb)
        if len(h)==2 and len(set(h.values()))==2 and valid_proof(row):break
        log(f'[INFO] Readiness: {len(h)} healthy; TLS/proof HTTP {row["status"]}');time.sleep(15)
    else:raise TimeoutError('Two healthy AZ targets and proof not established')
    rows=[]
    for _ in range(24):
        if time.monotonic()>=end:raise TimeoutError('Test deadline reached')
        rows.append(request(alb))
    record_samples('baseline',rows);result['baseline']=summarize(rows);result['baseline']['azs']=sorted(h.values());result['baseline']['all_proof_pass']=all(map(valid_proof,rows));result['baseline']['tls_versions']=sorted({r.get('tls','') for r in rows if r['status']==200});result['baseline']['proof_fields']={k:all(r['body'].get(k) is True for r in rows) for k in ('s3_roundtrip','dynamodb_roundtrip','restricted_read_denied','instance_profile_credentials','shared_persistence')};save_result(result)
    if not result['baseline']['all_proof_pass'] or len(result['baseline']['node_tokens'])!=2:raise RuntimeError('Baseline proof/traffic distribution incomplete')
    for res in aws('ec2','describe-instances','--instance-ids',*h)['Reservations']:
        for inst in res['Instances']:
            profile=inst.get('IamInstanceProfile',{}).get('Arn','').split('/')[-1]
            if not profile or inst['InstanceType']!='t3.micro':raise RuntimeError('Unexpected instance profile or type')
            roles=aws('iam','get-instance-profile','--instance-profile-name',profile)['InstanceProfile']['Roles']
            if not any(x['Arn']==o['RuntimeRoleArn'] for x in roles):raise RuntimeError('Runtime profile role mismatch')
    result['baseline']['runtime_profile_matches']=True;save_result(result)
    log('[PASS] Baseline TLS, two AZs, both node tokens, runtime IAM and synthetic storage: '+json.dumps(result['baseline']))
    # HTTP redirect without following it or requiring public application DNS.
    conn=http.client.HTTPConnection(alb,80,timeout=6)
    try:
        conn.request('GET','/health',headers={'Host':HOST});resp=conn.getresponse();result['redirect']={'status':resp.status,'location':resp.getheader('Location')};resp.read()
    finally:conn.close()
    if result['redirect']['status']!=301 or not str(result['redirect']['location']).startswith('https://'+HOST):raise RuntimeError('Redirect not verified')
    # Controlled instance termination, exactly one in owned ASG with healthy sibling.
    g=group(o);h=healthy(o); victim=sorted(h)[0];member=next((x for x in g['Instances'] if x['InstanceId']==victim),None)
    if len(h)!=2 or len(set(h.values()))!=2 or not member or g['DesiredCapacity']!=2:raise RuntimeError('Failover preconditions not met')
    inst=aws('ec2','describe-instances','--instance-ids',victim)['Reservations'][0]['Instances'][0]
    if not any(t['Key']=='CloudVaultProofRun' and t['Value']==m['run'] for t in inst.get('Tags',[])):raise ValueError('Refusing termination outside this run')
    before=set(h); start=time.monotonic();result['failover']={'status':'STARTED','victim_suffix':victim[-8:]};save_result(result)
    aws('ec2','terminate-instances','--instance-ids',victim,write=True);log('[INFO] Controlled termination requested for one owned instance')
    samples=[];new={};last_poll=0;deadline=min(end,start+480)
    while time.monotonic()<deadline:
        row=request(alb);samples.append(row);record_samples('failover',[row])
        if time.monotonic()-last_poll>=15:
            new=healthy(o);last_poll=time.monotonic()
            if victim not in new and len(new)==2 and len(set(new.values()))==2 and bool(set(new)-before):break
        time.sleep(4)
    result['failover'].update(summarize(samples));result['failover']['all_successful_responses_valid']=all(valid_proof(x) for x in samples if x['status']==200);result['failover']['sampled_successes']=sum(valid_proof(x) for x in samples);result['failover'].update(recovery_seconds=round(time.monotonic()-start,1),replacement_healthy=(victim not in new and len(new)==2 and len(set(new.values()))==2 and bool(set(new)-before)),azs=sorted(new.values()));save_result(result)
    log('[RESULT] Failover '+json.dumps(result['failover']))
    if not result['failover']['replacement_healthy'] or not result['failover']['sampled_successes']:raise TimeoutError('Failover recovery or successful sampled requests not verified')
    after=[request(alb) for _ in range(12) if time.monotonic()<end];record_samples('post_recovery',after);result['failover']['post_recovery']=summarize(after);result['failover']['post_recovery_proof_pass']=bool(after) and all(map(valid_proof,after));result['failover']['status']='RECOVERED' if result['failover']['post_recovery_proof_pass'] else 'PARTIAL';save_result(result)
    if not result['failover']['post_recovery_proof_pass']:raise RuntimeError('Post-recovery shared data verification failed')
    # Request-count target tracking: 60 requests/target/min. Fixed 4 requests/second max, 8 min.
    # No manual desired-capacity change. Keep scale-in disabled for isolated scale-out experiment.
    if end-time.monotonic()<180:raise TimeoutError('Not enough remaining time for scaling')
    g=group(o)
    if g['DesiredCapacity']!=2:raise RuntimeError('Unexpected capacity before scaling')
    start=time.monotonic();deadline=min(end,start+480);samples=[];scale_seen=False;last_poll=0;h={};g={}
    result['scaleout']={'status':'STARTED','target_requests_per_target_min':60,'offered_max_rps':4};save_result(result)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        while time.monotonic()<deadline:
            tick=time.monotonic();batch=list(pool.map(lambda _:request(alb,'/health'),range(4)));samples.extend(batch);record_samples('scaleout',batch)
            if time.monotonic()-last_poll>=20:
                g=group(o);h=healthy(o);last_poll=time.monotonic();scale_seen=scale_seen or g['DesiredCapacity']==3
                log(f'[INFO] Scaling desired={g["DesiredCapacity"]}; healthy={len(h)}')
                if scale_seen and len(h)==3:break
            time.sleep(max(0,1-(time.monotonic()-tick)))
    activities=aws('autoscaling','describe-scaling-activities','--auto-scaling-group-name',o['AsgName'],'--max-items','20')['Activities']
    evidence=[{'time':a.get('StartTime'),'status':a.get('StatusCode'),'cause':safe_reason(a.get('Cause',''))} for a in activities]
    # Explicit cause evidence; don't call any capacity change metric-driven without policy/alarm cause.
    policy_cause=any('alarm' in a['cause'].lower() and ('policy' in a['cause'].lower() or 'targettracking' in a['cause'].lower()) and ('from 2 to 3' in a['cause'].lower() or '2 to 3' in a['cause'].lower()) for a in evidence)
    result['scaleout'].update(summarize(samples));result['scaleout']['status']='PASS' if scale_seen and len(h)==3 and policy_cause else 'INCONCLUSIVE';result['scaleout'].update(desired_three=scale_seen,three_healthy=len(h)==3,policy_cause=policy_cause,elapsed_seconds=round(time.monotonic()-start,1),activities=evidence,scale_in_tested=False)
    save_result(result);log('[RESULT] Scale-out '+json.dumps({k:v for k,v in result['scaleout'].items() if k!='activities'}))
def collect_metrics(o,result):
    # Query after teardown to allow ingestion delay; no datapoints is not a zero measurement.
    now=dt.datetime.now(dt.timezone.utc);begin=dt.datetime.fromisoformat(result['started'])-dt.timedelta(minutes=2);result['metrics']={}
    for metric,stat,dim in [('RequestCountPerTarget','Sum',True),('HealthyHostCount','Minimum',True),('TargetResponseTime','Average',True),('HTTPCode_Target_5XX_Count','Sum',False)]:
        dimensions=[f'Name=LoadBalancer,Value={o["AlbFullName"]}']
        if dim:dimensions.append(f'Name=TargetGroup,Value={o["TargetFullName"]}')
        try:
            points=aws('cloudwatch','get-metric-statistics','--namespace','AWS/ApplicationELB','--metric-name',metric,'--dimensions',*dimensions,'--start-time',begin.isoformat(),'--end-time',now.isoformat(),'--period','60','--statistics',stat)['Datapoints'];result['metrics'][metric]=sorted(points,key=lambda x:x['Timestamp'])
        except Exception as e:result['metrics'][metric]={'unavailable':safe_reason(e)}
    save_result(result)

def watchdog(run):
    # Survives ordinary main process crash while local machine/session remains alive.
    time.sleep(WATCH_AFTER)
    if not STATE.exists():return
    m=validate_state(json.loads(STATE.read_text()));
    if m.get('cleaned') or m['run']!=run:return
    log('[WATCHDOG] Cleanup started '+utc());cleanup(m)

def local_review():
    for n,h in SOURCE_DIGESTS.items():
        if hashlib.sha256((ROOT/'poc28'/n).read_bytes()).hexdigest()!=h:raise ValueError('Reviewed PoC source digest mismatch: '+n)
    import flask  # require actual route test, rather than accepting a skip
    exe=pathlib.Path(sys.executable).parent/('cfn-lint.exe' if os.name=='nt' else 'cfn-lint')
    if not exe.is_file():raise RuntimeError('cfn-lint missing in the isolated Python environment')
    subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-p','test_phase28.py','-v'],cwd=ROOT,check=True,timeout=120)
    subprocess.run([str(exe),'--non-zero-exit-code','error','-r',REGION,'-t','infrastructure/poc-data.json','infrastructure/poc-compute.json'],cwd=ROOT,check=True,timeout=180)
    log('[PASS] Local route/safety tests and CloudFormation resource-schema lint')

def main():
    ap=argparse.ArgumentParser();g=ap.add_mutually_exclusive_group();g.add_argument('--approve-one-dollar-poc',action='store_true');g.add_argument('--cleanup-only',action='store_true');g.add_argument('--watchdog',metavar='RUN');a=ap.parse_args()
    STATE.parent.mkdir(exist_ok=True)
    if a.watchdog:watchdog(a.watchdog);return
    if a.cleanup_only:cleanup(json.loads(STATE.read_text()));return
    if not a.approve_one_dollar_poc:raise ValueError('Explicit $1 PoC approval flag required; no AWS operations')
    validate_templates();local_review();credit=guard()
    if STATE.exists():raise ValueError('One approved run only. If cleanup is incomplete use --cleanup-only; a repeat deployment requires a fresh review.')
    existing=aws('cloudformation','list-stacks')['StackSummaries']
    if any(x['StackName'].startswith('cloudvault-w11-') and x['StackStatus']!='DELETE_COMPLETE' for x in existing):raise ValueError('Active Week 11 stack exists; investigate before deployment')
    # Do not consume quota alongside unrelated running workloads.
    if any(r['Instances'] for r in aws('ec2','describe-instances','--filters','Name=instance-state-name,Values=pending,running,stopping,shutting-down')['Reservations']):raise ValueError('Other active EC2 workloads present')
    quota=aws('service-quotas','get-service-quota','--service-code','ec2','--quota-code','L-1216C47A')['Quota']['Value']
    if float(quota)<8:raise ValueError('Required 8-vCPU quota including reserve not available')
    offerings=aws('ec2','describe-instance-type-offerings','--location-type','availability-zone','--filters','Name=instance-type,Values=t3.micro','Name=location,Values=ap-southeast-2a,ap-southeast-2c')['InstanceTypeOfferings']
    if {x['Location'] for x in offerings}!={'ap-southeast-2a','ap-southeast-2c'}:raise ValueError('Reviewed two-AZ instance offerings unavailable')
    log('[PASS] 8-vCPU quota floor and t3.micro offerings in Sydney A/C')
    cert=certificate();cidr=public_ip();ami=aws('ssm','get-parameter','--name','/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64')['Parameter']['Value']
    image=aws('ec2','describe-images','--image-ids',ami)['Images'][0]
    if image['Architecture']!='x86_64' or image['RootDeviceName']!='/dev/xvda' or any(x.get('Ebs',{}).get('VolumeSize',0)>8 for x in image.get('BlockDeviceMappings',[])):raise ValueError('AMI incompatible with reviewed 8 GiB root configuration')
    for n in DIGESTS:aws('cloudformation','validate-template','--template-body','file://infrastructure/'+n)
    # Freeze reviewed release inputs into one tiny archive, no secrets.
    release=ROOT/'poc28'/'phase28-release.tar.gz'
    with tarfile.open(release,'w:gz') as t:
        for n in ('app.py','probe.py','install.sh','requirements.txt'):t.add(ROOT/'poc28'/n,arcname=n)
    sha=hashlib.sha256(release.read_bytes()).hexdigest()
    r=uuid.uuid4().hex[:12];m={'run':r,'bucket':'cloudvault-w11-'+r,'data':'cloudvault-w11-'+r+'-data','compute':'cloudvault-w11-'+r+'-compute','cleaned':False,'started':utc()};atomic(STATE,m)
    # Detached local watchdog. Separate log, no credentials stored in manifest.
    f=WATCH.open('a',encoding='utf-8');kwargs={'creationflags':subprocess.CREATE_NEW_PROCESS_GROUP|subprocess.DETACHED_PROCESS} if os.name=='nt' else {'start_new_session':True}
    child=subprocess.Popen([sys.executable,str(pathlib.Path(__file__).resolve()),'--watchdog',r],cwd=ROOT,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,**kwargs);f.close()
    result={'run':r,'approved_gross_usd':1.0,'experiment_time_limit_minutes':40,'started':utc(),'credit_before':credit,'status':'STARTED','scope':'Week 11 synthetic PoC; client-side TLS hostname mapping; no public app DNS record; no scale-in test'};save_result(result)
    end=time.monotonic()+LIMIT; o=None
    SAMPLES.unlink(missing_ok=True)
    # Normal SIGINT/SIGTERM goes through finally. OS crash/power loss still needs manual recovery.
    def stop(*_):raise KeyboardInterrupt
    signal.signal(signal.SIGINT,stop);signal.signal(signal.SIGTERM,stop)
    try:
        data=create(m['data'],'poc-data.json',{'DeploymentApproval':'REVIEWED','BucketName':m['bucket'],'RunId':r},m,min(end,time.monotonic()+600),10);log('[PASS] Disposable data stack CREATE_COMPLETE');result['data_created']=True;save_result(result)
        aws('s3api','put-object','--bucket',m['bucket'],'--key','releases/poc.tar.gz','--body',str(release),'--server-side-encryption','AES256',write=True)
        # One common synthetic canary survives instance replacement while the data stack remains.
        seed=ROOT/'poc28'/'shared-canary.txt';seed.write_bytes(b'CloudVault Week 11 shared synthetic canary\n');digest=hashlib.sha256(seed.read_bytes()).hexdigest()
        aws('s3api','put-object','--bucket',m['bucket'],'--key','documents/poc/shared.txt','--body',str(seed),'--server-side-encryption','AES256',write=True)
        item={k:{'S':v} for k,v in {'doc_id':'POC#SHARED','sk':'META','owner_id':'POC','owner_sort':'POC#SHARED','checksum':digest,'object_key':'documents/poc/shared.txt'}.items()}
        aws('dynamodb','put-item','--table-name',data['DocumentsTable'],'--item',json.dumps(item),'--condition-expression','attribute_not_exists(doc_id)',write=True)
        log('[PASS] Shared synthetic S3/DynamoDB canary seeded')
        o=create(m['compute'],'poc-compute.json',{'DeploymentApproval':'REVIEWED','RunId':r,'BucketName':m['bucket'],'AzA':'ap-southeast-2a','AzB':'ap-southeast-2c','CertificateArn':cert,'ApprovedClientCidr':cidr,'AmiId':ami,'ReleaseKey':'releases/poc.tar.gz','ReleaseSha256':sha,'TargetRequests':60},m,min(end,time.monotonic()+1080),18)
        m['alb_arn']=o['AlbArn'];m['asg']=o['AsgName'];m['vpc']=o['VpcId'];atomic(STATE,m)
        result['compute_created']=True;save_result(result);log('[PASS] Compute stack CREATE_COMPLETE')
        run_tests(o,m,end,result);result['status']='TESTS_FINISHED' if result['scaleout']['desired_three'] and result['scaleout']['three_healthy'] and result['scaleout']['policy_cause'] else 'PARTIAL_OR_FAILED'
    except BaseException as e:
        result['status']='PARTIAL_OR_FAILED';result['error']=safe_reason(e) or type(e).__name__;log('[WARN] '+result['error'])
    finally:
        save_result(result)
        try:cleanup(m);result['cleanup']='VERIFIED';child.terminate()
        except BaseException as e:result['cleanup']='NOT_VERIFIED';log('[URGENT] Cleanup not verified: '+safe_reason(e));log('Keep computer online; run --cleanup-only immediately. Watchdog is only local.')
        if o and result['cleanup']=='VERIFIED':
            try:collect_metrics(o,result)
            except Exception as e:result['metrics_error']=safe_reason(e)
        try:result['credit_after']=float(aws('freetier','get-account-plan-state')['accountPlanRemainingCredits']['amount'])
        except Exception:pass
        result['finished']=utc();save_result(result)
    log('[RESULT] '+result['status']+'; cleanup='+result['cleanup']);log('Evidence: evidence/phase28-results.json')
    if result['cleanup']!='VERIFIED' or result['status']!='TESTS_FINISHED':sys.exit(2)
if __name__=='__main__':main()
