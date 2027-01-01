"""Run from pb181, without inference or extra model calls."""
import sys,types,json
from types import SimpleNamespace as NS
sys.path.insert(0,'source')
sys.modules['core.gate']=NS(live=lambda *a:{},reasons=lambda *a:[])
sys.modules['core.utils']=NS(_assistant_response_texts=lambda *a:[])
from core.review import review
class Mock:
    max_iteration_per_run=50
    def __init__(self):
        self.state=NS(events=[])
        self.calls=[]
    def send_message(self,s):
        self.calls.append((self.max_iteration_per_run,s))
    def run(self):
        self.state.events.extend([0]*self.max_iteration_per_run)
        raise RuntimeError('MaxIterationsReached')
for failure in (True,False):
    conv=Mock()
    manager=NS(workspace=None,conversation=conv,log=lambda *a:None)
    def probe(manager,tasks,stage=None):
        rejected=failure and stage=='repair'
        return dict(complete=True,errors={'failed':['t']},rollback='manager regression' if rejected else '',
            regression=dict(lost=int(rejected),lost_ids=['test_cache_wrap'] if rejected else []),
            verify_only=stage=='repair' and not rejected)
    review(manager,'start',50,len,[],probe=probe)
    assert [n for n,_ in conv.calls]==[30,14,6]
    assert len(conv.state.events)==50
    final=conv.calls[-1][1]
    if failure:
        assert 'restored' in final and 'test_cache_wrap' in final and 'Verification only' not in final
    else:assert 'Verification only' in final
print('MANAGER_FEEDBACK_BUDGET_OK')
