from types import SimpleNamespace as NS
from agentic_kv.native import extension
x=extension()
resolve=lambda seq,*a:seq
o=NS(gemma_published={2:1},hash_block_size=32,null_block=None,gemma_bank_first=True)
native=lambda **kw: (([1]*6,),192)
finder=x.finder(native,resolve)
def lookup():return finder(block_pool=o,drop_eagle_block=False,block_hashes=[1,2,3,4,5,6],max_length=192)
assert lookup()[1]==64
o.gemma_bank_first=False
assert lookup()[1]==192
o.gemma_published={}
o.gemma_bank_first=True
assert lookup()[1]==192
running,sessions={},{}
matcher=x.matcher({},resolve,32,{},True,running,sessions)
def req(r,s='a'):return NS(session_id=s,request_id=r,block_hashes=[1,2])
assert matcher(req('a1'),0)==(0,False)
assert matcher(req('a1'),0)==(0,False)
assert matcher(req('a2'),0)==(None,False)
assert matcher(req('b1','b'),0)==(0,False)
print('POLICY_OK')
