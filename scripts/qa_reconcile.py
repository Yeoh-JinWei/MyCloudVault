"""Local-only evidence reconciliation. Run from repository root: py -3.13 scripts/qa_reconcile.py."""
import csv, math, collections, pathlib, datetime
root=pathlib.Path(__file__).resolve().parents[1]
rows=list(csv.DictReader((root/'evidence/phase28-requests.csv').open()))
for stage in dict.fromkeys(r['stage'] for r in rows):
    sample=[r for r in rows if r['stage']==stage]
    ok=sorted(float(r['client_elapsed_ms']) for r in sample if r['http_status']=='200')
    span=(datetime.datetime.fromisoformat(sample[-1]['at_utc'])-datetime.datetime.fromisoformat(sample[0]['at_utc'])).total_seconds()
    print(stage,len(sample),collections.Counter(r['http_status'] for r in sample), 'p95_ms',ok[math.ceil(.95*len(ok))-1] if ok else None,'span_s',span)
model=list(csv.DictReader((root/'docs/PHASE26_BUDGET_MODEL.csv').open()))
base=sum(float(r['cost_usd']) for r in model if r['service']!='TOTAL')
rate=2*.0132+.0252+.008+4*.005+16*.096/720
print('total samples',len(rows),'HTTP 200',sum(r['http_status']=='200' for r in rows),'gross model',base)
print('72h',base+24*rate,'96h',base+48*rate,'48h 3LCU',base+48*2*.008,'1008h',base+960*rate)
