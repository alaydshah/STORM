from pathlib import Path as P
def change(file,old,new):
    p=P(file)
    s=p.read_text()
    assert s.count(old)==1,(file,old)
    p.write_text(s.replace(old,new))
change('serve.py','"experimental_resident_decode": True,','''"experimental_resident_decode": True,
            "bank_first": True,
            "research_force_publication": True,''')
# This subclass synchronously commits to its own CPU-backed bank, not the
# generic asynchronous GDN save queue. Preserve the guard on all other paths.
change('vllm/agentic_kv/connector.py','if self._force_publication and not self._cpu_mode:',
       'if self._force_publication and not self._cpu_mode and not getattr(self, "_gemma_terminal_bank", False):')
c='agentic_kv/connector.py'
change(c,'class Gemma4AgenticKVConnector(AgenticKVConnector):','''class Gemma4AgenticKVConnector(AgenticKVConnector):
    _gemma_terminal_bank = True''')
change(c,'        self.full.block_pool.gemma_published = {}','''        self.full.block_pool.gemma_published = {}
        self.full.block_pool.gemma_bank_first = self.bank_first
        self.gemma_running = {}
        self.gemma_session = {}''')
change(c,'            self.agents,\n        )','''            self.agents,
            self._force_publication, self.gemma_running, self.gemma_session,
        )''')
s='agentic_kv/scheduler.h'
change(s,'                         py::dict agents) {','''                         py::dict agents, bool force, py::dict running, py::dict sessions) {''')
change(s,'[requests, resolve, granularity, agents](py::object request, int) {','''[requests, resolve, granularity, agents, force, running, sessions]
        (py::object request, int) -> py::tuple {''')
change(s,'            py::object identity = request.attr("session_id");','''            py::object identity = request.attr("session_id");
            py::object id = request.attr("request_id");
            if (force && py::cast<bool>(py::bool_(identity))) {
                if (running.contains(identity)) {
                    py::object current = running[identity];
                    if (!current.equal(id))
                        return py::make_tuple(py::none(), false);
                }
                running[identity] = id;
                sessions[id] = identity;
            }''')
change(s,'        if (n < end) {','''        // The hybrid coordinator still intersects this prefix with native SWA.
        if (n < end && !py::cast<bool>(py::getattr(pool,"gemma_bank_first",py::bool_(false)))) {''')
change(s,'void install_scheduler(py::object obj, py::object base, py::object resolve,','''void release_session(py::object self, py::object id) {
    auto sessions = self.attr("gemma_session").cast<py::dict>();
    auto running = self.attr("gemma_running").cast<py::dict>();
    py::object session = sessions.attr("pop")(id, py::none());
    if (!session.is_none() && running.contains(session)) {
        py::object current = running[session];
        if (current.equal(id)) running.attr("pop")(session);
    }
}
void install_scheduler(py::object obj, py::object base, py::object resolve,''')
change(s,'            }\n            return finish(self, req, ids);','''            } else {
                release_session(self, req.attr("request_id"));
            }
            return finish(self, req, ids);''')
change(s,'            static const bool audit =','''            // Never allow the next turn to race a terminal commit. A declined
            // publication releases the gate only after the attempt, allowing fallback.
            for (auto item : jobs) {
                auto row = py::cast<py::tuple>(item);
                release_session(self, row[0]);
            }
            static const bool audit =''')
r='agentic_kv/resident.cu'
change(r,'    long batches = 0, hot = 0, restored = 0, published = 0, spilled = 0, forwards = 0;', '''    long batches = 0, hot = 0, restored = 0, published = 0, spilled = 0, forwards = 0;
    long gpu_tokens=0, cpu_tokens=0, native_tokens=0, native_requests=0, cold_requests=0;
    long admitted_tokens=0, admissions=0, terminal_jobs=0, terminal_commits=0;''')
change(r,'                    check(covered == start / 32, "short immutable history");','''                    check(covered == start / 32, "short immutable history");
                    // Only the reconciled span actually bound to the full owners.
                    // Never attribute the untrimmed snapshot length or SWA twice.
                    if (snap.hot) gpu_tokens += start;
                    else cpu_tokens += start;''')
change(r,'                    // A native-only hit still owns every full page.', '''                    native_tokens += start;
                    if (start) ++native_requests; else ++cold_requests;
                    // A native-only hit still owns every full page.''')
change(r,'                shared_reads += r.shared;', '''                ++admissions;
                admitted_tokens += w.prompt;
                shared_reads += r.shared;''')
change(s,'            if(audit){','''            if(audit){
                rt.terminal_jobs += jobs.size();
                rt.terminal_commits += commits.size();
                fprintf(stderr,"G4_BANK_TOKENS gpu=%ld cpu=%ld native=%ld prompt=%ld requests=%ld native_requests=%ld cold=%ld terminal=%ld commits=%ld bank_first=%d force=%d\\n",
                        rt.gpu_tokens,rt.cpu_tokens,rt.native_tokens,rt.admitted_tokens,
                        rt.admissions,rt.native_requests,rt.cold_requests,rt.terminal_jobs,rt.terminal_commits,
                        int(py::cast<bool>(self.attr("bank_first"))),int(py::cast<bool>(self.attr("_force_publication"))));''')
for p in [P(c),P('vllm/agentic_kv/connector.py'),P('serve.py')]:compile(p.read_text(),str(p),'exec')
