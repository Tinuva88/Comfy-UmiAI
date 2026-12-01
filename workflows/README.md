# C-UMI Workflows

## One-photo real/anime editing on 16 GB

See [one_photo_edit/GUIDE.md](one_photo_edit/GUIDE.md) for the six-workflow
editing suite: Qwen Image 2.1 main editor, masked region repair, Klein 9B drafts,
Krea 2 identity alternative, optional Qwen Edit 2511 camera adapter, and
photo/anime finishing. UMI drives every edit and records both original and
resolved prompts. Camera wildcards support a deterministic eight-view orbit.
The guide lists installed models, missing weights, memory settings, and the
limits of inferring hidden geometry from one image.
The [Qwen LoRA audit](one_photo_edit/QWEN_LORA_AUDIT.md) lists the installed
adapters; the guide covers their compatibility and the AnyAngle/Pruna setups.

## Qwen Image 2.1 edit

`qwen21_edit_umi_wildcards.json` is a general Qwen Image 2.1 editor. UMI resolves
the edit instruction and loads inline `<lora:...>` tags. Umi Save Image records
both the resolved prompt and the original recipe. Image 1 is the canvas, and the
output follows its aspect ratio at a 1024 resolution budget. Image 2 is an
optional reference that ships bypassed. Refer to the images as `<image1>` and
`<image2>`. Sampling follows the official template: Euler/simple, CFG 1, and 40
steps.

`qwen21_turbo_edit_umi_wildcards.json` is the same graph for Turbo finetunes. It
uses the texture-fix VAE, CFG 1, Euler, and the official Turbo template's fixed
8-step `ManualSigmas`. Explicit sigmas bypass the model's shift, so a
ModelSamplingAuraFlow node would have no effect. Finetunes that store the MLP as
split `gate_layer`/`proj` weights drop the `gate_up` half of official-layout
LoRAs. Convert those LoRAs with `scripts/convert_qwen21_lora_split_mlp.py` and
use the `_split` copies.

`qwen21_turbo_edit_sequence_umi.json` chains four Turbo edits: outfit, pose,
expression, then camera angle. Each stage edits the previous result with its
own UMI prompt and saves its image. Stitch Images joins the original and every
stage into one strip, which also embeds every stage's prompt. Each stage has
its own Seed (rgthree) node driving its UMI roll and noise. Click
`New Fixed Random` on one stage to reroll it; earlier stages come from
ComfyUI's cache. Bypass stages from the end for a shorter strip.

## Anima production workflow

`anima_cumi_v2_production.json` is the recommended Anima graph. Its default
path uses the locally available `riakuAnima_v021lily.safetensors`, Anima
Booster, the fast Artist Adapter Mixer, and an `er_sde` + `simple` 32-step,
CFG 4.5 quality baseline. C-UMI resolves a cohesive wildcard prompt, separates
the artist chain for the mixer, and embeds both source and resolved prompts in
the saved image.

The graph keeps alternatives visible but muted so comparisons stay controlled:

- Turbo draft: Euler, 10 steps, CFG 1. Pair it with a Turbo model and the
  `Anima Turbo` prompt profile.
- FLS quality A/B: DPM++ 2M SDE GPU with beta57, 32 steps, CFG 4.5.
- Corrective Flow A/B: Flow Euler with Diffusers linear shift 3, 30 steps,
  CFG 5.
- CNS A/B: simple schedule and conservative colored-noise strength 0.25.
- Hires refinement: 1.25x latent upscale, 19 steps, denoise 0.29.

Enable only one artist mixer and one sampler path at a time. The native output
and exact-model fallback paths are active by default. TeaCache, LLLite, Cross-
Attn mixing, CNS, and hires refinement stay muted until intentionally tested.
The LLLite branch follows the current ComfyUI contract:
`ModelPatchLoader -> AnimaLLLiteApply`; select a patch from
`models/model_patches` before unmuting it.

Update Anima Artist Mixer to 26.8.3 or newer before combining LoRA changes with
dynamic VRAM/offload. Keep `anima_cumi_flow_artist_lllite.json` only as the
legacy reference graph; it contains machine-specific model assumptions and an
older LLLite arrangement.

## Anima knowledge merge

`anima_knowledge_merge.json` upgrades Anima without training. It loads
Anima-2.9B and adds `0.8 * (AnimaYume v1.5 - Anima base v1.0)` to its 28
original blocks in-graph with Umi Anima Delta Patch. `Starter.safetensors` is
anima-base-v1.0. Umi Anima Knowledge Guider then runs CFG plus
`0.75 * (merged - base)` on the positive prompt during the first half of the
schedule (about +15% time). C-UMI resolves the character, scene, and `@artist`
recipe, and Umi Save Image records both prompts. A second 2.9B donor stays
bypassed. Bake a tuned strength with Umi Anima 2.9B Delta Merger. Research,
measurements, and the math are in
[docs/anima-knowledge-merge.md](../docs/anima-knowledge-merge.md).

