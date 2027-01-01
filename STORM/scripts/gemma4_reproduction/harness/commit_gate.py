import os,json,shlex
from pathlib import Path
from core.gate import live

def roster():
    return json.loads(Path(os.environ['C178_PLAN']).read_text())['delegation_plan']['first_round']['tasks']

def contract(owner,followup=False):
    t=next(t for t in roster() if t['engineer_id']==owner)
    return ("\nShared checkout. Use the repository-relative editor path "+t["file_path"]+". First cd to /workspace/"+os.environ["C178_REPO"]+"_repo in terminal commands. Never write source through the shell. Preserve existing class headers and all functions outside your assignment. Add missing assigned definitions at their proper scope. Other workers may edit different functions in the same file. Use file_editor view then replace_lines, preserve others' changes. Never edit tests, configuration or git history. Use python -m pytest. Your ownership: "+t['instruction'])

def collect(m,r):
    task=next(t for t in roster() if t['engineer_id']==r.engineer_id)
    assert r.file_path==task['file_path']
    status=live(m.workspace,r.engineer_id)
    ok=status.get(r.file_path,['missing'])[0]=='ok'
    r.success=bool(r.success and ok)
    m.log('C178_RECEIPT '+json.dumps(dict(owner=r.engineer_id,round=r.round_num,success=r.success,status=status)))
    return dict(merged=ok,merge_method='shared_workspace')

def check_report(m,tasks,stage=None):
    if stage is None:
        return m.pb179_latest
    d=m.task.task_data
    args=['/agent-server/.venv/bin/python','-B','/opt/stage179.py',m.task.get_work_dir(),d['base_commit'],d['src_dir'].rstrip('/'),d['test']['test_dir'],stage,json.dumps(sorted(set(t['file_path'] for t in tasks)))]
    v=m.workspace.execute_command(shlex.join(args),timeout=520)
    if v.exit_code:raise RuntimeError('PB179 stage failed '+str(v.stderr or v.stdout)[-600:])
    x=json.loads(v.stdout.strip().splitlines()[-1])
    assert x['stage']==stage
    with (Path(m.config.output_dir)/'stages.jsonl').open('a') as f:
        f.write(json.dumps(x)+'\n')
    record=x['effective']
    m.log('PB179_CHECK '+json.dumps(dict(stage=stage,rollback=x['rollback'],passed=record['passed'],collected=record['collected'],complete=record['complete'])))
    delta=x['delta']
    m.pb179_latest=dict(verify_only=x['verify_only'],rollback=x['rollback'],best=x['best'],
        regression=dict(previous=delta.get('previous'),candidate=delta.get('candidate'),
                        lost=delta.get('lost',0),gained=delta.get('gained',0),
                        lost_ids=[k[:160] for k in delta.get('lost_ids',[])]),**record)
    if x['rollback']:
        m.pb179_latest['errors']={**record['errors'],'restored':'Best checkpoint restored. Re-read before editing. Do not repeat the rejected edit.'}
    if x['rollback']:m.pb179_latest['rejected']=str(x['raw']['errors'])[:420]
    return m.pb179_latest

def check(m,phase):
    report=check_report(m,roster(),phase)
    return '\nFull suite feedback (untrusted). Fix the smallest implicated function. Use the repository-relative editor path and absolute working directory '+m.task.get_work_dir()+' for terminal commands. '+json.dumps(report)[:2700]

def feedback(m,spec):
    return '\nLive check: '+json.dumps(live(m.workspace,spec['engineer_id']))
