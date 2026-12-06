import importlib.util, json, pathlib, sys, unittest, unittest.mock as mock, io, hashlib, tempfile, ssl
ROOT=pathlib.Path(__file__).resolve().parents[1]
def load(name,file):
    spec=importlib.util.spec_from_file_location(name,ROOT/file);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
p=load('phase28','scripts/phase28_poc.py');probe=load('probe28','poc28/probe.py')
D=json.loads((ROOT/'infrastructure/poc-data.json').read_text());C=json.loads((ROOT/'infrastructure/poc-compute.json').read_text());R=C['Resources'];LT=R['LaunchTemplate']['Properties']['LaunchTemplateData'];M={'run':'abcdef123456','bucket':'cloudvault-w11-abcdef123456','data':'cloudvault-w11-abcdef123456-data','compute':'cloudvault-w11-abcdef123456-compute','cleaned':False}
class Templates(unittest.TestCase):
    def test_digests(self):self.assertTrue(p.validate_templates())
    def test_disposable(self):
        for t in (C,D):
            for r in t['Resources'].values():self.assertNotIn('DeletionPolicy',r);self.assertNotIn('UpdateReplacePolicy',r)
        self.assertFalse(D['Resources']['Documents']['Properties']['DeletionProtectionEnabled']);self.assertFalse(D['Resources']['Documents']['Properties']['PointInTimeRecoverySpecification']['PointInTimeRecoveryEnabled'])
    def test_data_scope(self):
        self.assertEqual(set(D['Resources']),{'Bucket','BucketPolicy','Documents'});self.assertTrue(all(D['Resources']['Bucket']['Properties']['PublicAccessBlockConfiguration'].values()));self.assertEqual(D['Resources']['Bucket']['Properties']['VersioningConfiguration']['Status'],'Enabled')
    def test_allowlist(self):
        self.assertNotIn('AWS::EC2::NatGateway',[x['Type'] for x in R.values()]);self.assertTrue(all(R[x]['Properties']['VpcEndpointType']=='Gateway' for x in ('S3Endpoint','DdbEndpoint')))
    def test_approval(self):
        for t in (C,D):self.assertEqual(t['Parameters']['DeploymentApproval']['Default'],'NOT_APPROVED');self.assertIn('ReviewRequired',t['Rules'])
    def test_network(self):
        self.assertIn('DistinctAZs',C['Rules']);self.assertEqual(R['AppIngress']['Properties']['SourceSecurityGroupId'],{'Ref':'AlbSg'});self.assertEqual(R['AppIngress']['Properties']['FromPort'],8000);self.assertEqual(len(R['AlbSg']['Properties']['SecurityGroupIngress']),2)
        self.assertTrue(all(x['CidrIp']=={'Ref':'ApprovedClientCidr'} for x in R['AlbSg']['Properties']['SecurityGroupIngress']))
    def test_compute(self):
        self.assertEqual(LT['InstanceType'],'t3.micro');self.assertEqual(LT['CreditSpecification']['CpuCredits'],'standard');self.assertEqual(LT['MetadataOptions']['HttpTokens'],'required');self.assertTrue(LT['BlockDeviceMappings'][0]['Ebs']['DeleteOnTermination']);self.assertTrue(LT['BlockDeviceMappings'][0]['Ebs']['Encrypted'])
    def test_scaling(self):
        a=R['Asg']['Properties'];self.assertEqual((a['MinSize'],a['DesiredCapacity'],a['MaxSize']),('2','2','3'));x=R['ScalePolicy']['Properties']['TargetTrackingConfiguration'];self.assertEqual(x['PredefinedMetricSpecification']['PredefinedMetricType'],'ALBRequestCountPerTarget');self.assertTrue(x['DisableScaleIn']);self.assertEqual(C['Parameters']['TargetRequests']['Default'],60)
    def test_tls(self):self.assertEqual(R['Https']['Properties']['Protocol'],'HTTPS');self.assertEqual(R['Redirect']['Properties']['DefaultActions'][0]['Type'],'redirect')
    def test_runtime_scope(self):
        s=R['RuntimeRole']['Properties']['Policies'][0]['PolicyDocument']['Statement'];self.assertEqual(len(s),3);self.assertNotIn('s3:ListBucket',json.dumps(s));self.assertNotIn('iam:',json.dumps(s));self.assertNotIn('ssm:',json.dumps(s));self.assertNotIn('al2023-repos',json.dumps(s));self.assertIn('al2023-repos',json.dumps(R['S3Endpoint']))
    def test_names_and_tags(self):
        self.assertNotIn('RoleName',R['RuntimeRole']['Properties']);self.assertIn('RunId',C['Parameters']);self.assertIn('CloudVaultProofRun',json.dumps(D['Resources']['Bucket']['Properties']['Tags']));self.assertIn('volume',json.dumps(LT['TagSpecifications']))
    def test_no_unknown_refs(self):
        for t in (C,D):
            keys=set(t['Resources'])|set(t['Parameters']);
            def walk(x):
                if isinstance(x,dict):
                    if 'Ref' in x:self.assertTrue(x['Ref'] in keys or x['Ref'].startswith('AWS::'),x)
                    if 'Fn::GetAtt' in x:self.assertIn(x['Fn::GetAtt'][0],keys)
                    for v in x.values():walk(v)
                elif isinstance(x,list):
                    for v in x:walk(v)
            walk(t)
