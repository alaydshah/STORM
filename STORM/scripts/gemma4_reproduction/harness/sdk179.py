from pathlib import Path
import sys
root=Path(sys.argv[1])/'openhands/agent_server/multiagent_sync'
p=root/'manager.py'
s=p.read_text()
assert s.count('full.write_text(content)')==2
s=s.replace('full.write_text(content)','__import__("pb179_guard").guarded_write(self.workspace,path,content,agent_id)')
s=s.replace('            # --- All checks passed -> write ---','''            if self._hash(full.read_text())!=state.content_hash:
                raise __import__("pb179_guard").Rejected("Checkpoint changed. View file again.")
            # --- All checks passed -> write ---''')
s=s.replace('            logger.info(f"{LOG_PREFIX} {agent_id} reads', '''            if state.content_hash!=self._hash(content):
                state.version+=1
                state.content_hash=self._hash(content)
                state.last_modified_by="checkpoint"
            logger.info(f"{LOG_PREFIX} {agent_id} reads''')
assert 'last_modified_by="checkpoint"' in s
compile(s,str(p),'exec');p.write_text(s)
p=root/'mgr_tools.py';s=p.read_text()
i=s.index('        p = Path(path)',s.index('def _normalize_path'))
s=s[:i]+'''        path=__import__("pb179_guard").normalize(self._manager.workspace,path)
'''+s[i:]
i=s.index('        except FileNotFoundError as e:',s.index('cmd = action.command'))
s=s[:i]+'''        except __import__("pb179_guard").Rejected as exc:
            return self._reject(action,"PB179 rejected. No write. "+str(exc))
'''+s[i:]
compile(s,str(p),'exec');p.write_text(s)
