"""Umi MOSS Layout Studio: boxes drawn in the editor, compiled to MOSS layout JSON.

The editor keeps a draft in the shape MOSS's own tooling calls an editable
draft: canvas width and height, and boxes as [x0, y0, x1, y1] pixels from the
top-left. The model wants [y_min, x_min, y_max, x_max] pixels from the canvas
centre and no dimensions, so the conversion lives here, in one place, and the
editor asks the server for it rather than repeating it.
"""

import json

LABELS = ("object", "character", "text")
CANVAS_TYPES = ("single", "multi_panel", "collage")
MIN_SIDE, MAX_SIDE = 256, 4096
GRID = 16

DEFAULT_LAYOUT = {
    "version": 1,
    "width": 1024,
    "height": 1024,
    "canvas": "single",
    "caption": "",
    "meta": [],
    "items": [],
}


def _side(value, fallback):
    try:
        value = int(round(float(value) / GRID)) * GRID
    except (TypeError, ValueError):
        return fallback
    return max(MIN_SIDE, min(MAX_SIDE, value))


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def normalize_layout(raw):
    """A draft with every field present and in range. Never raises."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            raw = {}
    if not isinstance(raw, dict):
        raw = {}
    width = _side(raw.get("width"), DEFAULT_LAYOUT["width"])
    height = _side(raw.get("height"), DEFAULT_LAYOUT["height"])
    items = []
    for item in raw.get("items") if isinstance(raw.get("items"), list) else []:
        if not isinstance(item, dict):
            continue
        box = item.get("box")
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
            continue
        x0, x1 = sorted((box[0], box[2]))
        y0, y1 = sorted((box[1], box[3]))
        # Enclose fractional edges at pixel boundaries, as MOSS's compiler does.
        x0, y0 = max(0, int(x0 // 1)), max(0, int(y0 // 1))
        x1, y1 = min(width, int(-(-x1 // 1))), min(height, int(-(-y1 // 1)))
        if x1 <= x0 or y1 <= y0:
            continue
        label = item.get("label") if item.get("label") in LABELS else "object"
        items.append({
            "label": label,
            "caption": _text(item.get("caption")),
            "text": item.get("text") if isinstance(item.get("text"), str) else "",
            "box": [x0, y0, x1, y1],
            "enabled": item.get("enabled") is not False,
        })
    meta = raw.get("meta") if isinstance(raw.get("meta"), list) else []
    return {
        "version": 1,
        "width": width,
        "height": height,
        "canvas": raw.get("canvas") if raw.get("canvas") in CANVAS_TYPES else "single",
        "caption": _text(raw.get("caption")),
        "meta": [tag.strip() for tag in meta if isinstance(tag, str) and tag.strip()],
        "items": items,
    }


def compile_layout(raw):
    """(model prompt JSON, plain-text prompt, width, height) for a draft."""
    layout = normalize_layout(raw)
    width, height = layout["width"], layout["height"]
    items = []
    plain = [layout["caption"]] if layout["caption"] else []
    for item in layout["items"]:
        text = item["text"] if item["label"] == "text" else ""
        if not item["enabled"] or not (item["caption"] or text.strip()):
            continue
        x0, y0, x1, y1 = item["box"]
        entry = {"label": item["label"], "caption": item["caption"]}
        if text.strip():
            entry["text"] = text
        entry["bbox"] = [y0 - height // 2, x0 - width // 2, y1 - height // 2, x1 - width // 2]
        items.append(entry)
        if text.strip():
            quoted = 'the text "' + " ".join(text.split()) + '"'
            plain.append(f"{quoted}, {item['caption']}" if item["caption"] else quoted)
        else:
            plain.append(item["caption"])
    summary = {}
    if layout["meta"]:
        summary["meta"] = layout["meta"]
    summary["canvas"] = layout["canvas"]
    summary["caption"] = layout["caption"]
    prompt = json.dumps({
        "summary": summary,
        "items": items,
        "bbox_coord_space": "abs_centralized",
        "bbox_format": "yxyx",
    }, ensure_ascii=False, indent=2)
    plain_text = ". ".join(part.rstrip(". ") for part in plain if part)
    return prompt, plain_text + ("." if plain_text else ""), width, height


def import_layout(text, width=0, height=0):
    """A draft from pasted JSON: a model prompt, an editable draft, or our own.

    A model prompt carries no canvas size. The caller's size is used when every
    box fits inside it; otherwise the smallest 16-pixel canvas that holds the
    boxes is used, since the boxes are centred on it by definition.
    Raises ValueError with a readable reason.
    """
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"That is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise ValueError("A layout is a JSON object with an items list.")
    if "bbox_format" not in data and any("box" in item for item in data.get("items", []) if isinstance(item, dict)):
        return normalize_layout(data)

    summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
    source = [item for item in data.get("items", []) if isinstance(item, dict)] if isinstance(data.get("items"), list) else []
    if not source and not summary:
        raise ValueError("No summary or items found; this does not look like a MOSS layout.")

    draft_boxes = "bbox_format" not in data or data.get("bbox_coord_space") == "abs"
    boxes = []
    for item in source:
        box = item.get("bbox")
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
            raise ValueError(f"Item {len(boxes) + 1} has no usable bbox of four numbers.")
        boxes.append(box)

    if draft_boxes:
        # MOSS's editable draft: xyxy from the top-left, with its own size.
        width = data.get("width") or width
        height = data.get("height") or height
        corners = boxes
    else:
        fits = width and height and all(
            abs(y0) <= height / 2 and abs(y1) <= height / 2 and abs(x0) <= width / 2 and abs(x1) <= width / 2
            for y0, x0, y1, x1 in boxes)
        if not fits:
            reach_x = max([abs(v) for y0, x0, y1, x1 in boxes for v in (x0, x1)] or [512])
            reach_y = max([abs(v) for y0, x0, y1, x1 in boxes for v in (y0, y1)] or [512])
            width = -(-int(2 * reach_x) // GRID) * GRID
            height = -(-int(2 * reach_y) // GRID) * GRID
        width, height = _side(width, 1024), _side(height, 1024)
        corners = [[x0 + width // 2, y0 + height // 2, x1 + width // 2, y1 + height // 2] for y0, x0, y1, x1 in boxes]

    return normalize_layout({
        "width": width,
        "height": height,
        "canvas": summary.get("canvas"),
        "caption": summary.get("caption"),
        "meta": summary.get("meta"),
        "items": [{"label": item.get("label"), "caption": item.get("caption"), "text": item.get("text"), "box": box}
                  for item, box in zip(source, corners)],
    })


class UmiMossLayoutStudio:
    """Draw MOSS bounding-box layouts on the node and get the layout prompt."""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "layout": ("STRING", {
                "multiline": True, "dynamicPrompts": False,
                "default": json.dumps(DEFAULT_LAYOUT),
                "tooltip": "The layout draft, edited with Open Layout Studio. Captions may use Umi wildcards when the prompt output goes through a Wildcard Processor.",
            }),
        }}

    RETURN_TYPES = ("STRING", "INT", "INT", "STRING")
    RETURN_NAMES = ("prompt", "width", "height", "text_prompt")
    OUTPUT_TOOLTIPS = (
        "MOSS layout JSON. Send it to the MOSS text encoder, or through a Wildcard Processor first to roll wildcards in the captions.",
        "Canvas width. Use it for the latent.",
        "Canvas height. Use it for the latent.",
        "The same scene as one plain sentence list, for models that do not read layout JSON.",
    )
    FUNCTION = "compile"
    CATEGORY = "UmiAI/prompt"

    def compile(self, layout):
        prompt, plain, width, height = compile_layout(layout)
        return (prompt, width, height, plain)
