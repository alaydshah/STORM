"""Exercise the exact production save method without GPU or SDK initialization."""
import ast
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import pytest

def method():
    tree=ast.parse((Path(__file__).parents[1]/'core/manager.py').read_text())
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef)and n.name=='Manager')
    fn=next(n for n in cls.body if isinstance(n,ast.FunctionDef)and n.name=='save_events')
    ns={'datetime':datetime,'serialize_event':lambda e,i:{'id':e.id,'timestamp':e.timestamp}}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'production-manager-save-events','exec'),ns)
    return ns['save_events']

def fixture(events):
    rows=[]
    logger=SimpleNamespace(log_agent_event=lambda agent,row:rows.append(dict(row)))
    obj=SimpleNamespace(conversation=SimpleNamespace(state=SimpleNamespace(events=events)),output_logger=logger,log=lambda _:None)
    return obj,rows

class DelayedEvents(list):
    def __init__(self):super().__init__([SimpleNamespace(id='a',timestamp='2026-01-01')]);self.calls=0
    def reconcile(self):
        self.calls+=1
        self[:]=[SimpleNamespace(id=k,timestamp='2026-01-01')for k in ['a','b','c']]

def test_missing_websocket_events_are_saved():
    events=DelayedEvents();obj,rows=fixture(events);method()(obj,'scan')
    assert events.calls==1 and [r['id']for r in rows]==['a','b','c']

def test_phase_offset_applies_after_server_sync():
    events=DelayedEvents();obj,rows=fixture(events);method()(obj,'review',1)
    assert [r['id']for r in rows]==['b','c']

def test_local_events_need_no_remote_sync():
    obj,rows=fixture([SimpleNamespace(id='local',timestamp='2026-01-01')]);method()(obj,'scan')
    assert [r['id']for r in rows]==['local']

def test_sync_failure_is_not_logged_as_complete():
    class Broken(DelayedEvents):
        def reconcile(self):raise RuntimeError('synthetic sync failure')
    obj,rows=fixture(Broken())
    with pytest.raises(RuntimeError):method()(obj,'scan')
    assert rows==[]
