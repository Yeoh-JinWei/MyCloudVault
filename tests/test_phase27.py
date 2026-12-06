import importlib.util, io, json, pathlib, sys, tempfile, unittest
from unittest.mock import patch, MagicMock
ROOT=pathlib.Path(__file__).resolve().parents[1]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
f=load('foundation',ROOT/'scripts'/'phase27_foundation.py');p=load('proof_probe',ROOT/'poc'/'probe.py')
class Foundation(unittest.TestCase):
    def test_reviewed_template(self):
        d=f.template_check();self.assertEqual(len(d['Resources']),16);self.assertEqual(set(x['Type'] for x in d['Resources'].values()),f.TYPES)
    def test_exact_topology(self):
        d=f.template_check()['Resources'];self.assertEqual(d['Vpc']['Properties']['CidrBlock'],'10.42.0.0/16');self.assertNotEqual(d['SubnetA']['Properties']['CidrBlock'],d['SubnetB']['Properties']['CidrBlock']);self.assertEqual(d['AppIngress']['Properties']['SourceSecurityGroupId'],{'Ref':'AlbSg'})
    def test_gateway_only(self):
        d=f.template_check()['Resources'];self.assertTrue(all(d[k]['Properties']['VpcEndpointType']=='Gateway' for k in ('S3Endpoint','DdbEndpoint')))
    def test_role_scope_matches_compute(self):
        d=f.template_check()['Resources'];full=json.loads((ROOT/'infrastructure'/'compute.json').read_text())['Resources'];self.assertEqual(d['RuntimeRole']['Properties']['Policies'],full['RuntimeRole']['Properties']['Policies']);self.assertNotIn('RoleName',d['RuntimeRole']['Properties']);self.assertEqual(d['InstanceProfile']['Properties']['Roles'],[{'Ref':'RuntimeRole'}])
    def test_default_approval_denied(self):
        self.assertEqual(f.template_check()['Parameters']['DeploymentApproval']['Default'],'NOT_APPROVED')
        with self.assertRaises(ValueError):f.AWS().call('cloudformation','create-stack')
    def test_wrong_template_and_unowned_delete(self):
        a=f.AWS();a.approved=True;a.stack_name='own'
        with self.assertRaises(ValueError):a.call('cloudformation','create-stack','--stack-name','own','--template-body','file://infrastructure/compute.json')
        with self.assertRaises(ValueError):a.call('cloudformation','delete-stack','--stack-name','other')
    def test_billable_mutations_denied(self):
        a=f.AWS();a.approved=True
        for op in [('ec2','run-instances'),('elbv2','create-load-balancer'),('s3api','create-bucket'),('dynamodb','create-table'),('ec2','create-nat-gateway'),('freetier','upgrade-account-plan'),('acm','update-certificate-options')]:
            with self.subTest(op=op), self.assertRaises(ValueError):a.call(*op)
    def test_certificate_export_blocked(self):
        a=f.AWS();a.approved=True
        with self.assertRaises(ValueError):a.call('acm','request-certificate','--domain-name',f.HOST,'--validation-method','DNS','--options','Export=ENABLED')
    def test_modified_template_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            q=pathlib.Path(tmp)/'f.json';q.write_text('{}')
            with patch.object(f,'TEMPLATE',q),self.assertRaises(ValueError):f.template_check()
    def test_paid_plan_rejected(self):
        a=MagicMock();a.call.side_effect=[{'Account':'123456789902'},{'accountPlanType':'PAID','accountPlanStatus':'ACTIVE'}]
        with self.assertRaises(ValueError):f.preflight(a)
    def test_wrong_account_rejected(self):
        a=MagicMock();a.call.return_value={'Account':'123456789000'}
        with self.assertRaises(ValueError):f.preflight(a)
    def test_success_lifecycle_and_cleanup(self):
        a=MagicMock();a.owned_stack=None
        zones=[{'ZoneType':'availability-zone','ZoneId':'id1','ZoneName':'ap-southeast-2a'},{'ZoneType':'availability-zone','ZoneId':'id2','ZoneName':'ap-southeast-2b'}]
        def call(*args):
            if args[:2]==('ec2','describe-availability-zones'):return {'AvailabilityZones':zones}
            if args[:2]==('cloudformation','create-stack'):return {'StackId':'owned-stack'}
            if args[:2]==('cloudformation','describe-stack-events'):return {'StackEvents':[]}
            return {}
        a.call.side_effect=call
        with patch.object(f,'describe',return_value=None),patch.object(f,'wait_for',side_effect=['CREATE_COMPLETE','DELETE_COMPLETE']),patch.object(f,'validate_resources',return_value=True),patch.object(f,'emit'):
            self.assertTrue(f.foundation(a,'123456789902'))
        a.call.assert_any_call('cloudformation','delete-stack','--stack-name','owned-stack')
    def test_verification_failure_still_cleans_up(self):
        a=MagicMock();a.owned_stack=None
        def call(*args):
            if args[:2]==('ec2','describe-availability-zones'):return {'AvailabilityZones':[{'ZoneType':'availability-zone','ZoneId':'id1','ZoneName':'a'},{'ZoneType':'availability-zone','ZoneId':'id2','ZoneName':'b'}]}
            if args[:2]==('cloudformation','create-stack'):return {'StackId':'owned-stack'}
            return {'StackEvents':[]}
        a.call.side_effect=call
        with patch.object(f,'describe',return_value=None),patch.object(f,'wait_for',side_effect=['CREATE_COMPLETE','DELETE_COMPLETE']),patch.object(f,'validate_resources',side_effect=ValueError('mismatch')),patch.object(f,'emit'):
            self.assertFalse(f.foundation(a,'123456789902'))
        a.call.assert_any_call('cloudformation','delete-stack','--stack-name','owned-stack')
