# Changelog

## 0.6.0

### Wildcard Processor

- **JSON prompts.** A prompt that is a JSON object or array keeps its structure.
  Only its string values are expanded, so MOSS layout JSON can pass through the
  node and can hold wildcards, choices and variables. Keys, numbers, brackets
  and `|` inside plain text are left alone.
- **`[raw]...[/raw]`** passes its contents through untouched, in the prompt and
  inside `[neg: ...]`.
- **The node shows its last run.** After a queue run the panel under the node
  shows the resolved prompt, negative, seed and warnings. "Lock seed and prompt"
  now works on that run, not only on a preview.
- **4 variations.** The panel header rolls the next four seeds; click one to
  use its seed.
- **Picks.** A preview lists which wildcard produced which text.
- **Hints.** A missing wildcard or LoRA names the closest existing ones. A
  missing or failed LoRA is now a warning instead of a log line only.
- **LoRA names.** `<lora:Folder/name:1>` without the extension is found, in
  either slash direction and any case.
- `scheme://` in a prompt is no longer read as the start of a `//` comment.
- With the Anima overlay installed, `anima_prompt_mode` **off** now leaves the
  prompt as written. It used to drop repeated tags, turn `_` into spaces and
  escape parentheses in every prompt, including layout JSON and prompts for
  other models. Splitting artists for the mixer still normalises the prompt.

### Sharing

- **Wildcard packs.** Wildcards browser → **Export pack** zips the wildcard
  files the selected node's prompt needs, following references inside files,
  together with the prompt. **Import pack** adds a pack to `wildcards/`; files
  that already exist with different content are kept unless you choose to
  replace them. `globals.yaml` and `aliases.yaml` are never exported or
  imported.
- `pyproject.toml` for ComfyUI Manager and the Comfy Registry.

### Editor

- Wildcards browser → **Insert** adds the open wildcard to the selected node.
- `__name|fallback__` is no longer flagged as a missing file.
- A file created or imported in the browser stops being flagged without a page
  reload.
- JSON prompts and `[raw]` blocks are not linted as Umi syntax.

### MOSS Layout Studio

- New node **Umi MOSS Layout Studio**. Draw bounding boxes for MOSS-Image on a
  canvas and get the layout JSON, the canvas width and height, and a plain-text
  version of the same scene. See [docs/moss-layout-studio.md](docs/moss-layout-studio.md).
- Captions are Umi text: route the prompt through a Wildcard Processor and
  every box can hold wildcards, choices and variables.

### MossYume

- **Umi MOSS Prompt Generator** has a `model` choice. `MossYume` writes polished
  and scene captions as `@artist, danbooru tags. prose`; with an `@artist` in
  the draft the prose is two or three sentences about the scene only, so the
  artist sets the look. `quality_tags` controls the
  `masterpiece, best quality, absurdres.` prefix. Comics, layouts and as-is are
  unchanged. See [docs/moss-prompt-generator.md](docs/moss-prompt-generator.md#mossyume).
- New workflow `moss_yume_umi.json`.

### Compatibility

Apart from the two new optional generator inputs, which default to the old
behaviour, no widget, input or output changed, and existing prompts roll the same values
for the same seed. Two prompts resolve differently on purpose: one that is
valid JSON, and one containing `://`.

The MOSS nodes and Layout Studio moved from the core archive to the new
`moss` overlay. Node names are unchanged; install `C-UMI-0.6.0-moss.zip` over
core to keep workflows that use them. The sidebar no longer lists panels from
overlays that are not installed, and Self Check reports them as not installed
instead of failed.

Removed the **Umi Prompt Preset**, **Umi Prompt Profile** and **Umi Prompt
Inspector** nodes. The Wildcard Processor already does all three through its
`prompt_preset`, `prompt_profile`, `prompt_diff` and `explain_json` sockets; a
workflow that used the removed nodes needs rewiring to those.

The `memory` overlay (MiniMax H3 editing, memory preflight and controllers,
split-nibble loaders, converters and kernels) is now the separate
**C-UMI-Memory** node pack. Node names are unchanged. When upgrading an
install that had the overlay, delete `optional_memory.py` from the C-UMI folder
so the nodes are not registered twice.
