import asyncio,tempfile,threading
from pathlib import Path
from openhands.tools.file_editor.definition import FileEditorAction
from openhands.agent_server.multiagent_sync.mgr_tools import ManagerBackedFileEditorExecutor
from openhands.agent_server.multiagent_sync.manager import Manager
from pb179_guard import *
with tempfile.TemporaryDirectory() as tmp:
 root=Path(tmp)/'cachetools_repo'
 path='src/cachetools/keys.py'
 target=root/path
 target.parent.mkdir(parents=True)
 target.write_text('def hashkey(*args):\n    pass\ndef methodkey(self):\n    pass\ndef typedkey(*args):\n    pass\n')
 (root.parent/'.pb179-scope').write_text(json.dumps([path]))
 loop=asyncio.new_event_loop()
 t=threading.Thread(target=loop.run_forever,daemon=True);t.start()
 m=Manager(str(root))
 a,b=[ManagerBackedFileEditorExecutor(m,k,loop,conflict_mode='brief') for k in ['manager','engineer_6']]
 def call(w,cmd='view',fail=False,variant=path,**kw):
    before=target.read_bytes()
    result=w(FileEditorAction(command=cmd,path=variant,**kw))
    assert bool(result.is_error)==fail,str(result)[:450]
    if fail:assert before==target.read_bytes() and 'unexpected error' not in str(result),str(result)[:450]
    return str(result)
 call(a,variant='cachetools_repo/'+path)
 call(a,'replace_lines',True,start=1,end=4,new_str='')
 call(a,variant='/workspace/cachetools_repo/'+path)
 call(a,'replace_lines',True,start=2,end=2,new_str='')
 call(a);call(b)
 call(b,'replace_lines',True,start=6,end=6,new_str='    return 2')
 call(b)
 call(a,'replace_lines',start=2,end=2,new_str='    return 1')
 call(b,'replace_lines',True,start=2,end=2,new_str='    return 2')
 call(a);call(a,'str_replace',True,old_str='    return 1',new_str='')
 call(a);call(a,'insert',True,insert_line=0,new_str='    if True:')
 (root.parent/'.pb179-verify-only').touch()
 call(a);call(a,'replace_lines',True,start=2,end=2,new_str='    return 3')
 assert 'return 1' in target.read_text()
 loop.call_soon_threadsafe(loop.stop);t.join();loop.close()
 print('EDITOR_TESTS_OK')
