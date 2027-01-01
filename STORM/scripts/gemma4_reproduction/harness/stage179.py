"""Run inside the disposable task container. Preserve every stage before a structural rollback."""
import ast,hashlib,json,os,re,shutil,subprocess,sys,tempfile
from pathlib import Path as P
from pb179_guard import atomic,defs

def capture(root,src):
    d={}
    for f in (root/src).rglob('*.py'):
        if f.is_symlink() or not f.resolve().is_relative_to(root/src) or f.stat().st_size>4000000:
            raise RuntimeError('unsafe source file')
        d[str(f.relative_to(root))]=f.read_text()
    return d

def structure(files):
    api=set();errors=[]
    for name,s in files.items():
        try:
            for k in defs(s,name):api.add(name+'::'+k)
        except (SyntaxError,ValueError) as e:errors.append(f'{name}: {e}')
    return api,errors

def restore(root,src,files):
    for name in set(capture(root,src))-set(files):(root/name).unlink()
    for name,s in files.items():
        p=root/name
        if not p.exists() or p.read_text()!=s:atomic(p,s)
    assert capture(root,src)==files

def probe(root,base,src,test,files,where):
    with tempfile.TemporaryDirectory() as tmp:
        work=P(tmp)
        tar=subprocess.check_output(['git','archive',base],cwd=root)
        subprocess.run(['tar','xf','-','-C',tmp],input=tar,check=True)
        initial=capture(work,src)
        restore(work,src,files)
        env={**os.environ,'PYTHONPATH':f'{tmp}/src:{tmp}','PYTHONDONTWRITEBYTECODE':'1'}
        args=['/opt/taskpy/bin/python','-m','pytest','-q','--tb=short','--continue-on-collection-errors','--json-report','--json-report-file=report.json',test]
        try:
            r=subprocess.run(args,cwd=work,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=420)
            out=r.stdout.decode(errors='replace')
        except subprocess.TimeoutExpired:
            return dict(complete=False,exit=124,passed=None,collected=None,errors={'timeout':'Full suite timed out'},targets=[],failed_ids=[])
        (where/'tests.txt').write_text(out)
        if r.returncode==4 and 'ImportError while loading conftest' in out:
            api,syntax=structure(files)
            missing=sorted(structure(initial)[0]-api)
            errors={'collection':out[-800:]}
            if syntax:errors['syntax']=syntax[:3]
            if missing:errors['removed']=missing[:8]
            targets={f for f in files if f in out}
            targets.update(k.split('::')[0] for k in missing)
            return dict(complete=False,exit=4,passed=0,collected=0,collection_errors=1,errors=errors,targets=sorted(targets),failed_ids=[])
        if r.returncode not in (0,1,2,5) or not (work/'report.json').exists():
            return dict(complete=False,exit=r.returncode,passed=None,collected=None,errors={'runner':out[-500:]},targets=[],failed_ids=[])
        report=json.loads((work/'report.json').read_text())
        tests=report.get('tests',[])
        failures=[t['nodeid'] for t in tests if t['outcome'] not in ('passed','skipped','xfailed')]
        collections=[c['nodeid'] for c in report.get('collectors',[]) if c['outcome']=='failed']
        (where/'cases.json').write_text(json.dumps(dict(cases={x['nodeid']:x['outcome'] for x in tests},collections=collections)))
        api,syntax=structure(files)
        lost=sorted(structure(initial)[0]-api)
        targets=set()
        for f in files:
            if f in out or any(x.startswith(f+'::') for x in lost) or any(x.startswith(f+':') for x in syntax):targets.add(f)
        errors={}
        if syntax:errors['syntax']=syntax[:3]
        if lost:errors['removed']=lost[:5]
        if collections:errors['collection']=collections[:4]
        if failures:errors['failed']=failures[:6]
        if r.returncode:
            errors['details']=list(dict.fromkeys(x.strip()[:160] for x in out.splitlines() if x.startswith('E ') or any(x.startswith(f+':') for f in files)))[:7] or [out[-450:]]
        passed=report['summary'].get('passed',0)
        return dict(complete=bool(tests) and not (collections or lost or syntax) and r.returncode in (0,1),exit=r.returncode,passed=passed,collected=report['summary']['collected'],executed=len(tests),collection_errors=len(collections),errors=errors,targets=sorted(targets),failed_ids=failures[:6])

def run(root,base,src,test,stage,planned):
    root=P(root).resolve()
    home=root.parent/'.pb179'
    home.mkdir(exist_ok=True)
    folder=home/('%03d'%len(list(home.glob('[0-9]*'))))
    folder.mkdir()
    files=capture(root,src)
    (folder/'source.json').write_text(json.dumps(files))
    raw=probe(root,base,src,test,files,folder)
    raw['sha']=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()
    raw['snapshot']=folder.name
    (folder/'result.json').write_text(json.dumps(raw))
    return decide(root,src,stage,planned,home,folder,raw)

def decide(root,src,stage,planned,home,folder,raw):
    manager=stage not in ('round1','round2')
    latest=home/'latest'
    best=home/'best'
    verify=root.parent/'.pb179-verify-only'
    baseline=best if manager and best.exists() else latest
    chosen=raw
    reason=''
    delta={}
    if baseline.exists():
        old=home/baseline.read_text()
        prev=json.loads((old/'result.json').read_text())
        if prev['complete']:
            if not raw['complete']:
                reason='lost collection or invalid source'
            else:
                before=json.loads((old/'cases.json').read_text())['cases']
                after=json.loads((folder/'cases.json').read_text())['cases']
                if before.keys()-after.keys():
                    reason='missing test IDs'
                if manager:
                    lost=sorted(k for k in before if before[k]=='passed' and after.get(k)!='passed')
                    gained=sorted(k for k in after if after[k]=='passed' and before.get(k)!='passed')
                    delta=dict(previous=prev['passed'],candidate=raw['passed'],lost=len(lost),
                               gained=len(gained),lost_ids=lost[:6],gained_ids=gained[:3])
                    if not reason and (raw['passed']<prev['passed'] or
                            (lost and raw['passed']==prev['passed'])):
                        reason='manager regression'
            if verify.exists() and prev['sha']!=raw['sha']:
                reason='verification-only phase modified source'
            if reason:
                restore(root,src,json.loads((old/'source.json').read_text()))
                chosen=prev
    atomic(latest,chosen['snapshot'])
    # Keep the worker comparison unchanged. Start manager selection at round 2.
    if stage!='round1' and chosen['complete']:
        atomic(best,chosen['snapshot'])
    atomic(root.parent/'.pb179-scope',json.dumps(sorted(set(planned+chosen['targets']))))
    if stage=='repair':
        if chosen['complete'] and not reason and not delta.get('lost'):
            verify.touch()
        else:
            verify.unlink(missing_ok=True)
    return dict(stage=stage,raw=raw,effective=chosen,rollback=reason,delta=delta,
                best=best.read_text() if best.exists() else None,verify_only=verify.exists())

if __name__=='__main__':
 print(json.dumps(run(*sys.argv[1:-1],json.loads(sys.argv[-1]))))
