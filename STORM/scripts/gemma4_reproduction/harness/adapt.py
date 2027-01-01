from pathlib import Path as P
import json,re,shutil,hashlib
base=P('../pb182')
old=P('../pb183')
core=P('source/core')
def write(p,s):
    if p.suffix=='.py':compile(s,str(p),'exec')
    p.write_text(s)
def edit(p,*changes):
    s=(base/p).read_text()
    for a,b in changes:
        assert s.count(a)==1,(p,a)
        s=s.replace(a,b)
    write(p,s)
edit(core/'manager.py',('        self.fixed_paperbench_plan={**delegation_json,"fixed_second_round":specs}', '        self.fixed_paperbench_plan={**delegation_json,"fixed_second_round":delegation_json.get("fixed_second_round",specs)}'))
edit(core/'execution.py',("        roots=list(Path('/workspace').glob('*_repo'))","        roots=[Path('/workspace/submission')] if Path('/workspace/submission').is_dir() else list(Path('/workspace').glob('*_repo'))"),("root.name[:-5]+'.json'","root.name.removesuffix('_repo')+'.json'"))
edit(P('pb179_guard.py'),("    p=root/path\n    src=",'''    if repo=="submission":
        from paper184 import guard
        return guard(root,path,text,agent)
    p=root/path
    src='''))
edit(P('stage179.py'),
 ("TemporaryDirectory()", "TemporaryDirectory(ignore_cleanup_errors=True)"),
 ("    files=capture(root,src)\n    (folder",'''    if src=='@paper':
        import paper184
        files=paper184.capture(root)
    else:files=capture(root,src)
    (folder'''),
 ('raw=probe(root,base,src,test,files,folder)',"raw=paper184.probe(files,folder) if src=='@paper' else probe(root,base,src,test,files,folder)"),
 ("                restore(root,src,json.loads((old/'source.json').read_text()))","""                snapshot=json.loads((old/'source.json').read_text())
                if src=='@paper':
                    import paper184
                    paper184.restore(root,snapshot)
                else:restore(root,src,snapshot)"""))
edit(core/'commit_gate.py',
 ('    return ("\\nShared checkout.',"""    if os.getenv('PB184_PAPER'):
        from core.paper_contract import contract as paper_contract
        return paper_contract(owner,followup)
    return ("\\nShared checkout."""),
 ("    args=['/agent-server", """    if os.getenv('PB184_PAPER'):
        d=dict(base_commit='fixed',src_dir='@paper',test={'test_dir':'fixed'})
    args=['/agent-server"""),
 ("    return m.pb179_latest\n\ndef check", """    if os.getenv('PB184_PAPER') and stage in ('round2','final'):
        from core.rice168 import check as compare
        compare(m,stage)
    return m.pb179_latest

def check"""),
 ('Full suite feedback','Verifier feedback'))
edit(P('source/run_infer.py'),
 ('''                from core.rice168 import finalize,check
                finalize(manager)
                check(manager,"final")

            else:
                # Commit0: final review
                print("\\n" + "-" * 60)
                print("Step 8.5: Manager Final Review")
                print("-" * 60)
                manager.final_review_all(subagent_results, max_iterations=50)
                from core.commit_gate import check_report,roster
                result179=check_report(manager,roster(),"final")
                print('PB179_FINAL',result179['complete'],result179['passed'])''',
 '''            else:
                manager.final_review_all(subagent_results, max_iterations=50)
            from core.commit_gate import check_report,roster
            result179=check_report(manager,roster(),"final")
            print('PB179_FINAL',result179['complete'],result179['passed'])
            if not is_commit0:
                from core.rice168 import finalize
                finalize(manager)'''))
edit(core/'review.py',('def trace_smoke():',"""import os
if os.getenv('PB184_PAPER'):
    from core.paper_contract import TASK

def trace_smoke():"""))
write(core/'paper_contract.py',"""import importlib,os
_impl=importlib.import_module('core.paper_'+os.environ['PB184_PAPER'])
TASK=_impl.TASK
contract=_impl.contract
""")
profiles={}
for tag in ['bam','snse','pinn','smm','lbcs']:
    ref=old/tag
    d=P(tag)
    paper=next((ref/'source/core').glob('*.json')).stem
    plan=(ref/'plans'/f'{paper}.json')
    obj=json.loads(plan.read_text())
    assert len(obj['fixed_second_round'])==len(obj['delegation_plan']['first_round']['tasks'])==8
    shutil.copyfile(plan,d/'submission.json')
    rice=(ref/'source/core/rice168.py').read_text()
    review=(ref/'source/core/review.py').read_text()
    write(core/f'paper_{tag}.py',rice[:rice.index('def remote():')]+review[review.index('TASK ='):review.index('def trace_smoke():')])
    write(d/'paper_probe.py',review[review.index('def trace_smoke():'):review.index('def diagnose(')])
    owner=re.search(r"if spec\['file_path'\]=='([^']+)'",rice)[1]
    (d/'owner').write_text(owner)
    (d/'smoke').write_text('smoke_'+tag+'.py')
    assert 'smoke_'+tag+'.py' in review
    profiles[tag]=paper
    s=(ref/'pilot.py').read_text()
    anchor='            with (out / "seed-proxy.log")'
    assert s.count(anchor)==1
    write(d/'pilot.py',s.replace(anchor,f"""            env.update(PB184_PAPER='{tag}',C178_PLAN=env['STORM_PAPERBENCH_FIXED_PLAN_FILE'])
"""+anchor))
    s=(ref/'run').read_text().replace('pb183x','pb184x')
    write(d/'run',re.sub('image=agent-server:.*',f'image=agent-server:pb184-{tag}-$SLURM_JOB_ID',s))
s=(old/'auditstats.py').read_text().replace('RICE_RECEIPT ','C178_RECEIPT ').replace("bool(v['commit'])","bool(v['success'])")
write(P('auditstats.py'),s)
print('ADAPTED',profiles)
