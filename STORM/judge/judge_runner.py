"""
python -m judge.judge_runner
"""
import asyncio
import copy
from functools import cached_property
import json
import os
from pathlib import Path
import re
import fire
import httpx
from litellm import cost_per_token
from openai import AsyncOpenAI
from paperbench.judge.create_judge import create_judge, handle_judge_kwargs
from paperbench.judge.simple import ParsedJudgeResponseFloat, ParsedJudgeResponseInt
from paperbench.judge.token_usage import get_total_token_usage
from paperbench.paper_registry import paper_registry
from paperbench.rubric.tasks import TaskNode
from preparedness_turn_completer.oai_completions_turn_completer import (
    OpenAICompletionsTurnCompleter,
)
from preparedness_turn_completer.utils import CONTEXT_WINDOW_LENGTHS


DEFAULT_DATA_DIR = str(Path(__file__).resolve().parents[1] / "data" / "paperbench")


def _content_mentions_json(content):
    if isinstance(content, str):
        return "json" in content.lower()
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                text = part.get("text") or part.get("content")
                if isinstance(text, str) and "json" in text.lower():
                    return True
    return False


def _conversation_mentions_json(conversation):
    for message in conversation:
        if isinstance(message, dict) and _content_mentions_json(message.get("content")):
            return True
    return False


def _inject_json_hint(conversation):
    if _conversation_mentions_json(conversation):
        return conversation

    hint = "IMPORTANT: Return a valid JSON object that matches the requested schema."
    patched = copy.deepcopy(conversation)
    for message in patched:
        if (
            isinstance(message, dict)
            and message.get("role") == "system"
            and isinstance(message.get("content"), str)
        ):
            message["content"] = f"{message['content']}\n\n{hint}"
            return patched

    patched.insert(0, {"role": "system", "content": hint})
    return patched


def _patch_structured_output_requests():
    if getattr(OpenAICompletionsTurnCompleter, "_storm_json_hint_patch", False):
        return

    original_async_completion = OpenAICompletionsTurnCompleter.async_completion

    async def patched_async_completion(self, conversation, **params):
        response_format = getattr(self, "response_format", None)
        if response_format is not None and type(response_format).__name__ != "NotGiven":
            conversation = _inject_json_hint(conversation)
        return await original_async_completion(self, conversation, **params)

    OpenAICompletionsTurnCompleter.async_completion = patched_async_completion
    OpenAICompletionsTurnCompleter._storm_json_hint_patch = True


def _configure_amd_gateway_judge(base_url):
    if base_url.rstrip("/") != "https://llm-api.amd.com/Unified/v1":
        raise ValueError("The AMD subscription may only be used with the AMD Unified gateway")
    key = os.environ["STORM_JUDGE_AMD_SUBSCRIPTION_KEY"]
    account = os.environ["STORM_JUDGE_AMD_USER"]

    @cached_property
    def gateway_client(self):
        return AsyncOpenAI(
            base_url=base_url, api_key="EMPTY",
            default_headers={"Ocp-Apim-Subscription-Key": key, "user": account},
            http_client=httpx.AsyncClient(
                transport=_AMDJudgeTransport(), follow_redirects=False,
                timeout=httpx.Timeout(600.0, connect=10.0),
            ),
        )

    gateway_client.__set_name__(OpenAICompletionsTurnCompleter, "_client")
    OpenAICompletionsTurnCompleter._client = gateway_client


class _AMDJudgeTransport(httpx.AsyncHTTPTransport):
    """Normalize Markdown-wrapped JSON before OpenAI's schema validation."""

    async def handle_async_request(self, request):
        response = await super().handle_async_request(request)
        if not response.is_success or not request.url.path.endswith("/chat/completions"):
            return response
        request_body = json.loads(request.content)
        if (request_body.get("response_format") or {}).get("type") != "json_schema":
            return response
        await response.aread()
        body = response.json()
        changed = False
        for choice in body.get("choices", []):
            message = choice.get("message", {})
            content = message.get("content")
            if not isinstance(content, str):
                continue
            match = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", content, re.S | re.I)
            if match:
                try:
                    json.loads(match[1])
                except json.JSONDecodeError:
                    continue
                message["content"] = match[1]
                changed = True
        if not changed:
            return response
        headers = dict(response.headers)
        headers.pop("content-encoding", None)
        headers.pop("content-length", None)
        return httpx.Response(response.status_code, headers=headers, json=body,
                              request=request, extensions=response.extensions)