## FLUX.2 Klein 9B precision edit

`klein9b_precision_edit.json` is a native-resolution, mask-constrained edit
graph for Klein 9B Distilled. Load a source, a supporting reference, and a
black/white mask. The source is ordered reference 1 (`base`) and the supporting
image is reference 2 (`garment` by default). Change both role fields together
when the supporting image serves another purpose.

The graph uses 4 steps and CFG 1 for Distilled. For a large pose, anatomy,
viewpoint, or topology change, load Klein 9B Base, use 40–50 steps and CFG 4,
and leave the rest of the precision topology intact. Source dimensions should
be divisible by 16. The final node restores all pixels outside the original
edit mask exactly.

`klein9b_precision_region_edit.json` is the experimental high-precision
variant. It crops a padded ROI around the edit mask, normalizes its long side
to 1280 pixels without stretching, generates two candidates, restores both to
the full canvas, and selects the stronger result. This tends to help small,
peripheral, foreshortened, or unusual-angle targets because the edit receives
more latent tokens. Set `Repeat Latent Batch` to `1` if the two-candidate batch
exceeds available VRAM. The optional appearance score works best when the
supporting reference is already a tight crop; otherwise set its weight to `0`.

`klein9b_base_precision_region_edit.json` is the undistilled hard-edit preset.
It expects `flux-2-klein-base-9b-fp8.safetensors` and uses 50 steps, CFG 4,
transformative prompt scope, and the same region/preservation topology. Its
candidate batch defaults to one because Base sampling is much more expensive;
raise it only after a single candidate fits comfortably.

`klein9b_base_bf16_precision_region_edit.json` is the maximum-fidelity baseline
for the original `flux-2-klein-base-9b.safetensors`. It keeps loader dtype at
`default`, moves the Qwen encoder to CPU, normalizes the edit region to 1024
pixels, and generates one candidate. A 16 GB card requires ComfyUI weight
offload for this graph. If it remains too slow or runs out of memory, change
the UNET Loader dtype to `fp8_e4m3fn_fast`; this casts the BF16 source at load
time while leaving the file unchanged.

## Krea 2 core workflows

## Text to image

`krea2_text_to_image_umi_wildcards.json` is the image-free wildcard variant.
It routes the UMI processor's model and CLIP passthroughs into Krea 2, encodes
its processed positive and negative text with Qwen3-VL, and uses UMI's resolved
width and height for the empty latent. It contains no reference-image loader,
identity-edit LoRA, grounded image encoder, or image-edit model patch.

`krea2_text_to_image_umi_prompt.json` is the primary workflow. It retains the
model, VAE, resolution, and Turbo sampling settings from the user's Krea 2
workflow while removing all image-edit dependencies.

The `Umi Krea 2 Prompt Generator`:

1. Reuses the `CLIPLoader` Qwen3-VL model loaded with type `krea2`.
2. Chooses a coherent subject world and one controlled surprise family.
3. Adds one complete visual-style description from a 285-entry database
   spanning photography, cinema, anime, illustration, print, painting, craft,
   and 3D rendering.
4. Generates and scores 32 scene recipes for feasibility, lexical diversity,
   cliché avoidance, and semantic distance from the persistent prompt archive.
5. Compiles the selected recipe as a dense visual caption ordered from medium
   and subject through physical evidence, narrative tension, composition,
   light, colour, material, and atmosphere, using one of five prose cadences.
6. Uses Qwen only to encode the prompt and sends positive conditioning directly
   to KSampler.

`balanced random`, `qwen stochastic`, and `qwen_polish` preserve the earlier
authoring modes as comparisons. Two `Preview as Text` nodes show the selected
scene recipe and final prompt after every queue.

The positive conditioning is also passed through `ConditioningZeroOut` for the
required negative socket. This is appropriate for the bundled Krea 2 Turbo
configuration at CFG 1 and does not run the encoder a second time.