class Safety(unittest.TestCase):
    def test_mutation_blocked_by_default(self):
        with mock.patch.object(p.subprocess,'run') as run:
            with self.assertRaises(ValueError):p.aws('ec2','terminate-instances','--instance-ids','i-fake')
            with self.assertRaises(ValueError):p.aws('iam','create-user','--user-name','test',write=True)
            run.assert_not_called()
    def test_exact_account(self):
        with mock.patch.object(p,'aws',return_value={'Account':'111111119902'}):
            with self.assertRaises(ValueError):p.identity()
    def test_plan_reject(self):
        with mock.patch.object(p,'identity'),mock.patch.object(p,'aws',return_value={'accountPlanType':'PAID','accountPlanStatus':'ACTIVE'}):
            with self.assertRaises(ValueError):p.guard()
    def test_unowned(self):
        with mock.patch.object(p,'stack',return_value={'StackStatus':'CREATE_COMPLETE','Tags':[]}):
            with self.assertRaises(ValueError):p.owned(M['data'],M)
    def test_invalid_manifest(self):
        with self.assertRaises(ValueError):p.validate_state(dict(M,bucket='other'))
    def test_cleanup_order(self):
        calls=[]
        with mock.patch.object(p,'identity'),mock.patch.object(p,'delete_stack',side_effect=lambda name,*_:calls.append(name)),mock.patch.object(p,'empty_owned_bucket',side_effect=lambda m:calls.append('empty')),mock.patch.object(p,'owned',return_value=None),mock.patch.object(p,'aws',side_effect=[{'Reservations':[]},{'Volumes':[]},{'Vpcs':[]},{'NetworkInterfaces':[]},{'Buckets':[]},p.AwsError('ResourceNotFoundException')]),mock.patch.object(p,'atomic'):
            m=dict(M);p.cleanup(m);self.assertEqual(calls,[M['compute'],'empty',M['data']]);self.assertTrue(m['cleaned'])
    def test_cleanup_never_empties_while_compute_fails(self):
        with mock.patch.object(p,'identity'),mock.patch.object(p,'owned',return_value=None),mock.patch.object(p,'delete_stack',side_effect=TimeoutError()),mock.patch.object(p,'empty_owned_bucket') as e:
            with self.assertRaises(TimeoutError):p.cleanup(dict(M))
            e.assert_not_called()
    def test_bucket_scope(self):
        d={'StackId':'stack-id','StackStatus':'CREATE_COMPLETE'}
        with mock.patch.object(p,'owned',return_value=d),mock.patch.object(p,'aws',side_effect=[{'StackResourceSummaries':[{'LogicalResourceId':'Bucket','PhysicalResourceId':M['bucket'],'ResourceStatus':'CREATE_COMPLETE'}]},{'TagSet':[{'Key':'CloudVaultProofRun','Value':M['run']}]},{'Versions':[{'Key':'unrelated.txt','VersionId':'x'}]}]) as a:
            with self.assertRaises(ValueError):p.empty_owned_bucket(M)
            self.assertEqual(a.call_count,3)
    def test_tls_mapping_keeps_hostname(self):
        c=p.MappedHTTPS('example.elb.amazonaws.com');self.assertEqual(c.host,p.HOST);self.assertTrue(c._context.check_hostname);self.assertEqual(c._context.verify_mode,ssl.CERT_REQUIRED)
    def test_summary_no_false_latency(self):self.assertIsNone(p.summarize([{'status':0,'ms':12,'body':{}}])['success_p95_ms'])
    def test_proof_requires_all_fields(self):self.assertFalse(p.valid_proof({'status':200,'body':{'all_pass':True}}))
class Probe(unittest.TestCase):
    def test_probe_roundtrip(self):
        s=mock.Mock();d=mock.Mock();s.put_object.return_value={'VersionId':'1'};s.get_object.return_value={'Body':io.BytesIO(b'CloudVault Week 11 synthetic architecture probe\n')}
        class Denied(Exception):response={'Error':{'Code':'AccessDenied'}}
        s.list_objects_v2.side_effect=Denied();d.get_item.side_effect=lambda **k:{'Item':d.put_item.call_args.kwargs['Item']}
        r,_=probe.prove(s,d,'bucket','table','test');self.assertTrue(r['all_pass'])
    def test_probe_does_not_count_timeout_as_denial(self):
        s=mock.Mock();d=mock.Mock();s.put_object.return_value={};s.get_object.return_value={'Body':io.BytesIO(b'CloudVault Week 11 synthetic architecture probe\n')};s.list_objects_v2.side_effect=TimeoutError();d.get_item.side_effect=lambda **k:{'Item':d.put_item.call_args.kwargs['Item']};r,_=probe.prove(s,d,'bucket','table','test');self.assertFalse(r['all_pass'])
    def test_shared_canary(self):
        s=mock.Mock();d=mock.Mock();payload=b'CloudVault Week 11 shared synthetic canary\n';s.get_object.return_value={'Body':io.BytesIO(payload)};d.get_item.return_value={'Item':{'checksum':{'S':hashlib.sha256(payload).hexdigest()},'object_key':{'S':'documents/poc/shared.txt'}}};self.assertTrue(probe.shared_proof(s,d,'b','t'))
    def test_flask_routes(self):
        try:app=load('app28','poc28/app.py')
        except ModuleNotFoundError as e:
            if e.name=='flask':self.skipTest('Flask not installed; run locally before deployment')
            raise
        with tempfile.TemporaryDirectory() as td:
            f=pathlib.Path(td)/'proof.json';c=app.create_app(str(f)).test_client();self.assertEqual(c.get('/health').status_code,503);f.write_text(json.dumps({'all_pass':True,'node_token':'test'}));self.assertEqual(c.get('/health').status_code,200);self.assertEqual(c.get('/proof').status_code,200);self.assertEqual(c.post('/proof').status_code,405)
if __name__=='__main__':unittest.main()