def run(
    submission_path,
    paper_id,
    result_file,
    judge_type="simple",
    judge_model="openrouter/anthropic/claude-sonnet-4.6",
    max_depth=999,
    code_dev=True,
    log_dir=None,
    data_dir=None,
):
    os.environ["PAPERBENCH_DATA_DIR"] = data_dir or os.environ.get(
        "PAPERBENCH_DATA_DIR", DEFAULT_DATA_DIR
    )

    # Judge uses JUDGE_API_KEY/JUDGE_BASE_URL if set, otherwise falls back to LLM_API_KEY/LLM_BASE_URL
    judge_key = os.environ.get("JUDGE_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or os.environ.get("LLM_API_KEY")
    judge_base = os.environ.get("JUDGE_BASE_URL") or "https://openrouter.ai/api/v1"
    if judge_key:
        os.environ["OPENAI_API_KEY"] = judge_key
    os.environ["OPENAI_BASE_URL"] = judge_base
    if judge_base.rstrip("/") == "https://openrouter.ai/api/v1":
        judge_model = judge_model.removeprefix("openrouter/")
    use_amd_gateway = bool(os.environ.get("STORM_JUDGE_AMD_SUBSCRIPTION_KEY"))
    if use_amd_gateway:
        _configure_amd_gateway_judge(judge_base)
    if judge_model == "claude-sonnet-4-6":
        CONTEXT_WINDOW_LENGTHS.setdefault(judge_model, 1_000_000)

    _patch_structured_output_requests()

    completer_config = None
    if judge_type == "simple":
        completer_config = OpenAICompletionsTurnCompleter.Config(model=judge_model)

    submission_path = Path(submission_path)
    out_dir = Path(log_dir) if log_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    async def _run():
        paper = paper_registry.get_paper(paper_id)
        with open(paper.rubric, "r") as f:
            task_tree = TaskNode.from_dict(json.load(f))

        if code_dev:
            task_tree = task_tree.code_only() or task_tree.set_task_category(
                "Code Development"
            ).set_sub_tasks([])

        judge_kwargs = handle_judge_kwargs(judge_type, code_dev, paper, completer_config)

        # Pass structured completer configs so SimpleJudge doesn't fall back
        # to the hardcoded neulab/gpt-4o-2024-08-06 model.
        # Use reasoning_effort="low" and high max_tokens because the parsing
        # task is trivial and reasoning models waste output tokens on thinking.
        if judge_type == "simple" and completer_config is not None:
            judge_kwargs["float_completer_config"] = OpenAICompletionsTurnCompleter.Config(
                model=judge_model, response_format=ParsedJudgeResponseFloat,
                reasoning_effort="low", max_tokens=4096,
            )
            judge_kwargs["int_completer_config"] = OpenAICompletionsTurnCompleter.Config(
                model=judge_model, response_format=ParsedJudgeResponseInt,
                reasoning_effort="low", max_tokens=4096,
            )

        judge = create_judge(
            judge_type=judge_type,
            judge_kwargs=judge_kwargs,
            paper_path=paper.paper_pdf,
            rubric=task_tree,
            addendum=paper.addendum.read_text() if paper.addendum else None,
            judge_addendum=paper.judge_addendum.read_text() if paper.judge_addendum.exists() else None,
            submission_dir=submission_path,
            paper_md=paper.paper_md,
            log_path=out_dir,
            max_depth=max_depth,
        )
        if use_amd_gateway and judge_type == "simple":
            judge.leaf_semaphore = asyncio.Semaphore(8)
        return await judge.judge()

    graded_tree = asyncio.run(_run())

    token_usage = get_total_token_usage(graded_tree)
    total_cost = 0.0
    for model, usage in token_usage.to_dict().items():
        try:
            prompt_cost, completion_cost = cost_per_token(
                model=model, prompt_tokens=usage["in"], completion_tokens=usage["out"],
            )
            total_cost += prompt_cost + completion_cost
        except Exception:
            pass

    leaf_nodes = graded_tree.get_leaf_nodes()
    result = {
        "score": graded_tree.score,
        "num_nodes": len(leaf_nodes),
        "num_invalid_nodes": len([n for n in leaf_nodes if not n.valid_score]),
        "token_usage": token_usage.to_dict(),
        "cost": total_cost,
        "graded_task_tree": graded_tree.to_dict(),
    }

    with open(result_file, "w") as f:
        json.dump(result, f, indent=2)

    print(f"Judge score: {result['score']}")
    print(f"Nodes: {result['num_nodes']}, Invalid: {result['num_invalid_nodes']}")
    print(f"Judge cost: ${total_cost:.4f}")
    print(f"Results saved to: {result_file}")


if __name__ == "__main__":
    fire.Fire(run)