Leave `concept` blank for a completely invented scene, or enter a mandatory
subject or theme. Use `coherent` for controlled combinations, `bold` for the
default creative balance, or `experimental` for unusual visual logic.
The `content_scope` control selects `general`, dedicated clearly-adult
consensual scene worlds, or `unrestricted mix`, which samples both catalogs.
User-written adult concepts remain intact and automatically receive the adult
scene grammar even when the scope is `general`.
The bundled text-to-image workflow enables `productive contrast` style
selection, `full archive` semantic memory, novelty strength `0.85`, and a
48-style cooldown. BGE runs on CPU and uses distilled scene fingerprints rather
than complete templated captions. This prevents false matches from shared prose
while still detecting paraphrased image ideas. Disable novelty memory when the
same seed must always select the same candidate.
`keyword_temperature` defaults to 1.15. Set the seed control to `randomize` for
a new ingredient set on every queue, or fix it to reproduce a result. The
enabled-by-default `filter_common_cliches` control rejects recurring clock,
cog, gear, machinery, time, and steampunk motifs from ideation, then validates and retries
the finished prompt without placing the blocked words in Qwen's request.
Malformed keyword JSON, Qwen commentary, and copied prompt instructions are
also discarded rather than being sent into image conditioning.

## Identity edit

`krea2_identity_edit_umi_wildcards.json` duplicates the unified identity-edit
workflow and makes `UmiAI Wildcard Processor` its prompt stage. The processor's
model and CLIP passthroughs remain in the generation path, while `text` and
`negative_text` feed the positive and negative grounded Krea encoders. The
original plain-English edit is preserved in the node, ready to extend with
`__wildcards__`, inline choices, variables, conditionals, and negative blocks.

`krea2_identity_edit_umi_prompt.json` is retained as the image-aware variant,
derived from the user's original workflow without modifying it. Its generator
uses `prompt only` mode because `Krea2EditGroundedEncode` must combine the
finished text with the reference image.

## MOSS SFT

`moss_sft_umi.json` rolls a draft caption from the `wildcards/moss` YAML recipes
(`__moss/any__`), then the MOSS prompt generator polishes it with the loaded Qwen
LLM, passes it through as-is for speed, or writes a comic panel layout as MOSS
layout JSON. The prompt goes straight to the encoder and Umi Save Image. It
selects the Comfy-Org Qwen 3.5 9B INT8 ConvRot encoder and MOSS's FP32 VAE.
Defaults: 1008 × 1504 portrait, full SFT model, Euler/sgm_uniform, 28 steps,
CFG 3, layer-22 SLG and the user-guide negative. The v0.1 turbo LoRA node is
included but bypassed; enable it with 8 steps and CFG 1 for speed. Set
dimensions in the UMI node. See
`docs/moss-prompt-generator.md` for model filenames and controls.

Additional MOSS examples use the same SFT model and sampling graph:

- `moss_layouts_umi.json`: `layout: any` selects character sheets, cards, field
  guides, posters, two-subject scenes or object inventories. Leave the draft
  input blank for compatible seeded subjects, or supply your own. Restart
  ComfyUI to register the new direction choices.
- `moss_catalog_characters_umi.json`: rolls the locally imported full character
  catalog with curated style descriptions. Name, series and exact entry
  selectors are listed in `wildcards/moss/tools/character_catalog.csv`.

Both require the local C-UMI update. Layout JSON connects directly to the
positive encoder; the full catalog is an explicit selection and does not
replace the original subject rolls.

## Krea 2 with MOSS wildcard drafts

`krea2_moss_drafts.json` renders the same `wildcards/moss` drafts with Krea 2
Turbo, without an LLM or LoRAs. Its UMI text is `$moss_size=1mp` on the first
line and `__moss/any__` on the next, so each template picks its aspect ratio at
about 1 MP. The UMI node has no model or CLIP connected, so the MOSS LoRA tags in
the templates are stripped without loading. Defaults: Krea 2 Turbo INT8,
`qwen3vl_4b_fp8_scaled` with CLIP type `krea2`, Qwen Image VAE, 10 steps, CFG 1,
Euler/simple, and Umi Save Image metadata.

## MossYume

`moss_yume_umi.json` is the MOSS SFT graph set up for MossYume: the int8 model,
er_sde/simple, 30 steps, CFG 4, SLG bypassed, and the generator's `model` set
to `MossYume` so prompts come out as `@artist, danbooru tags. prose`. The
wildcard rolls an anime draft and a danbooru artist. See
`docs/moss-prompt-generator.md`.

## Weighted MOSS exploration

`moss_weighted_umi.json` extends the existing MOSS SFT graph with weighted
direction and surrealism rolls, six creative scene directions, and generated
scene-specific negatives connected to conditioning and saved metadata.
Restart ComfyUI before loading it. Edit the generator's JSON weight fields
to change the mix; zero disables an option. The wildcard starts at
`__moss/any__`. See `docs/moss-prompt-generator.md` for character selectors
and how to update an already loaded graph.

## MOSS lab workflows

See [the MOSS lab guide](../docs/moss-lab.md) for `moss_lab_explore.json`,
`moss_lab_compare.json` and `moss_lab_control.json`. Restart ComfyUI for the new
token-budget encoder. The control graph requires an uploaded depth map.
