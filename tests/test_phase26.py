import contextlib, importlib.util, io, json, pathlib, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('phase26', ROOT/'scripts/phase26_check.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
DATA=json.loads((ROOT/'infrastructure/data.json').read_text()); COMPUTE=json.loads((ROOT/'infrastructure/compute.json').read_text())

class Templates(unittest.TestCase):
    def test_approval_default_and_assertion(self):
        for t in (DATA,COMPUTE):
            self.assertEqual(t['Parameters']['DeploymentApproval']['Default'],'NOT_APPROVED')
            self.assertEqual(t['Rules']['ReviewRequired']['Assertions'][0]['Assert'],{'Fn::Equals':[{'Ref':'DeploymentApproval'},'REVIEWED']})
    def test_reference_targets(self):
        pseudo={'AWS::Partition','AWS::Region','AWS::AccountId','AWS::StackName','AWS::StackId','AWS::URLSuffix','AWS::NoValue'}
        for t in (DATA,COMPUTE):
            known=set(t['Resources'])|set(t['Parameters'])|pseudo
            def walk(node):
                if isinstance(node,dict):
                    if 'Ref' in node: self.assertIn(node['Ref'],known)
                    if 'Fn::GetAtt' in node: self.assertIn(node['Fn::GetAtt'][0],known)
                    if 'DependsOn' in node:
                        deps=node['DependsOn']; deps=[deps] if isinstance(deps,str) else deps
                        self.assertTrue(set(deps)<=set(t['Resources']))
                    for v in node.values():walk(v)
                elif isinstance(node,list):
                    for v in node:walk(v)
            walk(t)
    def test_private_retained_bucket(self):
        b=DATA['Resources']['Bucket']; p=b['Properties'];self.assertEqual(b['DeletionPolicy'],'Retain')
        self.assertTrue(all(p['PublicAccessBlockConfiguration'].values()));self.assertEqual(p['VersioningConfiguration']['Status'],'Enabled')
        self.assertEqual(p['BucketEncryption']['ServerSideEncryptionConfiguration'][0]['ServerSideEncryptionByDefault']['SSEAlgorithm'],'AES256')
        self.assertEqual(DATA['Resources']['BucketPolicy']['Properties']['PolicyDocument']['Statement'][0]['Condition'],{'Bool':{'aws:SecureTransport':'false'}})
    def test_three_tables_and_indexes(self):
        for name in ['Users','Documents','Shares']:
            r=DATA['Resources'][name]; p=r['Properties'];self.assertEqual(r['DeletionPolicy'],'Retain');self.assertEqual(p['BillingMode'],'PAY_PER_REQUEST');self.assertTrue(p['DeletionProtectionEnabled']);self.assertTrue(p['PointInTimeRecoverySpecification']['PointInTimeRecoveryEnabled'])
        self.assertEqual(DATA['Resources']['Documents']['Properties']['GlobalSecondaryIndexes'][0]['IndexName'],'OwnerIndex')
        self.assertEqual(DATA['Resources']['Shares']['Properties']['GlobalSecondaryIndexes'][0]['IndexName'],'ShareDocIndex')
    def test_two_az_and_no_nat(self):
        r=COMPUTE['Resources'];self.assertIn('DistinctAZs',COMPUTE['Rules']);self.assertNotEqual(r['SubnetA']['Properties']['AvailabilityZone'],r['SubnetB']['Properties']['AvailabilityZone']);self.assertFalse(any(x['Type']=='AWS::EC2::NatGateway' for x in r.values()))
        self.assertEqual(r['S3Endpoint']['Properties']['VpcEndpointType'],'Gateway'); self.assertEqual(r['DdbEndpoint']['Properties']['VpcEndpointType'],'Gateway')
    def test_ingress_and_tls(self):
        r=COMPUTE['Resources']; self.assertNotIn('SecurityGroupIngress',r['AppSg']['Properties']);i=r['AppIngress']['Properties'];self.assertEqual(i['FromPort'],8000);self.assertEqual(i['SourceSecurityGroupId'],{'Ref':'AlbSg'});self.assertNotIn('Default',COMPUTE['Parameters']['CertificateArn']);self.assertEqual(r['Https']['Properties']['Protocol'],'HTTPS');self.assertEqual(r['Redirect']['Properties']['DefaultActions'][0]['Type'],'redirect');self.assertIn('RestrictedClient',COMPUTE['Rules'])
    def test_launch_template(self):
        l=COMPUTE['Resources']['LaunchTemplate']['Properties']['LaunchTemplateData'];self.assertEqual(l['MetadataOptions']['HttpTokens'],'required');self.assertEqual(l['CreditSpecification']['CpuCredits'],'standard');self.assertNotIn('KeyName',l);self.assertTrue(l['BlockDeviceMappings'][0]['Ebs']['Encrypted']);self.assertTrue(l['BlockDeviceMappings'][0]['Ebs']['DeleteOnTermination']);self.assertIn('sha256sum',str(l['UserData']))
    def test_elasticity(self):
        r=COMPUTE['Resources'];a=r['Asg']['Properties']; self.assertEqual([a[k] for k in ('MinSize','DesiredCapacity','MaxSize')],['2','2','3']);self.assertEqual(a['HealthCheckType'],'ELB');self.assertEqual(r['ScalePolicy']['Properties']['TargetTrackingConfiguration']['PredefinedMetricSpecification']['PredefinedMetricType'],'ALBRequestCountPerTarget')
    def test_no_admin_runtime_policy(self):
        policy=COMPUTE['Resources']['RuntimeRole']['Properties']['Policies'][0]['PolicyDocument']['Statement']
        for s in policy:
            self.assertNotEqual(s['Resource'],'*');self.assertNotIn('*',s['Action']);self.assertNotIn('s3:DeleteObjectVersion',s['Action'])

class Safety(unittest.TestCase):
    def test_no_mutation(self):
        for args in [('cloudformation','create-stack'),('ec2','create-vpc'),('iam','create-role'),('acm','request-certificate')]:
            with self.assertRaises(ValueError):module.aws(*args)
    def test_dryrun_is_explicit(self):
        with patch.object(module,'aws',side_effect=module.AwsError('DryRunOperation')) as mocked, contextlib.redirect_stdout(io.StringIO()) as buf:
            module.dry_run(); self.assertIn('--dry-run',mocked.call_args.args);self.assertIn('[PASS]',buf.getvalue())
    def test_wrong_account_stops(self):
        with patch.object(module.shutil,'which',return_value='aws'),patch.object(module,'aws',return_value={'Account':'000000000000'}) as m, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(module.main(),2);self.assertEqual(m.call_count,1)
    def test_paid_plan_stops(self):
        with patch.object(module.shutil,'which',return_value='aws'),patch.object(module,'aws',side_effect=[{'Account':'000000009902'},{'accountPlanType':'PAID','accountPlanStatus':'ACTIVE'}]) as m, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(module.main(),2);self.assertEqual(m.call_count,2)
    def test_price_ambiguity_is_unknown(self):
        with patch.object(module,'aws',return_value={'PriceList':[]}),contextlib.redirect_stdout(io.StringIO()) as buf:
            module.price_lookup('test','AmazonEC2',{},.01);self.assertIn('[UNKNOWN]',buf.getvalue())
    def test_price_matching_mock(self):
        response={'PriceList':[json.dumps({'publicationDate':'test','product':{'sku':'test'},'terms':{'OnDemand':{'x':{'priceDimensions':{'y':{'pricePerUnit':{'USD':'0.0132'},'beginRange':'0','unit':'Hrs'}}}}}})]}
        with patch.object(module,'aws',return_value=response),contextlib.redirect_stdout(io.StringIO()) as buf:
            module.price_lookup('test','AmazonEC2',{},.0132);self.assertIn('[MATCH]',buf.getvalue())
if __name__=='__main__':unittest.main()
