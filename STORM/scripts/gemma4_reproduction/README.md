# Gemma 4 PaperBench and Commit0-Lite reproduction

This workflow reproduces the Gemma 4 fixed-plan quality batches. Each benchmark has five tasks, five seeds (3–7), and four serving arms (Stock, R6, R8 and R10), for 100 rollouts per benchmark.

## Exact task set

| PaperBench ID | Paper |
| --- | --- |
| `bam` | Batch and match: black-box variational inference with a score-based divergence |
| `lbcs` | Refined Coreset Selection: Towards Minimal Coreset Size under Model Performance Constraints |
| `pinn` | Challenges in Training PINNs: A Loss Landscape Perspective |
| `sample-specific-masks` | Sample-specific Masks for Visual Reprogramming-based Prompting |
| `sequential-neural-score-estimation` | Sequential Neural Score Estimation: Likelihood-Free Inference with Conditional Score Based Diffusion Models |

| Commit0-Lite repository | Workers | Reference tests |
| --- | ---: | ---: |
| `cachetools` | 8 | 215 |
| `deprecated` | 6 | 171 |
| `portalocker` | 8 | 40 |
| `tinydb` | 8 | 201 |
| `wcwidth` | 6 | 39 |

PaperBench uses the `pb184` harness. Eight workers complete two fixed rounds. The manager checkpoint tests the eight assigned modules, joint imports, cross-module smoke tests and the executable bit of `reproduce.sh`. Subsequent manager stages can restore the retained checkpoint after a regression. The benchmark score is the Claude Sonnet 4.6 Code-Dev rubric score.

Commit0-Lite uses the `pb182` file-proportional harness. It checks pytest node outcomes after the worker rounds and manager stages and can restore a checkpoint after regression. The final score comes from the clean, network-disabled pytest run on the submitted code. Divide the passed count by the fixed reference size above. Preserve the observed collection count separately.

Both harnesses use 80 worker steps per round and 50 manager steps. Context is 262,144 tokens with compaction at 196,608 for both manager and workers. The seed proxy keeps request seeds stable by task, rollout seed, agent, purpose and ordinal, using temperature 1.0, top-p 0.95, top-k 64 and thinking disabled.

## Pinned serving stack

- Model and tokenizer use [`google/gemma-4-26B-A4B-it` at revision `4d7ae4984b7db7de8f8457170b3f1a419ee76d52`](https://huggingface.co/google/gemma-4-26B-A4B-it/tree/4d7ae4984b7db7de8f8457170b3f1a419ee76d52), in BF16.
- Both arms used the ROCm image tagged `vllm/vllm-openai-rocm:v0.30.0` with the custom source from `own166/source.tgz`. The archived launch arguments record an image tag. The custom source is pinned by SHA-256 `34dbd8d9632b85662947e02bde1914e7021b9382dfb117114f7fbaea90bc7fd1`, plus the `pb182` bank policy patch and ratio-specific changes in [prepare_serving.sh](prepare_serving.sh).
- Both use PIECEWISE and native prefix caching. Stock uses `BANK=0`. R6/R8/R10 enable the bank-first and terminal-publication policies with 32 initial anchors and an append cap of 24. The bank covers full attention; sliding-window attention follows the native vLLM path.

[inputs.lock.json](inputs.lock.json) pins the tasks, archived controller files, plans, starter commits, Commit0 function scopes and PaperBench rubrics.

## Prepare and launch

Use Linux, Docker and an MI355X Slurm step with ten CPUs per rollout. The archived harness inputs and model weights are supplied separately. Use node-local space for the vLLM source, banks and model cache.

| Variable | Value |
| --- | --- |
| `GEMMA4_HARNESS` | Prepared `pb182` root for Commit0-Lite or `pb184` root for PaperBench, including the staged `source/` |
| `GEMMA4_PROFILE` | Archived v726 profile directory containing `v726_profile.py` and the Commit0 dataset |
| `GEMMA4_SDK` | Archived OpenHands SDK directory used by the controller |
| `GEMMA4_PYTHON` | Python 3.11+ in the archived controller environment |
| `GEMMA4_OVERLAY` | Archived controller overlay for Commit0-Lite. PaperBench reads the task-specific `overlay/` from its harness root. |
| `GEMMA4_MODEL_DIR` | Local copy of the pinned model snapshot |
| `GEMMA4_SERVING` | Node-local directory for the prepared per-ratio serving source |
| `GEMMA4_BASE_AGENT_IMAGE` | Archived `pb171` base image, used when building the task image |
| `GEMMA4_AGENT_IMAGE` | Matching rollout agent-server image, built per PaperBench task and shared across the five Commit0 repositories |
| `GEMMA4_OUTPUT` | Fresh rollout output root |

From `STORM/`, validate the supplied inputs and build the required arm. Stock uses the `r8` serving tree with the bank disabled.

```bash
GEMMA4_CHECK_ONLY=1 bash scripts/gemma4_reproduction/run.sh paperbench bam 3 stock
GEMMA4_CHECK_ONLY=1 bash scripts/gemma4_reproduction/run.sh commit0-lite cachetools 3 r8

bash scripts/gemma4_reproduction/prepare_serving.sh /path/to/own166/source.tgz "$GEMMA4_SERVING" r8
bash scripts/gemma4_reproduction/build_agent.sh paperbench bam "$GEMMA4_AGENT_IMAGE"

srun --ntasks=1 --cpus-per-task=10 --gpus-per-node=mi355x:1 \
  bash scripts/gemma4_reproduction/run.sh paperbench bam 3 r8
```

For Commit0-Lite, use `build_agent.sh commit0-lite cachetools IMAGE` to build the shared agent image, then pass `commit0-lite` and the desired task to `run.sh`. For original four-GPU lanes, set `GEMMA4_GPU_COUNT=4` and a unique `GEMMA4_GPU_INDEX` from 0–3 per lane in a step with 40 CPUs. Use the same plan and seed in all arms.

The archived `pb184` profile is generated from `pb182` and the five `pb183` task adapters. [harness/adapt.py](harness/adapt.py) contains that transformation and expects the original sibling layout. The [harness](harness) directory includes the checkpoint and editor-guard implementation. A fresh STORM checkout alone lacks the frozen datasets, starters, plans and task adapters.

## Results and scoring

Each attempt stores the serving command, proxy/controller logs and artifacts under `$GEMMA4_OUTPUT/<benchmark>/<task-tag>/<arm>-<seed>-<stock|shared>`.

- PaperBench writes `verified.json` after validating the archive, worker receipts and token accounting. Grade the archived submission with the project's authorized Sonnet 4.6 judge runner using `judge_type=simple`, `code_dev=true`, and `max_depth=999`. Use the pinned rubric and expected rubric node count in the lock file.
- Commit0-Lite saves `clean-report.json` and `clean-tests.txt`. A recorded zero-test import failure contributes a zero score. The partial stage checks are separate from the clean score.
