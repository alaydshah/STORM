import json,sys,os
from tokens182 import get,rates,P
from auditstats import scan
dest=P(sys.argv[1])
profile,seed,arm=dest.name.split('-')
stock=profile=='stock'
assert stock==(arm=='stock')
d=dest/'runs'/arm
paper=json.loads((dest/'experiment.json').read_text())['papers'][0]
out=d/paper
assert (out/'rollout.exit').read_text().strip()=='0'
assert (out/'final_submission/submission.tar.gz').stat().st_size>0
args=json.loads(next(d.glob('serving_args*.json')).read_text())
r='r8' if stock else profile
assert 'BANK='+str(int(not stock)) in args and any('/'+r+'/api:/src:ro' in x for x in args)
c=get(d,stock)
s=scan(out,True)
from stats184 import manager
s.update(manager(out))
row=dict(task=dest.parent.name,profile=profile,seed=int(seed),paper=paper,**c,**rates(c),audit=s)
tmp=dest/'verified.new'
tmp.write_text(json.dumps(row)+'\n')
os.replace(tmp,dest/'verified.json')
print(profile,seed,paper,c,rates(c),flush=True)
