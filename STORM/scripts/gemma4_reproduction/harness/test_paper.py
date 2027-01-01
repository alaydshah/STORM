from pathlib import Path as P
import json, tempfile, os
from stage179 import run
from paper184 import plan,guard,Rejected
from pb174_state import files
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    root=P(tmp)/'submission'
    root.mkdir()
    items=plan()
    calls=[]
    for t in items:
        p=root/t['file_path']
        p.parent.mkdir(parents=True,exist_ok=True)
        if p.suffix=='.sh':
            p.write_text('#!/bin/bash\npython3 -V\n')
            p.chmod(0o755)
        else:
            src=''.join('def '+name+'(): return 1\n' for name in t['functions_to_implement'])
            p.write_text(src)
            calls.append('import importlib\nassert importlib.import_module('+repr(t['file_path'][:-3].replace('/','.'))+').'+t['functions_to_implement'][0]+'()==1\n')
        guard(root,t['file_path'],p.read_text(),t['engineer_id'])
        assert files(t['engineer_id'],root)[t['file_path']][0]=='ok'
    try:guard(root,items[1]['file_path'],'x=2',items[0]['engineer_id'])
    except Rejected:pass
    else:raise AssertionError('ownership')
    smoke=root/P('/opt/smoke').read_text().strip()
    def step(stage):return run(root,'fixed','@paper','fixed',stage,[])
    a=step('round1')
    assert a['raw']['passed']==10,a
    smoke.write_text(''.join(calls[:2]))
    b=step('round2')
    assert b['raw']['passed']==11 and b['raw']['evidence'],b
    f=root/items[0]['file_path']
    orig=f.read_bytes()
    f.write_text('raise ImportError()\n')
    shell=root/'reproduce.sh'
    shell.chmod(0o644)
    extra=root/'extra.py'
    extra.write_text('x=0')
    x=step('integration')
    assert x['rollback']=='manager regression' and x['delta']['lost']>=2 and f.read_bytes()==orig and not extra.exists() and os.access(shell,os.X_OK),x
    assert step('repair')['verify_only']
    try:guard(root,items[0]['file_path'],'x=3','manager')
    except Rejected:pass
    else:raise AssertionError('manager verification')
    smoke.write_text('assert False')
    assert step('final repair')['rollback'].startswith('verification-only')
    assert step('final')['effective']['passed']==11
    print('PAPER_ROLLBACK_OK')
