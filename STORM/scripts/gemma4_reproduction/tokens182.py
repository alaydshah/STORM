from pathlib import Path as P
import csv,re,collections,json
def get(d,stock=False):
    path,=d.glob('final.*.metrics')
    m=path.read_text().splitlines()
    def metric(k):
        return int(sum(float(x.split()[-1]) for x in m if x.startswith('vllm:'+k+'{')))
    prompt=metric('prompt_tokens_total')
    n=metric('request_prompt_tokens_count')
    assert n==metric('request_success_total') and n>0 and prompt>0,d
    assert metric('num_preemptions_total')==0,d
    cached=metric('prompt_tokens_cached_total')
    if stock:
        return dict(prompt=prompt,n=n,gpu=0,cpu=0,native=cached,commits=0,terminal=0)
    f=d/('server.'+path.name.split('.')[1]+'.log')
    def parse(l):return {k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',l)}
    z=pub=None
    for l in f.open(errors='replace'):
        if 'G4_BANK_TOKENS ' in l:z=parse(l)
        if 'G4_PUBLISH ' in l:pub=parse(l)
    assert z and pub and z['bank_first']==z['force']==1,(d,z)
    assert n==z['terminal']==z['requests'] and z['prompt']==prompt,(d,z,n,prompt)
    assert n==z['cold']+z['native_requests']+pub['hot']+pub['cpu'],(d,z,pub)
    assert z['commits']==pub['published'],(d,z,pub)
    assert cached==z['gpu']+z['cpu']+z['native'],(d,z,cached)
    return dict(prompt=prompt,n=n,**{k:z[k] for k in ('gpu','cpu','native','commits','terminal')})
def rates(c):
    p=c['prompt'];b=c['gpu']+c['cpu']
    return dict(bank_pct=round(100*b/p,5),native_pct=round(100*c['native']/p,5),total_pct=round(100*(b+c['native'])/p,5))
if __name__=='__main__':
    totals=collections.defaultdict(collections.Counter)
    rows=[]
    for a in sorted(P('results').glob('*/*/accepted')):
        arm,seed=a.parent.name.split('-')
        c=get(a.resolve().parent,arm=='stock')
        rows.append(dict(task=a.parents[1].name,arm=arm,seed=seed,**c,**rates(c)))
        totals[arm].update(c)
    if rows:
        with open('token_rates.csv','w') as f:
            w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    print('Verified',len(rows))
    for arm,c in totals.items():print(arm,dict(c),rates(c))
