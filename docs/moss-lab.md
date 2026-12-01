# MOSS generation lab

Restart ComfyUI to register **Umi MOSS Encode + Token Budget**, then load a workflow:

| Workflow | Use |
| --- | --- |
| `workflows/moss_lab_explore.json` | Existing wildcard exploration with token-budget previews. |
| `workflows/moss_lab_compare.json` | Frozen final prompt; baseline Euler/sgm_uniform 28 versus candidate ER-SDE/simple 25. Both save images. |
| `workflows/moss_lab_control.json` | Frozen prompt plus native color/depth control, using the locally installed adapter. Upload a depth map before running. |

The original `moss_sft_umi.json` graph is unchanged. Its shared prompt generator now targets 150–200 words for balanced prose, 220–320 for detailed, and 45–75 for short. These are requested targets, not enforced word counts. Existing layout and comic per-region targets are unchanged. As-is mode still preserves the input.

The new encoder measures the actual `qwen35_9b` conditioning sequence, including the native chat template. It conservatively refuses more than 4096 tokens before encoding, rather than silently truncating. JSON keys, region captions and dialogue all count. This is independent of the prompt generator's `max_tokens`, which limits its generated response. The report's word count is whitespace-based and is not a tokenizer estimate.

## Explore, then freeze

1. Explore with wildcard and LLM variation.
2. Copy the exact final caption or layout JSON from Preview or saved PNG metadata into the comparison workflow's **Frozen expanded prompt**.
3. Match the original width and height in the latent node. For JSON layouts, dimensions must match the coordinate system used to create the prompt.
4. If the original used style LoRAs, insert explicit model-only loaders before SLG. Copy the exact files and strengths; the comparison graph intentionally starts with no adapters. Both sampler branches share this model.
5. Set both sampler seeds to the same value. Neither randomizes automatically. Change one experimental variable at a time. The supplied ER-SDE candidate changes the recipe as a whole; it does not isolate sampler, scheduler and step count individually.
6. Save the workflow with the result. Umi Save receives the exact positive/negative text; normal ComfyUI PNG workflow metadata records nodes and settings. Output prefixes distinguish baseline and candidate.

## Control

The graph loads `Moss/moss-color-depth-control.safetensors` before layer-22 SLG and routes both conditioning branches through native `MOSSImageControl`. Default control strength is 1, active from 0 to 0.5. This is a starting point for synthetic depth, not a validated optimum.

Upload a depth map with near surfaces white, far surfaces black, matching output dimensions and aspect ratio. The native node may resize mismatched inputs, so check alignment yourself. Optionally add another Load Image node to `color_map`: flat colours identify regions rather than requested material colours. Use regional layout descriptions with maps. Compare ending fractions 0.3, 0.5 and 1.0. Use a separate no-adapter graph as the baseline; zero map strength does not unload the adapter.

## Benchmark protocol

`tests/fixtures/moss_benchmark.json` contains six fixed inputs and three seeds, with scene-specific checks. These deliberately include concise unchanged captions: use them for sampling comparisons, then separately compare their unchanged, balanced-polished and detailed-polished versions. Freeze each polished output before sampling; do not regenerate it between candidates.

Record one row per case, seed and recipe: exact prompt, dimensions, model/encoder/VAE files, adapter files and strengths, sampler, scheduler, steps, CFG, SLG, elapsed time, and scores for adherence, medium fidelity, anatomy, composition and keeper yes/no. Inspect lettering at full resolution. Separate cold model loading/prompt generation from warm sampling timing. Compare all three seeds, not only the best result. Identical seeds do not lock composition across changed prompts or samplers.

No image-quality or speed improvement has yet been demonstrated by these structural tests.

## Next experiments and dependencies

- Spectrum-MOSS is not installed. Test the dedicated MOSS implementation separately on the baseline recipe before combining it with ER-SDE. The installed generic Spectrum-KSampler is not assumed equivalent. [Upstream guidance](https://github.com/Rkkss/ComfyUI-Spectrum-MOSS).
- The inspected ComfyUI core reports 0.42.0 and has color/depth support, but its MOSS class lacks the newer reference-edit path. MOSS Edit and TileEdit require compatible core support and their adapters; no automatic core update or model download is performed by these builders. [MOSS Edit](https://huggingface.co/chinoll/Moss-Image-Edit).
- CharRef is a separate Base/illustration experiment, not a photographic identity guarantee. [Model card](https://huggingface.co/7err4/MOSS-Image-CharRef).

Sources: [official MOSS user guide](https://github.com/OpenMOSS/MOSS-Image/blob/main/USERGUIDE.md), [color/depth adapter](https://huggingface.co/darask0/MOSS-Image-color-depth-control).

Rebuild workflow JSON with `../../../python_embeded/python.exe scripts/build_moss_lab_workflows.py` from C-UMI.
