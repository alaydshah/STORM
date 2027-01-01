"""Commit0 source guards. Runs under the SDK's per-file write lock."""
import ast,json,os,tempfile,re,subprocess
from pathlib import Path
from functools import lru_cache
class Rejected(ValueError): pass
@lru_cache(None)
def roster(repo):
    return json.loads(Path(__file__).with_name(repo+'.json').read_text())['delegation_plan']['first_round']['tasks']
def normalize(root,path):
    root=Path(root)
    path=str(path)
    for prefix in (str(root)+'/', '/workspace/'+root.name+'/',root.name+'/', './'+root.name+'/'):
        if path.startswith(prefix):return path[len(prefix):]
    return path
def defs(text,name):
    tree=ast.parse(text,filename=name,feature_version=(3,10))
    compile(tree,name,'exec')
    out={}
    def visit(nodes,prefix=''):
        for n in nodes:
            if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)):
                key=prefix+n.name
                out.setdefault(key,[]).append(n)
                if isinstance(n,ast.ClassDef):visit(n.body,key+'.')
    visit(tree.body)
    return out
def atomic(path,text):
    path.parent.mkdir(exist_ok=True,parents=True)
    mode=path.stat().st_mode & 0o777 if path.exists() else 0o644
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,mode='w') as f:
        f.write(text)
    try:
        os.chmod(f.name,mode)
        os.replace(f.name,path)
    finally:Path(f.name).unlink(missing_ok=True)
def protected_body(nodes, assigned, prefix=''):
    """Keep non-owned definitions and class structure intact during worker edits."""
    for node in nodes:
        if isinstance(node,ast.ClassDef):
            key=prefix+node.name
            yield key,ast.dump(ast.ClassDef(name=node.name,bases=node.bases,
                keywords=node.keywords,body=[],decorator_list=node.decorator_list,
                **({'type_params':node.type_params} if hasattr(node,'type_params') else {})))
            yield from protected_body(node.body,assigned,key+'.')
        elif isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            key=prefix+node.name
            if key not in assigned:
                yield key,ast.dump(node)

def shadows(body,names):
    """Detect direct assignments, imports or deletions hiding existing definitions."""
    for n in body:
        if isinstance(n,ast.ClassDef):
            for k in shadows(n.body,{s[len(n.name)+1:] for s in names if s.startswith(n.name+'.')}):
                yield n.name+'.'+k
        elif isinstance(n,(ast.Import,ast.ImportFrom)):
            for alias in n.names:
                key=alias.asname or alias.name.split('.')[0]
                if key in names:yield key
        elif isinstance(n,(ast.Assign,ast.AugAssign,ast.AnnAssign,ast.Delete)):
            if isinstance(n,ast.AnnAssign) and n.value is None:continue
            for target in getattr(n,'targets',[]) or [n.target]:
                for sub in ast.walk(target):
                    if isinstance(sub,ast.Name) and isinstance(sub.ctx,(ast.Store,ast.Del)) and sub.id in names:
                        yield sub.id

def protect(current,text,old,new,mine,worker):
    from collections import Counter
    before=ast.parse(current).body if old else []
    after=ast.parse(text).body
    hidden=Counter(shadows(after,set(new)))-Counter(shadows(before,set(old)))
    if hidden:raise Rejected('Do not shadow or delete '+next(iter(hidden)))
    if worker:
        assigned={k for t in mine for k in t['functions_to_implement']}
        changed=Counter(protected_body(before,assigned))-Counter(protected_body(after,assigned))
        if changed:
            key=next(iter(changed))[0]
            raise Rejected('Preserve '+key+'. Edit only '+', '.join(sorted(assigned))+'. View the latest file first.')

def validate(root,path,text,agent):
    root=Path(root).resolve()
    repo=root.name.removesuffix('_repo')
    p=root/path
    src='src/cachetools' if repo=='cachetools' else repo
    if not p.resolve().is_relative_to(root/src) or p.suffix!='.py' or p.is_symlink() or p.resolve()!=p or '..' in Path(path).parts:
        raise Rejected('Only Python library files under '+src+' may change.')
    worker=agent.startswith('engineer_')
    tasks=roster(repo)
    mine=[t for t in tasks if t['engineer_id']==agent and t['file_path']==path]
    if worker and not mine:raise Rejected('Use your assigned file only: '+', '.join(t['file_path'] for t in tasks if t['engineer_id']==agent))
    if not worker and (root.parent/'.pb179-verify-only').exists():
        raise Rejected('Verification phase. Run targeted tests and report remaining failures.')
    current=p.read_text() if p.exists() else ''
    try:old=defs(current,path)
    except (SyntaxError,ValueError):old={}
    try:new=defs(text,path)
    except (SyntaxError,ValueError) as e:raise Rejected('Invalid Python: '+str(e)) from e
    missing=[k for k in old if len(new.get(k,[]))<len(old[k])]
    if missing:raise Rejected('Would remove definitions: '+', '.join(missing[:8]))
    if any(len(v)>max(1,len(old.get(k,[]))) for k,v in new.items()):
        raise Rejected('Duplicate definition. Edit the existing function.')
    if worker:
        for t in tasks:
            if t['file_path']!=path or t['engineer_id']==agent:continue
            for k in t['functions_to_implement']:
                if [ast.dump(n) for n in old.get(k,[])]!=[ast.dump(n) for n in new.get(k,[])]:
                    raise Rejected(k+' belongs to '+t['engineer_id']+'. Re-read the current file.')
    protect(current,text,old,new,mine,worker)
    if not worker:
        paths=json.loads((root.parent/'.pb179-scope').read_text()) if (root.parent/'.pb179-scope').exists() else []
        if path not in paths:raise Rejected('Focus on source files implicated in failing tests: '+', '.join(paths))
    if os.path.exists('/opt/taskpy/bin/python'):
        r=subprocess.run(['/opt/taskpy/bin/python','-I','-c','import sys;compile(sys.stdin.read(),"<edit>","exec")'],input=text,text=True,capture_output=True,timeout=8)
        if r.returncode:raise Rejected(r.stderr[-350:])
def guarded_write(root,path,text,agent):
    validate(root,path,text,agent)
    atomic(Path(root)/path,text)