class FakeDenied(Exception):
    response={'Error':{'Code':'AccessDenied'}}
class Probe(unittest.TestCase):
    def clients(self):
        s=MagicMock();d=MagicMock();s.put_object.return_value={'VersionId':'v1'};s.get_object.return_value={'Body':io.BytesIO(b'CloudVault Week 11 synthetic architecture probe\n')};s.list_objects_v2.side_effect=FakeDenied();d.get_item.side_effect=lambda **kw:{'Item':d.put_item.call_args.kwargs['Item']};return s,d
    def test_roundtrip_and_denial(self):
        s,d=self.clients();r,m=p.prove(s,d,'bucket','table','abc');self.assertTrue(r['all_pass']);self.assertEqual(m['version_id'],'v1');self.assertTrue(d.get_item.call_args.kwargs['ConsistentRead']);self.assertEqual(m['key'],'documents/poc/abc.txt')
    def test_unexpected_allowed_fails(self):
        s,d=self.clients();s.list_objects_v2.side_effect=None;r,_=p.prove(s,d,'bucket','table','abc');self.assertFalse(r['all_pass'])
    def test_checksum_mismatch_fails(self):
        s,d=self.clients();s.get_object.return_value={'Body':io.BytesIO(b'wrong')};r,_=p.prove(s,d,'bucket','table','abc');self.assertFalse(r['all_pass'])
    def test_timeout_not_counted_as_denial(self):
        s,d=self.clients();s.list_objects_v2.side_effect=TimeoutError();r,_=p.prove(s,d,'bucket','table','abc');self.assertFalse(r['restricted_read_denied'])
@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask dependency unavailable in this environment')
class FlaskRoutes(unittest.TestCase):
    def test_read_only_routes(self):
        a=load('proof_app',ROOT/'poc'/'app.py')
        with tempfile.TemporaryDirectory() as tmp:
            q=pathlib.Path(tmp)/'proof.json';c=a.create_app(q).test_client();self.assertEqual(c.get('/health').status_code,200);self.assertEqual(c.get('/proof').status_code,503);q.write_text(json.dumps({'all_pass':True,'node_token':'abc','secret':'never'}));r=c.get('/proof');self.assertEqual(r.status_code,200);self.assertNotIn('secret',r.json);self.assertEqual(c.post('/proof').status_code,405)
if __name__=='__main__':unittest.main()
