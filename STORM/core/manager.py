import json
import os
from datetime import datetime
from pathlib import Path

from openhands.sdk import Agent, Conversation, LLMSummarizingCondenser
from openhands.sdk.context import AgentContext
from openhands.tools.preset.default import get_default_tools

from config import SubAgent
from core.delegation import build_file_proportional_delegation, validate_manager_delegation
from core.experiment_runtime import agent_budget_settings, runtime_settings
from core.utils import (
    PanelVisualizer,
    build_delegation_plan,
    build_delegation_prompt,
    count_llm_iterations,
    extract_conversation_metrics,
    extract_json_from_events,
    fallback_delegation,
    load_prompts,
    serialize_event,
)
from optimization_subset import load_controlled_function_scope, load_optimization_subset


class Manager:
    def __init__(
        self,
        llm,
        workspace,
        task,
        config,
        output_logger,
        prompts=None,
    ):
        self.llm = llm
        self.workspace = workspace
        self.task = task
        self.config = config
        self.output_logger = output_logger
        self.prompts = prompts or load_prompts()
        self.worker_prompt_variant = os.environ.get("STORM_WORKER_PROMPT_VARIANT", "baseline")
        if self.worker_prompt_variant not in ("baseline", "compact", "generated"):
            raise ValueError("STORM_WORKER_PROMPT_VARIANT must be baseline, compact, or generated")
        self.cachetools_scope = os.environ.get("STORM_CACHE_TOOLS_SCOPE", "full")
        self.optimization_subset_spec = load_optimization_subset(getattr(task.config, "repo_name", None))
        self.controlled_function_scope = load_controlled_function_scope(
            getattr(task.config, "repo_name", None))
        if self.optimization_subset_spec is not None and self.controlled_function_scope is not None:
            raise ValueError("optimization subset and full function scope cannot be combined")
        default_mode = ("file_proportional" if hasattr(task.config, "repo_name")
                        and (self.optimization_subset_spec is not None
                             or self.controlled_function_scope is not None)
                        else "manager")
        self.delegation_mode = os.environ.get("STORM_DELEGATION_MODE", default_mode)
        if self.delegation_mode not in ("manager", "file_proportional"):
            raise ValueError("STORM_DELEGATION_MODE must be manager or file_proportional")
        if self.delegation_mode == "file_proportional":
            scope = self.optimization_subset_spec or self.controlled_function_scope
            if not hasattr(task.config, "repo_name") or scope is None:
                raise ValueError("file_proportional requires a Commit0 optimization subset or "
                                 "STORM_COMMIT0_FUNCTION_SCOPE_FILE")
            # Validate resource feasibility before starting any model work.
            build_file_proportional_delegation(scope["functions_by_file"], config.max_subagents)
        if self.cachetools_scope != "full":
            raise ValueError("Use STORM_OPTIMIZATION_SUBSET_FILE for a model-selected subset; "
                             "task-specific STORM_CACHE_TOOLS_SCOPE is no longer supported")

        self.agent = None
        self.conversation = None
        self.analysis_result = None
        self.delegation_plan = None
        self.recommended_agents = None
        forced_workers = os.environ.get("STORM_FORCE_FIRST_ROUND_WORKERS")
        self.forced_first_round_workers = None
        if forced_workers is not None:
            try:
                forced_count = int(forced_workers)
            except ValueError as exc:
                raise ValueError("STORM_FORCE_FIRST_ROUND_WORKERS must be an integer") from exc
            if not hasattr(task.config, "repo_name"):
                raise ValueError("STORM_FORCE_FIRST_ROUND_WORKERS is only supported for Commit0")
            if forced_count < 1 or forced_count != config.max_subagents:
                raise ValueError(
                    "STORM_FORCE_FIRST_ROUND_WORKERS must equal the requested max_subagents"
                )
            self.forced_first_round_workers = forced_count
        if hasattr(task.config, "repo_name") and self.forced_first_round_workers is None:
            # Commit0 experiment size is exact. The manager chooses the task
            # decomposition and ownership subject to this resource constraint.
            self.forced_first_round_workers = config.max_subagents
        if self.optimization_subset_spec is not None and self.forced_first_round_workers is None:
            raise ValueError("STORM_OPTIMIZATION_SUBSET_FILE requires STORM_FORCE_FIRST_ROUND_WORKERS")
        if self.controlled_function_scope is not None and self.forced_first_round_workers is None:
            raise ValueError("STORM_COMMIT0_FUNCTION_SCOPE_FILE requires STORM_FORCE_FIRST_ROUND_WORKERS")
        full_scope_mode = os.environ.get("STORM_COMMIT0_FULL_SCOPE_SINGLE_WORKER", "0")
        if full_scope_mode not in ("0", "1"):
            raise ValueError("STORM_COMMIT0_FULL_SCOPE_SINGLE_WORKER must be 0 or 1")
        if full_scope_mode == "1":
            raise ValueError("Use max_subagents=1 for a manager-planned full task; "
                             "task-specific single-worker allocation is no longer supported")
        self.repo_dir = task.get_work_dir()

        self.analysis_start_time = None
        self.analysis_end_time = None
        self.delegation_start_time = None
        self.delegation_end_time = None

        # Cumulative time tracking for operations during parallel execution
        self.assign_task_total_time = 0.0
        self.review_total_time = 0.0

        # Per-operation cost tracking (delta costs, not accumulated)
        self.analysis_cost = 0.0
        self.analysis_tokens = 0
        self.delegation_cost = 0.0
        self.delegation_tokens = 0
        self.assign_task_total_cost = 0.0
        self.assign_task_total_tokens = 0
        self.review_total_cost = 0.0
        self.review_total_tokens = 0

        # Background exploration tracking (commit0-specific)
        self.exploration_cost = 0.0
        self.exploration_tokens = 0
        self.exploration_total_time = 0.0
        self.exploration_findings = []
        self.exploration_cancelled = False

        # Final review tracking
        self.final_review_cost = 0.0
        self.final_review_tokens = 0
        self.final_review_total_time = 0.0

        # Test tracking (paperbench-specific)
        self.test_total_time = 0.0
        self.test_result = None

        self.analysis_metrics = None
        self.current_round = 1
        self.last_collect_commit = None

    def log(self, message):
        print(f"[Manager] {message}")

    def save_events(self, phase, event_start_idx=0):
        if not self.conversation or not self.output_logger:
            return

        remote_events = self.conversation.state.events
        reconcile = getattr(remote_events, "reconcile", None)
        if callable(reconcile):
            reconcile()
        events = list(remote_events)
        if event_start_idx >= len(events):
            return

        new_events = events[event_start_idx:]
        self.log(f"Saving {len(new_events)} new events (phase={phase}) to manager_events.jsonl...")

        for idx, event in enumerate(new_events):
            global_idx = event_start_idx + idx
            serialized = serialize_event(event, global_idx)
            serialized["engineer_id"] = "manager"
            serialized["phase"] = phase
            serialized["start_time"] = serialized.get("timestamp")
            if global_idx + 1 < len(events):
                next_ts = getattr(events[global_idx + 1], 'timestamp', None)
                serialized["end_time"] = next_ts
            else:
                serialized["end_time"] = datetime.now().isoformat()
            self.output_logger.log_agent_event("manager", serialized)

    def setup_workspace(self):
        self.log("Loading task data...")
        self.task.load_task_data()

        for msg in self.task.post_load_task_data():
            self.log(msg)

        self.log("Setting up workspace...")
        self.task.setup_workspace(self.workspace)
        self.log("Workspace setup complete")

    def setup(self, mode="multi_agent"):
        self.log(f"Setting up agent in {mode} mode...")
        self.llm = self.llm.model_copy(update={
            "extra_headers": {
                **(getattr(self.llm, "extra_headers", None) or {}),
                "X-Storm-Agent-ID": "manager", "X-Storm-Purpose": "agent"},
        })
        tools = get_default_tools(enable_browser=False)
        for t in tools:
            if t.name == "file_editor":
                t.params["agent_id"] = "manager"
                t.params["conflict_mode"] = runtime_settings()["conflict_mode"]

        format_args = self.task.get_prompt_format_args(self.config)

        if mode == "single_agent":
            self.agent = Agent(
                llm=self.llm,
                tools=tools,
            )
        else:
            instruction = self.prompts.get("user_instruction", "").format(**format_args)
            raw_token_limit = os.environ.get("STORM_MANAGER_CONDENSER_MAX_TOKENS", "")
            condenser_tokens = int(raw_token_limit) if raw_token_limit else None
            if condenser_tokens is not None and condenser_tokens < 4096:
                raise ValueError("STORM_MANAGER_CONDENSER_MAX_TOKENS must be at least 4096")
            summary_limit = os.getenv("STORM_MANAGER_CONDENSER_MAX_OUTPUT_TOKENS", "")
            summary_update = {"usage_id": "condenser", "extra_headers": {
                **(self.llm.extra_headers or {}), "X-Storm-Purpose": "condenser"}}
            if summary_limit:
                if int(summary_limit) <= 0:
                    raise ValueError("STORM_MANAGER_CONDENSER_MAX_OUTPUT_TOKENS must be positive")
                summary_update["max_output_tokens"] = int(summary_limit)
            condenser_llm = self.llm.model_copy(update=summary_update)
            condenser = LLMSummarizingCondenser(
                llm=condenser_llm,
                max_size=200 if condenser_tokens is None else 1_000_000,
                max_tokens=condenser_tokens,
                keep_first=4,
                target_context_ratio=float(
                    os.getenv("STORM_MANAGER_CONDENSER_TARGET_RATIO") or "0.5"
                ),
            )
            self.agent = Agent(
                llm=self.llm,
                tools=tools,
                agent_context=AgentContext(system_message_suffix=instruction),
                condenser=condenser,
                **agent_budget_settings(),
            )

        self.conversation = Conversation(
            agent=self.agent,
            workspace=self.workspace,
            max_iteration_per_run=self.config.manager_max_iterations,
            visualizer=PanelVisualizer(),
            autotitle=runtime_settings()["autotitle"],
        )
        self.log("Agent ready")

    def run_single_agent(self):
        header, user_instruction, log_content = self.task.get_single_agent_info(
            self.workspace, self.config, self.prompts
        )

        self.log("=" * 60)
        self.log(header)
        self.log("=" * 60)

        self.output_logger.log_event(
            event_type="single_agent_start",
            source="manager",
            content=log_content,
        )

        self.analysis_start_time = datetime.now()
        self.log("Starting implementation...")
        self.conversation.send_message(user_instruction)
        try:
            self.conversation.run()
        except Exception as e:
            self.log(f"Agent run ended with: {e}")

        self.analysis_end_time = datetime.now()
        duration = (self.analysis_end_time - self.analysis_start_time).total_seconds()
        self.log(f"Single agent completed in {duration:.1f}s")

        events = self.conversation.state.events
        iterations = count_llm_iterations(events)

        engineer_id = "single_agent"
        self.log(f"Saving {len(list(events))} events to {engineer_id}_events.jsonl...")
        events_list = list(self.conversation.state.events)
        for idx, event in enumerate(events_list):
            serialized = serialize_event(event, idx)
            serialized["engineer_id"] = engineer_id
            serialized["start_time"] = serialized.get("timestamp")
            if idx + 1 < len(events_list):
                next_ts = getattr(events_list[idx + 1], 'timestamp', None)
                serialized["end_time"] = next_ts
            else:
                serialized["end_time"] = self.analysis_end_time.isoformat() if self.analysis_end_time else None
            self.output_logger.log_agent_event(engineer_id, serialized)

        self.output_logger.log_event(
            event_type="single_agent_complete",
            source="manager",
            content={
                "duration": duration,
                "iterations": iterations,
                "max_iterations": self.config.manager_max_iterations,
                "total_events": len(list(self.conversation.state.events)),
            },
            start_time=self.analysis_start_time,
            end_time=self.analysis_end_time,
        )

        self.log(f"Iterations used: {iterations}/{self.config.manager_max_iterations}")

        return {
            "duration": duration,
            "iterations": iterations,
        }

    def scan_and_analyze(self):
        if self.delegation_mode == "file_proportional":
            self.analysis_start_time = self.analysis_end_time = datetime.now()
            self.recommended_agents = self.forced_first_round_workers
            self.log("Using frozen function inventory; model scan is skipped for file_proportional allocation.")
            self.output_logger.log_event(
                event_type="analysis_phase_complete", source="manager",
                start_time=self.analysis_start_time, end_time=self.analysis_end_time,
                content={"planner": self.delegation_mode, "skipped": True,
                         "actual_iterations": 0, "cost": 0, "tokens": 0, "duration": 0},
            )
            return self.analysis_result
        self.log("=" * 60)
        self.log("Scan and Analysis")
        self.log("=" * 60)

        self.output_logger.log_scan_start(
            **self.task.get_scan_log_kwargs(self.config)
        )

        self.analysis_start_time = datetime.now()

        metrics_before = extract_conversation_metrics(self.conversation)
        cost_before = metrics_before["cost"]
        tokens_before = metrics_before["total_tokens"]

        self.log("Starting analysis...")
        prompt = self.prompts.get("scan_analysis", "")
        try:
            prompt = prompt.format(max_agents=self.config.max_subagents)
        except (KeyError, IndexError):
            pass
        if self.forced_first_round_workers is not None:
            prompt += (
                f"\nThis run requires exactly {self.forced_first_round_workers} engineers. "
                "Use that count in scan_sizing; inspect dependencies and choose a "
                "meaningful decomposition for every engineer. You choose the assignments."
            )
        self.conversation.send_message(prompt)

        try:
            self.conversation.run()
        except Exception as e:
            self.log(f"Agent run ended with: {e}")

        self.analysis_end_time = datetime.now()
        duration = (self.analysis_end_time - self.analysis_start_time).total_seconds()
        events = self.conversation.state.events
        iterations = count_llm_iterations(events)

        metrics_after = extract_conversation_metrics(self.conversation)
        self.analysis_cost = metrics_after["cost"] - cost_before
        self.analysis_tokens = metrics_after["total_tokens"] - tokens_before

        self.log(f"Analysis completed in {duration:.1f}s")
        self.log(f"Iterations: {iterations}/{self.config.manager_max_iterations}")
        self.log(f"Cost: ${self.analysis_cost:.4f} ({self.analysis_tokens} tokens)")

        self.save_events("scan_analysis")

        analysis, analysis_logs = self.task.build_analysis_from_state()
        if analysis:
            self.analysis_result = analysis
            for msg in analysis_logs:
                self.log(msg)

        sizing_json = extract_json_from_events(events, key_to_find="scan_sizing")
        if sizing_json:
            sizing = sizing_json.get("scan_sizing", {})
            rec = sizing.get("recommended_agents")
            if rec and isinstance(rec, int) and 1 <= rec <= self.config.max_subagents:
                self.recommended_agents = rec
                self.log(f"Scan sizing: {sizing.get('total_stub_functions', '?')} stubs, "
                         f"{sizing.get('total_files_to_modify', '?')} files → "
                         f"recommended {rec} agents (max {self.config.max_subagents})")
            else:
                self.log(f"Scan sizing: recommended_agents={rec} invalid or out of range, using max_subagents={self.config.max_subagents}")

        if self.forced_first_round_workers is not None:
            self.recommended_agents = self.forced_first_round_workers
            self.log(
                f"Manager must assign {self.forced_first_round_workers} "
                "first-round engineers with disjoint function assignments"
            )

        self.output_logger.log_event(
            event_type="analysis_phase_complete",
            source="manager",
            start_time=self.analysis_start_time,
            end_time=self.analysis_end_time,
            content={
                "max_iterations": self.config.manager_max_iterations,
                "actual_iterations": iterations,
                "cost": self.analysis_cost,
                "tokens": self.analysis_tokens,
                "duration": duration,
            },
        )

        return self.analysis_result

    def delegate_tasks(self):
        self.log(f"Starting task delegation (mode={self.delegation_mode})...")
        self.delegation_start_time = datetime.now()
        metrics_before = extract_conversation_metrics(self.conversation)
        event_start_idx = len(list(self.conversation.state.events))
        fixed_workers = self.forced_first_round_workers
        scope_spec = self.optimization_subset_spec or self.controlled_function_scope
        functions_by_file = scope_spec["functions_by_file"] if scope_spec else None
        prompt = build_delegation_prompt(
            self.prompts, self.config.max_subagents,
            recommended_agents=fixed_workers or self.recommended_agents,
            max_rounds=self.config.max_rounds_chat,
            allow_shared_files=fixed_workers is not None,
            forced_workers=fixed_workers,
        )
        if functions_by_file is not None:
            prompt += (
                "\nCoverage checklist (not worker assignments):\n"
                + json.dumps(functions_by_file, ensure_ascii=False)
                + "\nChoose the grouping, worker ownership, instructions and dependency order "
                "yourself. Assign every listed function exactly once across the plan. "
            )
            if self.optimization_subset_spec is not None:
                prompt += "This subset is the complete scope; do not add other functions. "
            else:
                prompt += "You may include additional helper stubs discovered during your scan. "
        if fixed_workers is not None:
            prompt += (
                f"\nEach engineer can receive at most {self.config.max_rounds_chat} "
                "assignment rounds. Multiple file tasks for the same engineer in "
                "first_round are executed together in one round. "
                "When only one round is available, cover the entire task in first_round "
                "and leave remaining_tasks empty. Never defer work to an unavailable round. "
                "The harness validates your plan and will not split or reassign tasks for you."
            )
        validation = {
            "planner": self.delegation_mode, "requested_workers": fixed_workers,
            "max_rounds": self.config.max_rounds_chat,
            "coverage_source": "optimization_subset" if self.optimization_subset_spec else
                               "source_inventory" if functions_by_file else "manager_scan",
            "attempts": [], "status": "planning",
        }
        validation_path = Path(self.config.output_dir) / "delegation_validation.json"
        validation_path.parent.mkdir(parents=True, exist_ok=True)
        delegation_json = extract_json_from_events(
            self.conversation.state.events, key_to_find="delegation_plan")
        try:
            if self.delegation_mode == "file_proportional":
                delegation_json = build_file_proportional_delegation(functions_by_file, fixed_workers)
            for attempt in range(3):
                run_error = None
                # Repairs must supply a new response, never stale earlier JSON.
                if attempt or delegation_json is None:
                    repair = ("" if attempt == 0 else
                              "Your previous plan failed validation: "
                              + validation["attempts"][-1]["error"]
                              + "\nRevise your own plan and return the complete delegation_plan JSON.\n")
                    self.conversation.send_message(repair + prompt)
                    start = len(list(self.conversation.state.events))
                    try:
                        self.conversation.run()
                    except Exception as exc:
                        run_error = f"{type(exc).__name__}: {exc}"
                        self.log(f"Delegation attempt {attempt + 1} ended with: {exc}")
                    delegation_json = extract_json_from_events(
                        list(self.conversation.state.events)[start:], key_to_find="delegation_plan")
                try:
                    if not delegation_json:
                        raise ValueError("No complete delegation_plan JSON in the latest response from the assistant")
                    if fixed_workers is not None:
                        delegation_json = validate_manager_delegation(
                            delegation_json, num_workers=fixed_workers,
                            functions_by_file=functions_by_file,
                            max_rounds=self.config.max_rounds_chat,
                            allow_additional_functions=self.optimization_subset_spec is None,
                        )
                    validation["attempts"].append({"attempt": attempt + 1, "status": "valid",
                                                   "plan": delegation_json,
                                                   "run_error": run_error})
                    validation["status"] = "validated"
                    validation_path.write_text(json.dumps(validation, indent=2) + "\n")
                    break
                except ValueError as exc:
                    validation["attempts"].append({"attempt": attempt + 1, "status": "invalid",
                                                   "error": str(exc), "plan": delegation_json,
                                                   "run_error": run_error})
                    validation_path.write_text(json.dumps(validation, indent=2) + "\n")
                    self.log(f"Delegation validation failed: {exc}")
                    if attempt == 2:
                        if fixed_workers is not None:
                            validation["status"] = "failed"
                            raise RuntimeError(
                                f"Manager failed to produce a valid {fixed_workers}-worker plan "
                                f"after 3 attempts: {exc}; see {validation_path}"
                            ) from exc
                        # Preserve the existing non-Commit0 fallback behavior.
                        delegation_json = (fallback_delegation(
                            self.analysis_result, self.config.max_subagents)
                            or {"delegation_plan": {}})
                        validation["status"] = "fallback"
        finally:
            self.delegation_end_time = datetime.now()
            metrics_after = extract_conversation_metrics(self.conversation)
            self.delegation_cost = metrics_after["cost"] - metrics_before["cost"]
            self.delegation_tokens = metrics_after["total_tokens"] - metrics_before["total_tokens"]
            duration = (self.delegation_end_time - self.delegation_start_time).total_seconds()
            validation.update(duration_seconds=duration, tokens=self.delegation_tokens,
                              cost=self.delegation_cost)
            validation_path.parent.mkdir(parents=True, exist_ok=True)
            validation_path.write_text(json.dumps(validation, indent=2) + "\n")
            self.save_events("task_delegation", event_start_idx=event_start_idx)

        self.delegation_plan = build_delegation_plan(delegation_json)
        output_path = Path(self.config.output_dir) / "delegations.json"
        output_path.write_text(json.dumps(delegation_json, indent=2) + "\n")
        self.log(f"Delegation ({self.delegation_mode}) saved to: {output_path}")
        actual_iterations = count_llm_iterations(
            list(self.conversation.state.events)[event_start_idx:])
        self.output_logger.log_event(
            event_type="delegation_complete", source="manager",
            start_time=self.delegation_start_time, end_time=self.delegation_end_time,
            content={
                "num_agents": self.delegation_plan.num_agents,
                "first_round": len(self.delegation_plan.first_round_tasks),
                "remaining": len(self.delegation_plan.remaining_tasks),
                "reasoning": self.delegation_plan.reasoning,
                "planner": self.delegation_mode, "validation_status": validation["status"],
                "max_iterations": self.config.manager_max_iterations,
                "actual_iterations": actual_iterations, "cost": self.delegation_cost,
                "tokens": self.delegation_tokens, "duration": duration,
            },
        )
        return self.delegation_plan

    def onboard_subagents(self):
        if not self.delegation_plan:
            raise RuntimeError("Delegation not completed. Call delegate_tasks() first.")

        self.log("=" * 60)
        self.log("Onboard Subagents")
        self.log("=" * 60)

        subagents = []
        first_round_tasks = self.delegation_plan.first_round_tasks

        if not first_round_tasks:
            self.log("No tasks in first round, skipping onboarding")
            return subagents

        # Hard-cap engineers to recommended_agents (clamped by max_subagents)
        effective_cap = min(
            self.forced_first_round_workers or self.recommended_agents or self.config.max_subagents,
            self.config.max_subagents,
        )

        # Group tasks by engineer_id to avoid creating duplicate subagents
        tasks_by_engineer = {}
        for task in first_round_tasks:
            if task.engineer_id not in tasks_by_engineer:
                tasks_by_engineer[task.engineer_id] = []
            tasks_by_engineer[task.engineer_id].append(task)

        if self.forced_first_round_workers is not None:
            expected_ids = {
                f"engineer_{index + 1}" for index in range(self.forced_first_round_workers)
            }
            if set(tasks_by_engineer) != expected_ids:
                raise RuntimeError(
                    f"Forced delegation expected {sorted(expected_ids)}, got "
                    f"{sorted(tasks_by_engineer)}"
                )

        # If delegation plan uses more engineers than effective_cap, redistribute
        if len(tasks_by_engineer) > effective_cap:
            original_count = len(tasks_by_engineer)
            all_engineer_ids = list(tasks_by_engineer.keys())
            kept_ids = all_engineer_ids[:effective_cap]
            excess_ids = all_engineer_ids[effective_cap:]

            excess_tasks = []
            for eid in excess_ids:
                excess_tasks.extend(tasks_by_engineer.pop(eid))

            for i, task in enumerate(excess_tasks):
                target_id = kept_ids[i % len(kept_ids)]
                task.engineer_id = target_id
                tasks_by_engineer[target_id].append(task)

            self.log(
                f"Capped engineers from {original_count} to {effective_cap} "
                f"(recommended={self.recommended_agents}, max={self.config.max_subagents}). "
                f"Redistributed {len(excess_tasks)} task(s)."
            )

        self.log(f"Onboarding {len(tasks_by_engineer)} subagents for {len(first_round_tasks)} tasks (shared workspace)...")

        # Record base commit for reference
        git_base_dir = self.repo_dir

        result = self.workspace.execute_command(
            f"cd {git_base_dir} && git rev-parse HEAD",
            timeout=30
        )
        if result.exit_code != 0:
            raise RuntimeError(f"Failed to get current commit: {result.stderr}")
        base_commit = result.stdout.strip()
        self.last_collect_commit = base_commit
        self.log(f"Base commit: {base_commit[:8]}")

        for engineer_id, tasks in tasks_by_engineer.items():
            primary_task = tasks[0]

            subagent, combine_log = self.task.build_subagent(engineer_id, primary_task, tasks)

            # Shared workspace model: all agents work in the same directory
            subagent.worktree_path = None
            subagent.branch_name = None
            subagent.base_commit = base_commit
            subagent.status = "ready"

            if combine_log:
                self.log(combine_log)

            self.log(f"  {engineer_id}: shared workspace at {self.repo_dir}")

            subagents.append(subagent)

        self.output_logger.log_event(
            event_type="onboarding_complete",
            source="manager",
            content={
                "num_subagents": len(subagents),
                "subagents": [s.to_dict() for s in subagents],
                "base_commit": base_commit,
            },
        )

        self.log("Onboarding complete:")
        self.log(f"  Subagents created: {len(subagents)}")
        for s in subagents:
            status_icon = "subagent is ready" if s.status == "ready" else "subagent is not ready"
            self.log(f"  {status_icon} {s.engineer_id}: shared workspace")
            for line in self.task.get_subagent_log_lines(s):
                self.log(line)

        return subagents

    def _get_current_head(self):
        result = self.workspace.execute_command(
            f"cd {self.repo_dir} && git rev-parse HEAD", timeout=30
        )
        return result.stdout.strip() if result.exit_code == 0 else None

    def collect_and_commit(self, subagent_result, output_logger=None):
        review_start_time = datetime.now()
        engineer_id = subagent_result.engineer_id
        task_id = subagent_result.task_id

        self.log(f"Collecting {engineer_id}'s work...")
        self.log(f"  - Task: {task_id}")
        extra_log = self.task.get_collect_extra_log(subagent_result)
        if extra_log:
            self.log(extra_log)
        self.log(f"  - Success: {subagent_result.success}")

        review_result = {
            "engineer_id": engineer_id,
            "task_id": task_id,
            "subagent_success": subagent_result.success,
            "merged": False,
            "merge_message": "",
            "review_notes": "",
            "merge_method": "",
        }

        round_num = subagent_result.round_num
        current_head = self._get_current_head()

        # Check for changes: uncommitted + committed since last collect
        has_uncommitted = False
        has_new_commits = False

        status_cmd = f"cd {self.repo_dir} && git status --porcelain"
        status_result = self.workspace.execute_command(status_cmd, timeout=30)
        has_uncommitted = status_result.exit_code == 0 and bool(status_result.stdout.strip())

        if self.last_collect_commit and current_head != self.last_collect_commit:
            has_new_commits = True
            self.log(f"  New commits since last collect: {self.last_collect_commit[:8]}..{current_head[:8]}")

        if not has_uncommitted and not has_new_commits:
            edit_count = (
                getattr(subagent_result, "successful_file_edit_count", 0)
                if subagent_result.file_path else 0
            )
            if edit_count:
                review_note = (
                    f"{engineer_id} made {edit_count} accepted file_editor edit(s), "
                    "but no separate Git changes remain in the shared workspace; "
                    "the edits may have been committed with another worker or overwritten"
                )
                review_result["merge_method"] = "shared_workspace_no_diff"
                self.log(f"Collect: WORKER EDITED, NO SEPARATE DIFF - {review_note}")
            else:
                reason = subagent_result.error or "No file changes detected in workspace"
                review_note = f"No changes to commit: {reason}"
                review_result["merge_method"] = "none"
                self.log(f"Collect: NO CHANGES - {reason}")
            review_result["review_notes"] = review_note

            if output_logger:
                output_logger.log_manager_review(
                    engineer_id=engineer_id,
                    task_id=task_id,
                    merged=False,
                    review_reason=review_note,
                    round_num=round_num,
                    start_time=review_start_time,
                    end_time=datetime.now(),
                )
            return review_result

        # If engineer already committed (despite instructions not to), accept it
        if has_new_commits and not has_uncommitted:
            diff_ref = self.last_collect_commit or "HEAD~1"
            diff_names_cmd = f"cd {self.repo_dir} && git diff --name-only {diff_ref} HEAD"
            diff_names_result = self.workspace.execute_command(diff_names_cmd, timeout=30)
            files_modified = [f.strip() for f in diff_names_result.stdout.strip().split("\n") if f.strip()] if diff_names_result.exit_code == 0 else []

            review_result["merged"] = True
            review_result["merge_message"] = f"Engineer committed directly: {current_head[:8]}"
            review_result["review_notes"] = f"Accepted {engineer_id}'s commit ({len(files_modified)} files)"
            review_result["merge_method"] = "engineer_commit"
            subagent_result.commit_hash = current_head[:8]
            subagent_result.files_modified = files_modified
            self.last_collect_commit = current_head
            self.log(f"Collect: ACCEPTED engineer commit {current_head[:8]} ({len(files_modified)} files)")

            if output_logger:
                output_logger.log_manager_review(
                    engineer_id=engineer_id,
                    task_id=task_id,
                    merged=True,
                    review_reason=f"Accepted engineer commit: {current_head[:8]}",
                    commit_hash=current_head[:8],
                    files_modified=files_modified,
                    round_num=round_num,
                    start_time=review_start_time,
                    end_time=datetime.now(),
                )
            return review_result

        # Uncommitted changes: manager commits on behalf of engineer
        self.log(f"Uncommitted changes detected, committing on behalf of {engineer_id}...")

        git_config_cmd = (
            f"cd {self.repo_dir} && "
            f'git config user.name "openhands" && '
            f'git config user.email "openhands@all-hands.dev"'
        )
        self.workspace.execute_command(git_config_cmd, timeout=30)

        add_cmd = f"cd {self.repo_dir} && git add -A"
        self.workspace.execute_command(add_cmd, timeout=60)

        task_desc = task_id
        if subagent_result.file_path:
            task_desc = f"{task_id} ({subagent_result.file_path})"

        commit_msg = f"{engineer_id}: {task_desc}"
        commit_cmd = (
            f'cd {self.repo_dir} && '
            f'git commit --author="{engineer_id} <{engineer_id}@team>" '
            f'-m "{commit_msg}"'
        )
        commit_result = self.workspace.execute_command(commit_cmd, timeout=60)

        if commit_result.exit_code == 0:
            hash_cmd = f"cd {self.repo_dir} && git rev-parse --short HEAD"
            hash_result = self.workspace.execute_command(hash_cmd, timeout=30)
            commit_hash = hash_result.stdout.strip() if hash_result.exit_code == 0 else ""

            diff_ref = self.last_collect_commit or "HEAD~1"
            diff_names_cmd = f"cd {self.repo_dir} && git diff --name-only {diff_ref} HEAD"
            diff_names_result = self.workspace.execute_command(diff_names_cmd, timeout=30)
            files_modified = [f.strip() for f in diff_names_result.stdout.strip().split("\n") if f.strip()] if diff_names_result.exit_code == 0 else []

            review_result["merged"] = True
            review_result["merge_message"] = f"Committed: {commit_hash} - {commit_msg}"
            review_result["review_notes"] = f"Manager committed {len(files_modified)} files for {engineer_id}"
            review_result["merge_method"] = "manager_commit"
            subagent_result.commit_hash = commit_hash
            subagent_result.files_modified = files_modified
            self.last_collect_commit = self._get_current_head()
            self.log(f"Collect: COMMITTED {commit_hash} ({len(files_modified)} files)")

            if output_logger:
                output_logger.log_manager_review(
                    engineer_id=engineer_id,
                    task_id=task_id,
                    merged=True,
                    review_reason=f"Manager committed: {commit_msg}",
                    commit_hash=commit_hash,
                    files_modified=files_modified,
                    round_num=round_num,
                    start_time=review_start_time,
                    end_time=datetime.now(),
                )
        else:
            error_output = commit_result.stderr or commit_result.stdout or ""
            review_result["review_notes"] = f"Commit failed: {error_output[:200]}"
            review_result["merge_method"] = "none"
            self.log(f"Collect: COMMIT FAILED - {error_output[:200]}")

            if output_logger:
                output_logger.log_manager_review(
                    engineer_id=engineer_id,
                    task_id=task_id,
                    merged=False,
                    review_reason=f"Commit failed: {error_output[:200]}",
                    round_num=round_num,
                    start_time=review_start_time,
                    end_time=datetime.now(),
                )

        return review_result

    def assign_task(self, completed_result, all_completed, running_agents, idle_agents=None,
                    inactive_agents=None, finished_agents=None):
        engineer_id = completed_result.engineer_id
        if completed_result.merged and completed_result.success:
            task_status = "success"
        elif completed_result.merged and not completed_result.success:
            task_status = "recovered"
        elif (completed_result.file_path
              and getattr(completed_result, "successful_file_edit_count", 0) > 0):
            task_status = "contributed"
        else:
            task_status = "failed"

        self.log(f"{engineer_id} completed ({task_status}), checking for next task...")

        completed_task_summary = self.task.build_completed_task_summary(completed_result, task_status)
        if completed_result.error:
            completed_task_summary += f"\nerror: {completed_result.error}"
        running_agents_summary = "\n".join(f"  - {aid}" for aid in running_agents) if running_agents else "  none"

        idle_agents = idle_agents or []
        if idle_agents:
            idle_agents_summary = "\n".join(f"  - {aid}" for aid in idle_agents)
        else:
            idle_agents_summary = "  none"

        inactive_agents = inactive_agents or []
        if inactive_agents:
            inactive_agents_summary = "\n".join(f"  - {aid}" for aid in inactive_agents)
        else:
            inactive_agents_summary = "  none"

        finished_agents = finished_agents or []
        if finished_agents:
            finished_agents_summary = "\n".join(f"  - {aid}" for aid in finished_agents)
        else:
            finished_agents_summary = "  none"

        prompt = self.prompts.get("assign_task", "").format(
            engineer_id=engineer_id,
            task_status=task_status,
            completed_round=completed_result.round_num,
            max_rounds=self.config.max_rounds_chat,
            completed_task_summary=completed_task_summary,
            running_agents_summary=running_agents_summary,
            idle_agents_summary=idle_agents_summary,
            inactive_agents_summary=inactive_agents_summary,
            finished_agents_summary=finished_agents_summary,
        )

        # Track time and cost for this assign_task call
        assign_start_time = datetime.now()
        event_count_before = len(list(self.conversation.state.events))

        iteration_before = count_llm_iterations(self.conversation.state.events)
        metrics_before = extract_conversation_metrics(self.conversation)
        cost_before = metrics_before["cost"]
        tokens_before = metrics_before["total_tokens"]

        self.log("Deciding next task assignment...")
        self.conversation.send_message(prompt)
        try:
            self.conversation.run()
        except Exception as e:
            self.log(f"Agent run ended with: {e}")

        events = self.conversation.state.events
        iterations = count_llm_iterations(events) - iteration_before
        self.log(f"Iterations: {iterations}/{self.config.manager_max_iterations}")

        review_json = extract_json_from_events(events, key_to_find="assign_task")

        if not review_json:
            alternative = self.task.search_alternative_json(events, extract_json_from_events, self.log)
            if alternative:
                review_json = alternative

        if not review_json:
            self.log("No assign_task JSON found, no assignment")
            self.save_events("assign_and_review", event_count_before)
            return {"assignments": [], "reasoning": "No response from manager"}

        assign_data = review_json.get("assign_task", {})
        reasoning = assign_data.get("reasoning", "")

        assignments_data = self.task.extract_assignments(assign_data)

        self.log(f"Decision: {len(assignments_data)} task(s) to assign")
        self.log(f"Reasoning: {reasoning}")

        result = {"assignments": [], "reasoning": reasoning}

        # Validation sets (applies to all tasks)
        running_set = set(running_agents or [])
        finished_set = set(finished_agents or [])
        assigned_agents = set()
        assigned_tasks = set()

        assign_context = self.task.get_assign_context(all_completed, self.workspace, self.repo_dir) if assignments_data else {}

        for task_data in assignments_data:
            task_engineer_id = task_data.get("engineer_id", engineer_id)
            task_id = task_data.get("task_id", "")

            # Validate: reject assignments to running/finished/duplicate agents/tasks
            if task_engineer_id in running_set:
                self.log(f"REJECTED: Cannot assign to {task_engineer_id} - agent is currently running")
                continue
            if task_engineer_id in finished_set:
                self.log(f"REJECTED: Cannot assign to {task_engineer_id} - agent already finished all rounds")
                continue
            if task_engineer_id in assigned_agents:
                self.log(f"REJECTED: Cannot assign to {task_engineer_id} - already assigned a task")
                continue
            if task_id and task_id in assigned_tasks:
                self.log(f"REJECTED: Cannot assign {task_id} - already assigned to another agent")
                continue

            # Remove from remaining tasks
            if self.delegation_plan and self.delegation_plan.remaining_tasks:
                self.delegation_plan.remaining_tasks = [
                    t for t in self.delegation_plan.remaining_tasks
                    if t.task_id != task_id
                ]

            # Create SubAgent with all available fields
            subagent = SubAgent(
                engineer_id=task_engineer_id,
                task_id=task_id,
                file_path=task_data.get("file_path", ""),
                functions_to_implement=task_data.get("functions_to_implement", []),
                task_node_id=task_data.get("task_node_id", ""),
                requirements=task_data.get("requirements", ""),
                instruction=task_data.get("instruction", ""),
                estimated_complexity=task_data.get("estimated_complexity", "medium"),
                task_category=task_data.get("task_category"),
                submission_path=self.task.get_work_dir(),
            )

            self.task.update_subagent_for_assignment(subagent, assign_context, self.workspace, self.log)

            result["assignments"].append(subagent)
            assigned_agents.add(task_engineer_id)
            if task_id:
                assigned_tasks.add(task_id)
            self.log(f"Assigned {task_id} to {task_engineer_id}")

        if result["assignments"]:
            self.current_round = max(self.current_round, 2)

        # Calculate time and cost
        assign_end_time = datetime.now()
        assign_duration = (assign_end_time - assign_start_time).total_seconds()
        self.assign_task_total_time += assign_duration

        metrics_after = extract_conversation_metrics(self.conversation)
        assign_cost = metrics_after["cost"] - cost_before
        assign_tokens = metrics_after["total_tokens"] - tokens_before
        self.assign_task_total_cost += assign_cost
        self.assign_task_total_tokens += assign_tokens

        assigned_targets = self.task.get_assigned_targets(result["assignments"], engineer_id)

        event_content = {
            "completed_task": completed_result.task_id,
            "task_status": task_status,
            "num_assignments": len(assignments_data),
            "reasoning": reasoning,
            "assignments": [{"engineer_id": s.engineer_id, "task_id": s.task_id} for s in result["assignments"]],
            "remaining_tasks": len(self.delegation_plan.remaining_tasks) if self.delegation_plan else 0,
            "actual_iterations": iterations,
            "max_iterations": self.config.manager_max_iterations,
            "cost": assign_cost,
            "tokens": assign_tokens,
            "duration": assign_duration,
        }
        event_content.update(self.task.get_assign_event_extras(engineer_id))

        self.output_logger.log_event(
            event_type="manager_instruction",
            source="manager",
            target=assigned_targets,
            round_num=self.current_round if assignments_data else None,
            content=event_content,
            start_time=assign_start_time,
            end_time=assign_end_time,
        )

        self.save_events("assign_and_review", event_count_before)
        return result

    # ========================================================================
    # Background Exploration (commit0-specific)
    # ========================================================================

    def cancel_exploration(self):
        self.exploration_cancelled = True
        self.log("Exploration cancelled - engineer completed")
        if self.conversation:
            self.conversation.pause()

    def reset_exploration_cancel(self):
        self.exploration_cancelled = False

    def explore_background(self, remaining_tasks, running_agents_summary):
        if self.exploration_cancelled:
            self.log("Exploration skipped - already cancelled")
            self.output_logger.log_event(
                event_type="background_exploration",
                source="manager",
                content={
                    "duration": 0,
                    "cost": 0,
                    "tokens": 0,
                    "cancelled": True,
                    "skipped_early": True,
                    "remaining_tasks_explored": 0,
                },
            )
            return {"findings": [], "cancelled": True}

        self.log("Starting background exploration...")
        explore_start = datetime.now()
        event_count_before = len(list(self.conversation.state.events))

        metrics_before = extract_conversation_metrics(self.conversation)
        cost_before = metrics_before["cost"]
        tokens_before = metrics_before["total_tokens"]
        iteration_before = count_llm_iterations(self.conversation.state.events)

        remaining_files = []
        for task in remaining_tasks[:5]:
            remaining_files.append(f"- {task.file_path}: {', '.join(task.functions_to_implement[:3])}")
        remaining_str = "\n".join(remaining_files) if remaining_files else "No remaining tasks"

        prompt = self.prompts.get("background_exploration", "").format(
            remaining_tasks=remaining_str,
            running_agents_summary=running_agents_summary,
            repo_dir=self.repo_dir,
        )

        if not prompt:
            self.log("No background_exploration prompt found, skipping")
            return {"skipped": True}

        try:
            self.log("Exploring for upcoming tasks...")
            self.conversation.send_message(prompt)
            self.conversation.run()

            findings = {
                "findings": [],
                "cancelled": self.exploration_cancelled,
            }

            events = self.conversation.state.events
            iterations = count_llm_iterations(events) - iteration_before
            self.log(f"Exploration iterations: {iterations}")

            self.exploration_findings.append({
                "timestamp": datetime.now().isoformat(),
                "iterations": iterations,
                "remaining_files": [t.file_path for t in remaining_tasks[:5]],
            })

        except Exception as e:
            self.log(f"Exploration error (non-fatal): {e}")
            findings = {"findings": [], "error": str(e), "cancelled": False}

        explore_end = datetime.now()
        explore_duration = (explore_end - explore_start).total_seconds()
        self.exploration_total_time += explore_duration

        metrics_after = extract_conversation_metrics(self.conversation)
        explore_cost = metrics_after["cost"] - cost_before
        explore_tokens = metrics_after["total_tokens"] - tokens_before
        self.exploration_cost += explore_cost
        self.exploration_tokens += explore_tokens

        self.log(f"Exploration completed in {explore_duration:.1f}s (${explore_cost:.4f})")

        self.output_logger.log_event(
            event_type="background_exploration",
            source="manager",
            start_time=explore_start,
            end_time=explore_end,
            content={
                "duration": explore_duration,
                "cost": explore_cost,
                "tokens": explore_tokens,
                "cancelled": self.exploration_cancelled,
                "remaining_tasks_explored": len(remaining_tasks[:5]),
            },
        )

        self.save_events("background_exploration", event_count_before)
        return findings

    async def explore_background_async(self, remaining_tasks, running_agents_summary):
        import asyncio
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            self.explore_background,
            remaining_tasks,
            running_agents_summary,
        )
        
    def final_review_all(self, subagent_results, max_iterations=30):
        """Manager final review after all engineers complete their work."""
        self.log("=" * 60)
        self.log("Manager Final Review")
        self.log("=" * 60)

        final_review_start = datetime.now()
        event_count_before = len(list(self.conversation.state.events))

        metrics_before = extract_conversation_metrics(self.conversation)
        cost_before = metrics_before["cost"]
        tokens_before = metrics_before["total_tokens"]
        iteration_before = count_llm_iterations(self.conversation.state.events)

        # Build engineers summary
        engineers_summary_lines = []
        for r in subagent_results:
            if r.file_path:
                edit_count = getattr(r, "successful_file_edit_count", 0)
                status = "committed" if r.merged else ("edited" if edit_count else "no edits recorded")
                merged = "merged" if r.merged else "not merged"
                engineers_summary_lines.append(
                    f"- {r.engineer_id}: {r.task_id} ({r.file_path}) - "
                    f"{status}, {merged}, {edit_count} accepted file_editor edit(s)"
                )
            else:
                status = "submitted" if r.success else "no submission"
                merged = "collected" if r.merged else "not collected"
                commit_msg = f" | commit: {r.commit_message}" if r.commit_message else ""
                engineers_summary_lines.append(
                    f"- {r.engineer_id}: {r.task_id} ({r.requirements[:50]}...) - {status}, {merged}{commit_msg}"
                )
            engineers_summary_lines.append(
                f"  exit={getattr(r, 'exit_reason', 'unknown')}; "
                f"step_limit={getattr(r, 'ended_at_step_limit', False)}; "
                f"error={r.error or 'none'}; "
                f"final_message={getattr(r, 'final_message', '')}"
            )
        engineers_summary = "\n".join(engineers_summary_lines) if engineers_summary_lines else "No engineers completed tasks"

        # Build merged files summary
        merged_files_lines = []
        for r in subagent_results:
            if r.merged:
                if r.file_path:
                    merged_files_lines.append(f"- {r.file_path}")
                elif r.files_modified:
                    for f in r.files_modified:
                        merged_files_lines.append(f"- {f} ({r.engineer_id}: {r.task_id})")
        merged_files_summary = "\n".join(sorted(set(merged_files_lines))) if merged_files_lines else "No files merged"

        # Shared workspace model: no worktree-specific unmerged section needed
        unmerged_worktrees_section = ""

        # Get test info (commit0-specific, ignored by paperbench prompt)
        test_info = (self.task.task_data or {}).get("test", {})
        test_cmd = test_info.get("test_cmd", (self.task.task_data or {}).get("test_cmd", "pytest"))
        test_dir = test_info.get("test_dir", (self.task.task_data or {}).get("test_dir", "tests/"))

        prompt = self.prompts.get("manager_final_review_all", "").format(
            engineers_summary=engineers_summary,
            merged_files_summary=merged_files_summary,
            unmerged_worktrees_section=unmerged_worktrees_section,
            repo_dir=self.repo_dir,
            test_cmd=test_cmd,
            test_dir=test_dir,
        )

        if not prompt:
            self.log("No manager_final_review_all prompt found, skipping")
            return {"skipped": True}

        # Temporarily change max_iterations for final review
        original_max_iter = self.conversation.max_iteration_per_run
        self.conversation.max_iteration_per_run = max_iterations

        try:
            self.log(f"Starting final review (max {max_iterations} iterations)...")
            self.conversation.send_message(prompt)
            try:
                self.conversation.run()
            except Exception as e:
                self.log(f"Agent run ended with: {e}")
        finally:
            self.conversation.max_iteration_per_run = original_max_iter

        final_review_end = datetime.now()
        final_review_duration = (final_review_end - final_review_start).total_seconds()
        self.final_review_total_time = final_review_duration

        events = self.conversation.state.events
        iterations = count_llm_iterations(events) - iteration_before

        metrics_after = extract_conversation_metrics(self.conversation)
        self.final_review_cost = metrics_after["cost"] - cost_before
        self.final_review_tokens = metrics_after["total_tokens"] - tokens_before

        self.log(f"Final review completed in {final_review_duration:.1f}s")
        self.log(f"Iterations: {iterations}/{max_iterations}")
        self.log(f"Cost: ${self.final_review_cost:.4f} ({self.final_review_tokens} tokens)")

        log_content = {
            "duration": final_review_duration,
            "cost": self.final_review_cost,
            "tokens": self.final_review_tokens,
            "actual_iterations": iterations,
            "max_iterations": max_iterations,
            "engineers_reviewed": len(subagent_results),
        }
        log_content.update(self.task.get_final_review_log_extras(subagent_results))

        self.output_logger.log_event(
            event_type="manager_final_review_all",
            source="manager",
            start_time=final_review_start,
            end_time=final_review_end,
            content=log_content,
        )

        self.save_events("final_review_all", event_count_before)
        return {
            "duration": final_review_duration,
            "cost": self.final_review_cost,
            "tokens": self.final_review_tokens,
            "iterations": iterations,
        }

    def cleanup(self):
        if self.conversation:
            try:
                self.conversation.close()
            except Exception:
                pass
