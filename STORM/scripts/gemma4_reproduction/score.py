import json,tarfile,subprocess,sys,os,shutil,tempfile
from pathlib import Path as P
repo,dirname=sys.argv[1:]
out=P(dirname).resolve()
row=json.load(open('repos.json'))[repo]
src=row['src_dir']
test=row['test']['test_dir']
assert (out/'rollout.exit').read_text().strip()=='0'
assert json.loads((out/'delegations.json').read_text())==json.load(open('plans/'+repo+'.json'))
logs=(out/'rollout.log').read_text()
workers=json.load(open('plans/'+repo+'.json'))['delegation_plan']['first_round']['num_agents']
assert logs.count('Fixed round-2 dispatch:')>=workers and 'PB174_GATE' in logs and 'PB172_RESULT' in logs
assert 'STATE174 engineer_' in (out/'seed-proxy.log').read_text()
with tempfile.TemporaryDirectory(dir=os.environ['root']) as tmp:
 root=P(tmp)/'repo'
 shutil.copytree(P('input')/repo,root)
 shutil.rmtree(root/src)
 with tarfile.open(out/'final_repo'/(repo+'.tar.gz')) as tar:
  for entry in tar:
   if not entry.isfile() or not entry.name.endswith('.py'):continue
   path=P(entry.name)
   assert path.parts[0]==repo+'_repo' and '..' not in path.parts and not path.is_absolute()
   name=path.relative_to(repo+'_repo')
   assert name.is_relative_to(src) and entry.size<5_000_000
   dst=root/name;dst.parent.mkdir(exist_ok=True,parents=True)
   dst.write_bytes(tar.extractfile(entry).read())
 cmd=['docker','run','--rm','--network','none','--cap-drop=ALL','--security-opt=no-new-privileges','--memory=5g','--cpus=3','--pids-limit=256','--user',f'{os.getuid()}:{os.getgid()}','-e','HOME=/tmp','-e','PYTHONPATH=/case/src:/case','-v',f'{root}:/case','-w','/case','--entrypoint','timeout',os.environ['GEMMA4_AGENT_IMAGE'],'480','python','-m','pytest','--json-report','--json-report-file=report.json','--continue-on-collection-errors',test]
 with (out/'clean-tests.txt').open('wb') as f:r=subprocess.run(cmd,stdout=f,stderr=subprocess.STDOUT)
 if r.returncode==4 and 'ImportError while loading conftest' in (out/'clean-tests.txt').read_text(errors='replace'):
  (out/'clean-report.json').write_text(json.dumps(dict(exitcode=4,summary=dict(collected=0,passed=0,error=1),collectors=[dict(outcome='failed',nodeid='conftest')],source='pytest conftest import failure before report creation')))
  print('CLEAN collection blocked by conftest')
  sys.exit(0)
 assert r.returncode in (0,1,2,5),r.returncode
 assert not (root/'report.json').is_symlink()
 shutil.copyfile(root/'report.json',out/'clean-report.json')
 data=json.loads((out/'clean-report.json').read_text())
 print('CLEAN',data['summary'],flush=True)
 print('AGENT',json.loads((out/'report.json').read_text() or '{}').get('summary','missing'),flush=True)
