import subprocess,tempfile
from pathlib import Path as P
from stage179 import run
with tempfile.TemporaryDirectory() as tmp:
    root=P(tmp)/'cachetools_repo'
    src='src/cachetools'
    q=root/src
    q.mkdir(parents=True)
    f=q/'keys.py'
    (q/'__init__.py').write_text('from .keys import hashkey\n')
    def edit(n):f.write_text('def hashkey(): return '+str(n)+'\n')
    edit(1)
    (root/'tests').mkdir()
    (root/'tests/test_a.py').write_text('from cachetools import hashkey\ndef test_a():assert hashkey()>=1\ndef test_b():assert hashkey()>=2\ndef test_c():assert hashkey()>=3\n')
    def git(*a):subprocess.run(['git',*a],cwd=root,check=True,stdout=subprocess.DEVNULL)
    git('init','-q');git('add','.');git('-c','user.name=test','-c','user.email=test@example.org','commit','-qm','base')
    def step(stage):return run(root,'HEAD',src,'tests',stage,[])
    assert step('round1')['effective']['passed']==1
    f.write_text('a=1\n')
    assert step('round2')['rollback']
    edit(2)
    assert step('integration')['effective']['passed']==2
    edit(0)
    x=step('repair')
    assert x['rollback']=='manager regression' and x['delta']['lost']==2 and not x['verify_only'],x
    assert 'return 2' in f.read_text()
    edit(3)
    assert step('final repair')['effective']['passed']==3
    edit(1)
    assert step('final')['effective']['passed']==3
    assert 'return 3' in f.read_text()
    assert step('repair')['verify_only']
    edit(0)
    assert step('final repair')['rollback'].startswith('verification-only')
    assert step('final')['effective']['passed']==3
    print('ROLLBACK_OK')
