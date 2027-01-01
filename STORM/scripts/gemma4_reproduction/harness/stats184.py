import json,collections
from pathlib import Path
from auditstats import parse
def interfaces(out):
    text=(out/'rollout.log').read_text(errors='replace')
    def stage(k):
        report=list(parse(text,'RICE_CHECK '+k+' '))[-1]
        if len(report)!=9 or 'joint_import' not in report:return None
        return {f for f,v in report.items() if v.startswith(('OK ','shell syntax OK','exit 0 '))}
    x,y=stage('round2'),stage('final')
    common=dict(manager_stuck=len(list(parse(text,'PB172_STUCK '))),interface_drop=None,interface_lost=None)
    if x is not None and y is not None:
        common.update(r2=len(x),final=len(y),interface_drop=int(len(y)<len(x)),interface_lost=sorted(x-y))
    return common
def manager(out):
    common=interfaces(out)
    stages=list(map(json.loads,(out/'stages.jsonl').read_text().splitlines()))
    assert stages[0]['stage']=='round1' and stages[1]['stage']=='round2' and stages[-1]['stage']=='final'
    start=stages[1]['effective']['passed']
    peak=start
    for x in stages[2:]:
        assert x['effective']['passed']>=peak
        peak=x['effective']['passed']
        if x['rollback']:assert x['effective']['snapshot']!=x['raw']['snapshot']
    return dict(**common,raw_drops=sum(x['raw']['passed']<x['effective']['passed'] for x in stages[2:]),
                regressions=sum(x['rollback']=='manager regression' for x in stages[2:]),
                rollbacks=sum(bool(x['rollback']) for x in stages[2:]),
                verify_locked=any(x['verify_only'] for x in stages),
                r2_cases=start,final_cases=peak,review_checks=len(stages)-3,
                smoke=bool(stages[-1]['effective']['evidence']))
if __name__=='__main__':
    rows=[]
    for path in Path('../pb183/ready.txt').read_text().splitlines():
        tag,run,_,_,paper,_=path.split('/')
        d=Path('../pb183')/tag/run
        o=json.loads((d/'verified.json').read_text())
        x=interfaces((Path('../pb183')/path).parent)
        rows.append(dict(task=tag,seed=o['seed'],arm=o['profile'],**x))
    assert len(rows)==14
    print(json.dumps(rows))
