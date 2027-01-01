# Reproduce Qwen3.8 on PaperBench and Commit0-Lite

This harness runs Qwen3.8-27B in BF16 with Stock APC or the shared-anchor bank at a target ratio of 6×, 8×, or 10×. Both use PIECEWISE graphs, 832-token pages, MTP=3 with standard rejection sampling, at most 16 sequences, and a 262,144-token model context. Each rollout uses one manager, eight engineers, two rounds and the same frozen plan for all arms. The manager and engineer iteration limits are 50 and 80. The seed proxy derives request seeds from the task, rollout seed, agent, request purpose and ordinal. It uses non-thinking mode, temperature 1, top-p 0.95 and top-k 20.

## Serving versions

| Component | Pin |
| --- | --- |
| Model and tokenizer | [Qwen3.8-27B revision `1d4bf0f2ff6012fd82039f2fa52739d0dd7c60c0`](https://huggingface.co/Qwen/Qwen3.8-27B/tree/1d4bf0f2ff6012fd82039f2fa52739d0dd7c60c0) |
| Stock serving | `docker.io/vllm/vllm-openai-rocm@sha256:2e7da1ad1c66836802072588adea75f9f4991da5f9545b4318e91d422c22ce6a` |
| Custom vLLM serving | The same ROCm image with the archived shared-anchor source and overlays, including [Forge prefill PR #8 at `4a88eeabb496446f30891333a05f9d1b94947d9b`](https://github.com/alaydshah/vllm/commit/4a88eeabb496446f30891333a05f9d1b94947d9b) and the packed draft KV work from [MTP PR #11](https://github.com/alaydshah/vllm/pull/11) |

The historical custom runtime combines the archived PR #8, MTP and stats overlays with the metadata staging backpressure and CPU draft publication patches in this directory. The exact custom runtime is pinned by the reference and profile archives in [inputs.lock.json](inputs.lock.json). These checksums identify the actual layered source used by the launchers. The linked vLLM commits provide source provenance.

## Inputs and environment

Run on Linux with one MI355X per rollout, ten assigned CPUs, Docker, Bash and Python 3.10 or later. The launcher creates an isolated Python 3.13 controller from the archived lockfile. Use writable node-local storage for model weights, Docker caches and `QWEN38_SCRATCH`.

Set these paths to the archived experiment assets before launching.

| Variable | Required contents |
| --- | --- |
| `QWEN38_REFERENCE` | Archived `paperbench-full-mtp3-qwen-plan-3seed` reference directory containing `input.tar.gz`, `compat-profile.tar.gz`, `hip-prefill-overrides.json` and `worker-stop-fix-dec21/` |
| `QWEN38_PROFILE` | Archived `paperbench-fixed-five-more` profile containing `crusoe-overlay.tgz` and `model-plan-source/` |
| `QWEN38_PLANS` | Frozen plan directory containing `<task>.json` from the corresponding benchmark batch |
| `QWEN38_PAPER_DATA` | PaperBench data directory containing `papers/<task>/` |
| `QWEN38_COMMIT0_SUITE` | Archived Commit0-Lite `suite.json` with the test split and starter commits pinned in [inputs.lock.json](inputs.lock.json) |
| `QWEN38_MODEL_DIR` | Node-local directory used to cache the pinned HF snapshot |
| `QWEN38_OUTPUT` | Writable directory for rollout attempts and scoring artifacts |
| `QWEN38_SCRATCH` | Optional existing node-local scratch directory. Defaults to `/tmp`. |

The archived experiment assets, plans and task data are distributed separately. [inputs.lock.json](inputs.lock.json) records the 20 PaperBench tasks, 16 Commit0-Lite repositories, the corresponding frozen plan digests, and the PaperBench input digests retained by the original suites. The plan filenames for the PaperBench batches come from `paperbench-unified-test-five-seeds`, `paperbench-fixed-five-more`, and `paperbench-fixed-test-remainder`. Commit0-Lite uses the 16-task fixed-plan `commit0_combined` test subset at dataset revision `944c325cf7899ee75dcf3ec3c42a631a253c7737`.

## Validate and run

From `STORM/`, run a CPU-only check with the desired paths set.

```bash
QWEN38_CHECK_ONLY=1 bash scripts/qwen38_reproduction/run.sh paperbench lca-on-the-line 3 stock
QWEN38_CHECK_ONLY=1 bash scripts/qwen38_reproduction/run.sh commit0-lite babel 3 r8
```

Launch each task, seed and arm in its own Slurm step. For a paired run, use the same benchmark data, plan and seed for both arms. The seed range in the scored experiment is 3–7.

```bash
srun --ntasks=1 --cpus-per-task=10 --gpus-per-node=mi355x:1 \
  bash scripts/qwen38_reproduction/run.sh paperbench lca-on-the-line 3 stock
srun --ntasks=1 --cpus-per-task=10 --gpus-per-node=mi355x:1 \
  bash scripts/qwen38_reproduction/run.sh paperbench lca-on-the-line 3 r8

QWEN38_TERMINAL_STOP=1 srun --ntasks=1 --cpus-per-task=10 --gpus-per-node=mi355x:1 \
  bash scripts/qwen38_reproduction/run.sh commit0-lite babel 3 r6
```

Set `QWEN38_TERMINAL_STOP=1` for attempts using the run-scoped Terminal stop fix. Apply the same setting to both arms when constructing a new paired comparison. Each attempt is stored under `$QWEN38_OUTPUT/<benchmark>/<task>/seed<seed>/<arm>/attempt-<job>`. Use a new job ID for retries.

## Score

For Commit0-Lite, read `report.json` and the archived pytest output. Divide passed by collected tests, with a zero score for a recorded zero-test collection failure. The `complete` marker confirms the runner reached artifact validation.

For PaperBench, grade the archived submission after the rollout. Configure an authorized AMD Unified LLM Gateway account outside the checkout using `STORM_JUDGE_AMD_SUBSCRIPTION_KEY`, `STORM_JUDGE_AMD_USER` and `JUDGE_BASE_URL=https://llm-api.amd.com/Unified/v1`. Use the STORM Python environment with the vendored PaperBench judge dependencies installed. The command sends the submission to the configured gateway for Claude Sonnet 4.6 Code-Dev scoring.

```bash
uv run python scripts/qwen38_reproduction/grade_paperbench.py \
  "$QWEN38_OUTPUT/paperbench/lca-on-the-line/seed3/stock/attempt-<job>" \
  lca-on-the-line --data "$QWEN38_PAPER_DATA"
```

The grader checks the plan digest, expected rubric node count and zero invalid nodes, then records the submission and rubric digests next to the score. Compare Stock and each compressed arm by the same task and seed.
