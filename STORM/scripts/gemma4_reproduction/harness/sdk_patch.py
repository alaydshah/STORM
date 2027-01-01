from pathlib import Path
import sys
root=Path(sys.argv[1])/'openhands'
def replace(s,a,b):
 assert s.count(a)==1,a
 return s.replace(a,b)
p=root/'agent_server/multiagent_sync/mgr_tools.py'
s=p.read_text()
s=replace(s,'        if action.new_str is None or None in (a,b,version):','''        if version is None:version=self._views[rel][0]
        if action.new_str is None or None in (a,b,version):''')
s=replace(s,'                if cmd=="replace_lines":','''                if cmd=="create" and rel in self._read_versions and self._read_content.get(rel)=="" and self._read_versions[rel]>0 and action.file_text:
                    seen=self._read_versions[rel]
                    out=self._run_sync(self._manager.write_file(self._agent_id,rel,action.file_text,
                        expected_version=seen,snapshot=dict(self._read_versions),base_content="",strict_range=True))
                    if not out.success:return self._conflict_observation(action,out,"create")
                    self._read_versions[rel]=out.new_version
                    self._read_content[rel]=out.current_content
                    self._views.pop(rel,None)
                    return FileEditorObservation(content=[_text_content(f"File created successfully at: {rel} (v{out.new_version})")],
                              command="create",path=action.path,prev_exist=False,new_content=action.file_text)
                if cmd=="replace_lines":''')
s=replace(s,'Supply path, version N from vN, start and end inclusive, and new_str.', 'Supply path, start, end inclusive and new_str. Omit version to use last view. For empty files use view then create with file_text.')
s=s.replace('Use replace_lines version={resp.version} within this view','Use replace_lines(start,end,new_str) within this view')
compile(s,str(p),'exec');p.write_text(s)
p=root/'tools/file_editor/definition.py'
p.write_text(p.read_text().replace('required for replace_lines','optional, defaults to latest view'))
p=root/'sdk/agent/agent.py'
if p.exists():
 s=p.read_text()
 s=replace(s,'            llm_response = make_llm_completion(','''            from pb174_state import state_text
            owner=(getattr(self.llm,"extra_headers",None) or {}).get("X-Storm-Agent-ID","")
            note=state_text(owner,state.events)
            if note:
                _messages=list(_messages)
                if _messages[-1].role in ("user","tool"):
                    _messages[-1]=_messages[-1].model_copy(update={"content":[*_messages[-1].content,TextContent(text="\\n"+note)]})
                else:
                    _messages.append(Message(role="user",content=[TextContent(text=note)]))
            llm_response = make_llm_completion(''')
 compile(s,str(p),'exec');p.write_text(s)
