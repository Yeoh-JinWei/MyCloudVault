"""Single startup integration proof. Synthetic data only; no public write endpoint."""
import hashlib, json, os, pathlib, uuid

def prove(s3,ddb,bucket,table,run_id):
    payload=b'CloudVault Week 11 synthetic architecture probe\n'; digest=hashlib.sha256(payload).hexdigest()
    key='documents/poc/'+run_id+'.txt'; doc_id='POC#'+run_id
    result={'s3_roundtrip':False,'dynamodb_roundtrip':False,'restricted_read_denied':False}
    manifest={'bucket':bucket,'key':key,'table':table,'doc_id':doc_id,'sk':'META'}
    try:
        put=s3.put_object(Bucket=bucket,Key=key,Body=payload,ContentType='text/plain',ServerSideEncryption='AES256')
        manifest['version_id']=put.get('VersionId')
        got=s3.get_object(Bucket=bucket,Key=key,**({'VersionId':manifest['version_id']} if manifest['version_id'] else {}))
        with got['Body'] as body: result['s3_roundtrip']=hashlib.sha256(body.read()).hexdigest()==digest
    except Exception as e: result['s3_error']=error_code(e)
    try:
        item={'doc_id':{'S':doc_id},'sk':{'S':'META'},'owner_id':{'S':'POC'},'owner_sort':{'S':'POC#'+run_id},'checksum':{'S':digest},'object_key':{'S':key}}
        ddb.put_item(TableName=table,Item=item,ConditionExpression='attribute_not_exists(doc_id)')
        got=ddb.get_item(TableName=table,Key={'doc_id':{'S':doc_id},'sk':{'S':'META'}},ConsistentRead=True)
        result['dynamodb_roundtrip']=got.get('Item',{}).get('checksum')==item['checksum'] and got.get('Item',{}).get('object_key')==item['object_key']
    except Exception as e:result['dynamodb_error']=error_code(e)
    # The role and S3 gateway policy do not allow ListBucket. A denial establishes effective boundary, not IAM-only attribution.
    try:s3.list_objects_v2(Bucket=bucket,MaxKeys=1)
    except Exception as e:
        code=error_code(e);result['restricted_read_denied']=code in ('AccessDenied','AccessDeniedException','403')
        if not result['restricted_read_denied']:result['denial_error']=code
    result['all_pass']=all(result[k] is True for k in ('s3_roundtrip','dynamodb_roundtrip','restricted_read_denied'))
    return result,manifest

def shared_proof(s3,ddb,bucket,table):
    expected=hashlib.sha256(b'CloudVault Week 11 shared synthetic canary\n').hexdigest()
    try:
        obj=s3.get_object(Bucket=bucket,Key='documents/poc/shared.txt')
        with obj['Body'] as body: digest=hashlib.sha256(body.read()).hexdigest()
        row=ddb.get_item(TableName=table,Key={'doc_id':{'S':'POC#SHARED'},'sk':{'S':'META'}},ConsistentRead=True).get('Item',{})
        return digest==expected and row.get('checksum',{}).get('S')==expected and row.get('object_key',{}).get('S')=='documents/poc/shared.txt'
    except Exception:return False

def error_code(e):
    return getattr(e,'response',{}).get('Error',{}).get('Code',type(e).__name__)

def main():
    import boto3
    from botocore.config import Config
    region=os.environ['CLOUDVAULT_REGION']; bucket=os.environ['CLOUDVAULT_BUCKET']; table=os.environ['CLOUDVAULT_DOCUMENTS_TABLE']
    # Manifest is local and must be collected by an authorised operator before terminating the instance.
    root=pathlib.Path('/var/lib/cloudvault-poc'); root.mkdir(exist_ok=True)
    (root/'proof.json').unlink(missing_ok=True)
    run_id=uuid.uuid4().hex
    session=boto3.Session(region_name=region)
    credentials=session.get_credentials()
    if credentials is None or credentials.method!='iam-role':
        (root/'proof.json').write_text(json.dumps({'all_pass':False,'instance_profile_credentials':False})+'\n')
        raise RuntimeError('EC2 instance-profile credentials required')
    result,manifest=prove(session.client('s3',region_name=region,config=Config(connect_timeout=3,read_timeout=5,retries={'max_attempts':2})),session.client('dynamodb',region_name=region,config=Config(connect_timeout=3,read_timeout=5,retries={'max_attempts':2})),bucket,table,run_id)
    result['shared_persistence']=shared_proof(session.client('s3',config=Config(connect_timeout=3,read_timeout=5,retries={'max_attempts':2})),session.client('dynamodb',config=Config(connect_timeout=3,read_timeout=5,retries={'max_attempts':2})),bucket,table)
    result['all_pass']=result['all_pass'] and result['shared_persistence']
    result['node_token']=run_id[:12]
    result['instance_profile_credentials']=True
    with (root/'cleanup-manifest.jsonl').open('a') as f: f.write(json.dumps(manifest)+'\n')
    (root/'proof.json').write_text(json.dumps(result)+'\n')
    # Private system journal, no tokens or document bytes.
    print(json.dumps({'proof':result,'cleanup_manifest':manifest}),flush=True)
    if not result['all_pass']: raise RuntimeError('Startup proof failed')
if __name__=='__main__':main()
