"""Adapter for the fixed PaperBench plan. Executes only inside the task container."""
import os, json, shutil, subprocess, tempfile, inspect, signal, sys, stat, base64
from pathlib import Path as P
from pb174_state import inspect_file
from pb179_guard import Rejected, atomic
from paper_probe import workspace_probe, trace_smoke
def plan():
    return json.loads(P('/opt/submission.json').read_text())['delegation_plan']['first_round']['tasks']

def guard(root,path,text,agent):
    p=root/path
    if p.resolve()!=p or not p.is_relative_to(root) or p.is_symlink() or '.git' in p.parts or '..' in p.parts:
        raise Rejected('Unsafe submission path')
    if agent.startswith('engineer_'):
        own=[t['file_path'] for t in plan() if t['engineer_id']==agent]
        if P('/opt/owner').read_text().strip() in own:own.append(P('/opt/smoke').read_text().strip())
        if path not in own:raise Rejected('Use assigned files '+str(own))
    elif (root.parent/'.pb179-verify-only').exists():
        raise Rejected('Verification only. Run checks without editing.')
    if p.suffix=='.py':
        try:compile(text,path,'exec')
        except (ValueError,SyntaxError) as exc:raise Rejected(str(exc))
    if p.suffix=='.sh':
        r=subprocess.run(['bash','-n'],input=text,capture_output=True,text=True,timeout=5)
        if r.returncode:raise Rejected(r.stderr[:300])

def capture(root):
    files={}
    # Match the Code-Dev archive size limit. Keep auxiliary source, scripts, configs and modes.
    for d,dirs,names in os.walk(root):
        dirs[:]=[n for n in dirs if n not in {'.git','__pycache__','.pytest_cache','.venv'}]
        for n in names:
            p=P(d)/n
            if p.is_symlink() or not p.is_file() or p.stat().st_size>10*1024*1024:continue
            if p.suffix in {'.pyc','.pyo'}:continue
            files[str(p.relative_to(root))]=[stat.S_IMODE(p.stat().st_mode)&0o777,base64.b64encode(p.read_bytes()).decode()]
    return files

def restore(root,files):
    for name in set(capture(root))-files.keys():(root/name).unlink()
    for name,(mode,content) in files.items():
        p=root/name
        if not p.resolve().is_relative_to(root) or p.resolve()!=p:raise ValueError(name)
        p.parent.mkdir(parents=True,exist_ok=True)
        b=base64.b64decode(content)
        if not p.exists() or p.read_bytes()!=b:
            with tempfile.NamedTemporaryFile(dir=p.parent,delete=False) as tmp:tmp.write(b)
            os.replace(tmp.name,p)
        p.chmod(mode)
    assert capture(root)==files

def probe(files,where):
    tasks=plan()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work=P(tmp)
        restore(work,files)
        checks={}
        errors={}
        for t in tasks:
            name=t['file_path']
            reason=inspect_file(work,t)[0]
            checks[name]=reason=='ok'
            if reason!='ok':errors[name]=reason
        args=json.dumps([tasks,inspect.getsource(trace_smoke)+'\ntrace_smoke()'])
        cmd=['python3','-B','-c',inspect.getsource(workspace_probe)+'\nworkspace_probe()',args]
        result=subprocess.run(cmd,cwd=work,capture_output=True,text=True,timeout=100)
        if result.returncode:raise RuntimeError(result.stderr[-350:])
        r=json.loads(result.stdout.strip().splitlines()[-1])
        errors.update(r['errors'])
        checks['joint_import']=not any(k in r['errors'] for k in ['imports',*checks])
        checks['two_module_smoke']=bool(r['evidence'])
        smoke=P('/opt/smoke').read_text().strip()
        shell=work/'reproduce.sh'
        checks['reproduce_executable']=bool(checks.get('reproduce.sh') and os.access(shell,os.X_OK))
        if not checks['reproduce_executable']:errors['executable']='Ensure reproduce.sh exists and is executable.'
        cases={k:'passed' if v else 'failed' for k,v in checks.items()}
        (where/'cases.json').write_text(json.dumps(dict(cases=cases)))
        failed=[k for k,v in checks.items() if not v]
        return dict(complete=True,passed=sum(checks.values()),collected=len(checks),exit=int(bool(failed)),
                    errors=errors,evidence=r['evidence'],targets=sorted(set([smoke]+[t['file_path'] for t in tasks])),
                    failed_ids=failed)
