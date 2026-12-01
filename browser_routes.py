"""LoRA, image, Danbooru and series-import browser routes for the ui_tools overlay."""

import asyncio
import copy
import glob
import hashlib
import io
import json
import logging
import os
import re
import struct
import subprocess
import sys
import threading
import traceback
import urllib.parse
import zlib
from collections import Counter
from datetime import datetime, time
from functools import lru_cache

import folder_paths
from aiohttp import web
from server import PromptServer

from . import BASE_DIR, _get_lora_filename_list, _is_path_inside, _safe_int, _safe_join, _wildcard_root
from . import series_importer
from .nodes_core import umi_debug_print
from .shared_utils import _atomic_write_json


CIVITAI_SITE_BASE = "https://civitai.red"
CIVITAI_LEGACY_BASE = "https://civitai.com"
DANBOORU_BASE = "https://danbooru.donmai.us"
DANBOORU_TAG_CACHE = None

# One lock per runtime JSON file that can be written concurrently. Atomic
# replacement keeps the files parseable; these locks keep read-modify-write
# flows from losing updates to each other.
_IMAGE_ANNOTATIONS_LOCK = threading.Lock()
_IMAGE_SCAN_CACHE_LOCK = threading.Lock()
_CIVITAI_CACHE_LOCK = threading.Lock()
_LORA_OVERRIDES_LOCK = threading.Lock()
_LORA_HASH_CACHE_LOCK = threading.Lock()

# Non-blocking guard so only one Civitai batch fetch runs at a time. Never
# held while parsing requests; acquired for the duration of the batch loop.
_CIVITAI_BATCH_GUARD = threading.Lock()


def _image_browser_data_path():
    return os.path.join(BASE_DIR, "image_browser_data.json")


def _image_scan_cache_path():
    return os.path.join(BASE_DIR, "cache", "image_scan_cache.json")


# Version of cache/image_scan_cache.json. Version 1 stored every text chunk of
# every image, including the raw "prompt" and "workflow" graphs (tens of KB
# each). The browser never displays those, yet the file was parsed in full on
# every page turn and filter change: at a few thousand images it reached
# hundreds of megabytes, seconds per request and gigabytes of transient RAM.
IMAGE_SCAN_CACHE_VERSION = 2
_IMAGE_METADATA_MAX_VALUE = 32 * 1024
_IMAGE_SEARCH_TEXT_LIMIT = 4000
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_TEXT_CHUNK_LIMIT = 16 * 1024 * 1024


def _is_json_container_text(value):
    if not isinstance(value, str) or value.lstrip()[:1] not in ("{", "["):
        return False
    try:
        return isinstance(json.loads(value), (dict, list))
    except Exception:
        return False


def _slim_image_metadata(metadata):
    """The part of an image's text chunks that the browser shows or filters on.

    Dropped: "workflow", a "prompt" that is a node graph rather than text, and
    any other oversized blob. Everything derived from the graph (model, sampler,
    seed, search text) is extracted before this is applied.
    """
    slim = {}
    for key, value in (metadata or {}).items():
        if key == "workflow":
            continue
        if isinstance(value, str):
            if key == "prompt" and _is_json_container_text(value):
                continue
            if len(value) > _IMAGE_METADATA_MAX_VALUE and not str(key).startswith("umi_"):
                continue
        slim[key] = value
    return slim


def _image_search_text(metadata):
    """Lower-cased text settings from the saved node graph, for the search box.

    Search used to run over the whole graph JSON. This keeps what a person
    would type -- prompts, file names, sampler and scheduler names -- without
    the structure around it, and skips text the umi_* fields already hold.
    """
    graph = _json_metadata((metadata or {}).get("prompt"))
    if not isinstance(graph, dict):
        return ""
    known = " ".join(
        " ".join(str(metadata.get(key, "")).split())
        for key in ("umi_prompt", "umi_negative", "umi_input_prompt", "umi_input_negative")
    ).lower()
    parts = []
    seen = set()
    size = 0
    for node in graph.values():
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            continue
        for value in inputs.values():
            if not isinstance(value, str):
                continue
            text = " ".join(value.split()).lower()
            if not text or text in seen or (known and text in known):
                continue
            seen.add(text)
            parts.append(text[:_IMAGE_SEARCH_TEXT_LIMIT - size])
            size += len(parts[-1]) + 1
            if size >= _IMAGE_SEARCH_TEXT_LIMIT:
                return " ".join(parts)
    return " ".join(parts)


def _upgrade_image_scan_cache(data):
    """Bring a loaded scan cache to the current version in place.

    Returns True when anything changed, so the caller writes it back. Version 1
    entries still hold the raw graphs, so the improved derived fields and the
    search text are computed from them here -- once -- instead of re-reading
    every image.
    """
    if data.get("version") == IMAGE_SCAN_CACHE_VERSION:
        return False
    items = data.get("items")
    if not isinstance(items, dict):
        items = data["items"] = {}
    for relative_path in list(items):
        entry = items[relative_path]
        if not isinstance(entry, dict):
            items.pop(relative_path)
            continue
        metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        if _metadata_has_embedded_details(metadata):
            entry["derived"] = _derive_image_metadata(metadata)
            entry["search"] = _image_search_text(metadata)
            # Embedded text proves the full read happened, whatever the flag says.
            entry["metadata_complete"] = True
        entry["metadata"] = _slim_image_metadata(metadata)
    data["version"] = IMAGE_SCAN_CACHE_VERSION
    if items:
        print(f"[UmiAI] Image Browser cache upgraded to version {IMAGE_SCAN_CACHE_VERSION} ({len(items)} images).")
    return True


def _load_image_annotations():
    path = _image_browser_data_path()
    if not os.path.exists(path):
        return {"items": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"items": {}}
        items = data.get("items")
        if not isinstance(items, dict):
            data["items"] = {}
        return data
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed loading image browser annotations: {e}")
        return {"items": {}}


def _save_image_annotations(data):
    _atomic_write_json(_image_browser_data_path(), data, indent=2)


def _load_image_scan_cache():
    path = _image_scan_cache_path()
    if not os.path.exists(path):
        return {"items": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {"items": {}}
        if not isinstance(data.get("items"), dict):
            data["items"] = {}
        return data
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed loading image scan cache: {e}")
        return {"items": {}}


def _save_image_scan_cache(data):
    try:
        with _IMAGE_SCAN_CACHE_LOCK:
            os.makedirs(os.path.dirname(_image_scan_cache_path()), exist_ok=True)
            # Compact: nobody reads this file by eye and it is rewritten whole.
            _atomic_write_json(_image_scan_cache_path(), data, indent=None)
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed saving image scan cache: {e}")


def _metadata_has_embedded_details(metadata):
    if not isinstance(metadata, dict):
        return False
    return any(key not in ("width", "height") for key in metadata)


def _cached_image_metadata(cache_items, relative_path, stat, path, quick):
    """(metadata, derived, cache_changed, complete) for one image.

    The cache entry also carries "search", the graph text used by the search
    box; callers read it from cache_items.
    """
    cached = cache_items.get(relative_path)
    valid = (
        isinstance(cached, dict)
        and cached.get("size") == stat.st_size
        and cached.get("mtime") == stat.st_mtime
    )
    if valid:
        metadata = cached.get("metadata") if isinstance(cached.get("metadata"), dict) else {}
        derived = cached.get("derived") if isinstance(cached.get("derived"), dict) else {}
        complete = bool(cached.get("metadata_complete"))
        if metadata and (quick or complete):
            return metadata, derived, False, complete

    raw_metadata = _metadata_from_image(path, quick=quick)
    read_ok = raw_metadata is not None
    raw_metadata = raw_metadata or {}
    if quick:
        metadata = raw_metadata
        derived = cached.get("derived", {}) if valid else {}
        search = cached.get("search", "") if valid else ""
        complete = bool(cached.get("metadata_complete")) if valid else False
    else:
        # Everything that needs the node graph is extracted here, once; the
        # graph itself is not kept.
        metadata = _slim_image_metadata(raw_metadata)
        derived = _derive_image_metadata(raw_metadata)
        search = _image_search_text(raw_metadata)
        # A read that failed must not be remembered as complete, or the file
        # stays blank in the browser until its size or mtime changes again.
        complete = read_ok
    cache_items[relative_path] = {
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "metadata": metadata,
        "derived": derived,
        "search": search,
        "metadata_complete": complete,
    }
    return metadata, derived, True, complete


def _image_output_root():
    return os.path.abspath(folder_paths.get_output_directory())


def _image_url(relative_path):
    normalized = relative_path.replace("\\", "/").strip("/")
    subfolder = os.path.dirname(normalized)
    filename = os.path.basename(normalized)
    return "/view?" + urllib.parse.urlencode({
        "filename": filename,
        "subfolder": subfolder,
        "type": "output",
    })


_THUMBNAIL_LOCK = threading.Lock()
_IMAGE_SCAN_TASKS = {}


@lru_cache(maxsize=64)
def _cached_image_thumbnail(path, mtime_ns, ctime_ns, size):
    from PIL import Image, ImageOps
    with Image.open(path) as original:
        # JPEG draft reduces decoding work where the format supports it.
        original.draft("RGB", (512, 512))
        preview = ImageOps.exif_transpose(original)
        preview.thumbnail((512, 512), Image.Resampling.LANCZOS)
        if preview.mode not in ("RGB", "RGBA"):
            preview = preview.convert("RGBA" if "transparency" in preview.info else "RGB")
        buffer = io.BytesIO()
        preview.save(buffer, format="PNG")
        return buffer.getvalue()


def _image_thumbnail_sync(relative_path, if_version=None):
    """(png_bytes, version) for a thumbnail; png_bytes is None when the caller's
    if_version already matches the file on disk."""
    root = os.path.realpath(_image_output_root())
    path = _safe_join(root, relative_path)
    if path:
        path = os.path.realpath(path)
        if not _is_path_inside(path, root):
            path = None
    if not path or os.path.splitext(path)[1].lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise ValueError("Invalid image path")
    stat = os.stat(path)
    version = f"{stat.st_mtime_ns}-{stat.st_ctime_ns}-{stat.st_size}"
    if if_version is not None and if_version == version:
        # The caller already holds the thumbnail for exactly this file state.
        return None, version
    # One decoder at a time bounds peak source-image memory and prevents
    # duplicate generation while another request populates the cache.
    with _THUMBNAIL_LOCK:
        return _cached_image_thumbnail(path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size), version


@PromptServer.instance.routes.get("/umiapp/images/thumbnail")
async def image_thumbnail(request):
    try:
        # The validator is the file's state, not a hash of the thumbnail, so an
        # unchanged image is confirmed with one stat() instead of decoding the
        # original again whenever it has left the small in-memory cache.
        known = (request.headers.get("If-None-Match") or "").strip().strip('"') or None
        data, version = await asyncio.to_thread(
            _image_thumbnail_sync, request.query.get("relative_path", ""), known
        )
        # Scan results put the same file state in the URL (?v=...). A URL that
        # names the current state can never show different content, so the
        # browser may keep it without asking again.
        pinned = request.query.get("v") == version
        headers = {
            "ETag": f'"{version}"',
            "Cache-Control": "private, max-age=31536000, immutable" if pinned else "no-cache",
        }
        if data is None:
            return web.Response(status=304, headers=headers)
        return web.Response(body=data, content_type="image/png", headers=headers)
    except ValueError:
        return web.json_response({"error": "Invalid image path"}, status=400)
    except FileNotFoundError:
        return web.json_response({"error": "Image no longer exists"}, status=404)
    except Exception:
        logging.exception("[UmiAI] Could not generate image thumbnail")
        return web.json_response({"error": "Could not generate image thumbnail"}, status=500)


def _coerce_number(value):
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_date(value, end_of_day=False):
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
        clock = time.max if end_of_day else time.min
        return datetime.combine(parsed, clock).timestamp()
    except ValueError:
        return None


def _find_values_recursive(value, keys):
    found = []
    wanted = {key.lower() for key in keys}
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in wanted and item not in (None, ""):
                found.append(item)
            found.extend(_find_values_recursive(item, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find_values_recursive(item, keys))
    return found


def _read_png_text_chunks(path):
    """Size and text chunks of a PNG, read without decoding any pixels.

    Returns None when the file is not a PNG or ends before IEND (still being
    written), so the caller can fall back or retry later. Pillow only sees text
    placed after the image data once the whole image has been decompressed;
    walking the chunk list reads the same text wherever it sits and skips the
    pixel data with a seek.
    """
    info = {}
    with open(path, "rb") as handle:
        if handle.read(8) != _PNG_SIGNATURE:
            return None
        while True:
            head = handle.read(8)
            if len(head) < 8:
                return None
            length, chunk_type = struct.unpack(">I4s", head)
            if chunk_type == b"IEND":
                break
            if chunk_type not in (b"IHDR", b"tEXt", b"zTXt", b"iTXt") or length > _PNG_TEXT_CHUNK_LIMIT:
                handle.seek(length + 4, os.SEEK_CUR)
                continue
            data = handle.read(length)
            if len(data) < length or len(handle.read(4)) < 4:
                return None
            try:
                if chunk_type == b"IHDR":
                    info["width"], info["height"] = struct.unpack(">II", data[:8])
                    continue
                key, _, rest = data.partition(b"\0")
                key = key.decode("latin-1")
                if chunk_type == b"tEXt":
                    text = rest.decode("latin-1")
                elif chunk_type == b"zTXt":
                    text = zlib.decompressobj().decompress(rest[1:], _PNG_TEXT_CHUNK_LIMIT).decode("latin-1")
                else:
                    compressed, rest = rest[0], rest[2:]
                    _language, _, rest = rest.partition(b"\0")
                    _translated_key, _, rest = rest.partition(b"\0")
                    if compressed:
                        rest = zlib.decompressobj().decompress(rest, _PNG_TEXT_CHUNK_LIMIT)
                    text = rest.decode("utf-8")
            except Exception:
                continue
            if key:
                info[key] = text
    if "width" not in info:
        return None
    return info


def _metadata_from_image(path, quick=False):
    """Read size and text chunks from an image.

    Returns None when the file could not be read, so callers can avoid caching
    a failed read as a complete one. A file still being written by a running
    generation is the common case.
    """
    if not quick and os.path.splitext(path)[1].lower() == ".png":
        try:
            info = _read_png_text_chunks(path)
        except OSError as e:
            umi_debug_print(f"[UmiAI] Failed reading image metadata from {path}: {e}")
            return None
        if info is not None:
            return info
        try:
            with open(path, "rb") as handle:
                is_png = handle.read(8) == _PNG_SIGNATURE
        except OSError:
            return None
        if is_png:
            # A real PNG without its IEND chunk is still being written.
            umi_debug_print(f"[UmiAI] Partial image data in {path}")
            return None
    metadata = {}
    try:
        from PIL import Image
        with Image.open(path) as img:
            width, height = img.size
            metadata["width"] = width
            metadata["height"] = height
            if quick:
                return metadata
            # Text chunks placed after IDAT only land in img.info once the
            # image data has been consumed, so load() before reading it.
            try:
                img.load()
            except Exception as e:
                umi_debug_print(f"[UmiAI] Partial image data in {path}: {e}")
                return None
            for key, value in (img.info or {}).items():
                if isinstance(value, (str, int, float, bool)):
                    metadata[key] = value
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed reading image metadata from {path}: {e}")
        return None
    return metadata


def _json_metadata(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return json.loads(value)
    except Exception:
        return None


_MODEL_FILE_EXTENSIONS = (".safetensors", ".sft", ".gguf", ".ckpt", ".pt", ".pth", ".bin")
# A "model"/"model_name" input is only a generation model on a loader for one.
_NON_MODEL_CLASS_RE = re.compile(
    r"vae|upscal|clip|text.?enc|control|lora|ip.?adapter|rmbg|segment|detect|interpol|depth|face",
    re.IGNORECASE,
)
_LINK_VALUE_KEYS = ("value", "seed", "noise_seed", "number", "int", "float")
# What a linked input is called on the node that supplies it.
_LINK_KEY_ALIASES = {"sampler": ("sampler_name",)}


def _prompt_graph_nodes(prompt_json):
    """(node_id, class_type, inputs) for each node of an API-format prompt."""
    nodes = []
    if isinstance(prompt_json, dict):
        for node_id, node in prompt_json.items():
            if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
                nodes.append((str(node_id), str(node.get("class_type") or ""), node["inputs"]))
    return nodes


def _resolve_graph_value(graph, value, key, depth=0):
    """A literal input value, following a link to the node that supplies it.

    A connected input is stored as [node_id, slot]. Seeds and CFG are often
    fed from a Primitive or Seed node; the literal lives on that node.
    """
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return None if value == "" else value
    if depth >= 4 or not (isinstance(value, (list, tuple)) and len(value) == 2):
        return None
    source = graph.get(str(value[0])) if isinstance(graph, dict) else None
    inputs = source.get("inputs") if isinstance(source, dict) else None
    if not isinstance(inputs, dict):
        return None
    for candidate in dict.fromkeys((key,) + _LINK_KEY_ALIASES.get(key, ()) + _LINK_VALUE_KEYS):
        if candidate in inputs:
            resolved = _resolve_graph_value(graph, inputs[candidate], key, depth + 1)
            if resolved is not None:
                return resolved
    return None


def _graph_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        for cast in (int, float):
            try:
                return cast(value.strip())
            except ValueError:
                continue
    return None


def _first_scalar_recursive(value, keys):
    for found in _find_values_recursive(value, keys):
        if isinstance(found, (str, int, float)) and not isinstance(found, bool):
            return found
    return None


def _derive_image_metadata(metadata):
    prompt_text = " ".join(str(metadata.get(key, "")) for key in ("umi_prompt", "umi_input_prompt", "prompt"))
    prompt_json = _json_metadata(metadata.get("prompt")) or {}
    nodes = _prompt_graph_nodes(prompt_json)

    loras = []
    for match in re.finditer(r'<lora:([^:>]+)', prompt_text, flags=re.IGNORECASE):
        name = match.group(1).strip()
        if name and name not in loras:
            loras.append(name)

    if not nodes:
        # Not a ComfyUI node graph (another tool's image, or no prompt at all):
        # take whatever recognisable keys exist anywhere in the metadata.
        workflow_json = _json_metadata(metadata.get("workflow")) or {}
        search_root = {"prompt": prompt_json, "workflow": workflow_json}
        models = []
        for value in _find_values_recursive(search_root, ("ckpt_name", "unet_name", "model_name", "model")):
            if isinstance(value, str) and value not in models:
                models.append(value)
        for value in _find_values_recursive(search_root, ("lora_name", "lora")):
            if isinstance(value, str) and value not in loras:
                loras.append(value)
        sampler = _first_scalar_recursive(search_root, ("sampler_name", "sampler"))
        return {
            "models": models,
            "loras": loras,
            "sampler": str(sampler) if sampler not in (None, "") else "",
            "steps": _graph_number(_first_scalar_recursive(search_root, ("steps",))),
            "cfg": _graph_number(_first_scalar_recursive(search_root, ("cfg", "cfg_scale"))),
            "seed": _graph_number(_first_scalar_recursive(search_root, ("seed", "noise_seed"))),
        }

    models = []
    for _, class_type, inputs in nodes:
        for key in ("ckpt_name", "unet_name", "model_name", "model"):
            value = inputs.get(key)
            if not isinstance(value, str) or not value or value in models:
                continue
            if key in ("model_name", "model") and (
                not value.lower().endswith(_MODEL_FILE_EXTENSIONS) or _NON_MODEL_CLASS_RE.search(class_type)
            ):
                # "model": "RMBG-2.0" on a background remover, an upscaler's
                # model_name, a VAE: files the run used, not what generated it.
                continue
            models.append(value)
        for key in ("lora_name", "lora"):
            value = inputs.get(key)
            if isinstance(value, str) and value and value not in loras:
                loras.append(value)

    def pick(keys, numeric, *groups):
        for group in groups:
            for _, _, inputs in group:
                for key in keys:
                    if key not in inputs:
                        continue
                    value = _resolve_graph_value(prompt_json, inputs[key], key)
                    value = _graph_number(value) if numeric else (value if isinstance(value, str) else None)
                    if value not in (None, ""):
                        return value
        return None

    # The Wildcard Processor has a seed too, and it usually comes first in the
    # graph. That one rolls the prompt; "seed" here means the noise seed.
    prompt_nodes = [node for node in nodes if node[1].lower().startswith("umiai")]
    other_nodes = [node for node in nodes if node not in prompt_nodes]
    sampling = [node for node in other_nodes if "steps" in node[2] and ("cfg" in node[2] or "cfg_scale" in node[2])]
    noise = [node for node in other_nodes if "noise_seed" in node[2] or re.search(r"sampl|noise", node[1], re.IGNORECASE)]

    sampler = pick(("sampler_name", "sampler"), False, sampling, nodes)
    if not sampler:
        # A custom sampler node has no sampler_name: the node is the sampler.
        # Its link used to be shown as text ("['56', 0]") in the Sampler filter.
        for _, _, inputs in nodes:
            link = inputs.get("sampler")
            source = prompt_json.get(str(link[0])) if isinstance(link, (list, tuple)) and len(link) == 2 else None
            if isinstance(source, dict) and source.get("class_type"):
                sampler = str(source["class_type"])
                base = (source.get("inputs") or {}).get("base_sampler")
                if isinstance(base, str) and base:
                    sampler = f"{sampler} ({base})"
                break

    derived = {
        "models": models,
        "loras": loras,
        "sampler": sampler or "",
        "steps": pick(("steps",), True, sampling, nodes),
        "cfg": pick(("cfg", "cfg_scale"), True, sampling, nodes),
        "seed": pick(("seed", "noise_seed"), True, sampling, noise, other_nodes, nodes),
    }
    prompt_seed = pick(("seed",), True, prompt_nodes)
    if prompt_seed is not None and prompt_seed != derived["seed"]:
        derived["prompt_seed"] = prompt_seed
    return derived


def _image_matches_query(item, query):
    metadata = item.get("metadata", {})
    derived = item.get("derived", {})
    annotations = item.get("annotations", {})

    search = (query.get("search", "") or "").strip().lower()
    if search:
        haystack = " ".join([
            item.get("filename", ""),
            item.get("relative_path", ""),
            str(metadata.get("umi_prompt", "")),
            str(metadata.get("umi_negative", "")),
            str(metadata.get("umi_input_prompt", "")),
            str(metadata.get("umi_input_negative", "")),
            str(metadata.get("prompt", "")),
            item.get("search_text", ""),
            " ".join(derived.get("models", [])),
            " ".join(derived.get("loras", [])),
            " ".join(annotations.get("tags", [])),
        ]).lower()
        if search not in haystack:
            return False

    if query.get("favorites") == "1" and not annotations.get("favorite"):
        return False

    date_from = _parse_date(query.get("date_from"))
    date_to = _parse_date(query.get("date_to"), end_of_day=True)
    if date_from and item.get("mtime", 0) < date_from:
        return False
    if date_to and item.get("mtime", 0) > date_to:
        return False

    for field, key in (("steps", "steps"), ("cfg", "cfg"), ("width", "width"), ("height", "height")):
        value = _coerce_number(derived.get(key) if key in derived else metadata.get(key))
        min_value = _coerce_number(query.get(f"{field}_min"))
        max_value = _coerce_number(query.get(f"{field}_max"))
        if min_value is not None and (value is None or value < min_value):
            return False
        if max_value is not None and (value is None or value > max_value):
            return False

    orientation = (query.get("orientation", "any") or "any").lower()
    width = _coerce_number(metadata.get("width"))
    height = _coerce_number(metadata.get("height"))
    if orientation == "portrait" and width is not None and height is not None and width >= height:
        return False
    if orientation == "landscape" and width is not None and height is not None and width <= height:
        return False
    if orientation == "square" and width is not None and height is not None and width != height:
        return False

    folder = query.get("folder")
    if folder and item.get("folder") != folder:
        return False

    def _matches_any(param, values):
        requested = {part.strip() for part in (query.get(param, "") or "").split(",") if part.strip()}
        return not requested or bool(requested.intersection(set(values)))

    if not _matches_any("models", derived.get("models", [])):
        return False
    if not _matches_any("loras", derived.get("loras", [])):
        return False
    if not _matches_any("samplers", [derived.get("sampler", "")]):
        return False
    if not _matches_any("tags", annotations.get("tags", [])):
        return False

    return True


def _facet_items(counter):
    return [{"name": name, "count": count} for name, count in counter.most_common() if name]


def _split_danbooru_tags(value):
    return [tag for tag in str(value or "").split() if tag]


def _load_danbooru_tag_cache():
    global DANBOORU_TAG_CACHE
    if DANBOORU_TAG_CACHE is not None:
        return DANBOORU_TAG_CACHE

    tags = set()
    tag_dir = os.path.join(BASE_DIR, "autocomplete-tags")
    if os.path.isdir(tag_dir):
        for csv_path in glob.glob(os.path.join(tag_dir, "*.csv")):
            if "danbooru" not in os.path.basename(csv_path).lower():
                continue
            try:
                with open(csv_path, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        tag = line.split(",", 1)[0].strip()
                        if tag:
                            tags.add(tag)
            except Exception as e:
                umi_debug_print(f"[UmiAI] Failed loading Danbooru tag cache from {csv_path}: {e}")
    DANBOORU_TAG_CACHE = tags
    return DANBOORU_TAG_CACHE


def _danbooru_tag_exists(tag):
    clean = str(tag or "").strip()
    return bool(clean) and clean in _load_danbooru_tag_cache()


def _normalize_danbooru_chunk(chunk):
    clean = str(chunk or "").strip()
    if not clean:
        return []
    if not re.search(r"\s", clean):
        return [clean]

    candidate = re.sub(r"\s+", "_", clean)
    if _danbooru_tag_exists(candidate):
        return [candidate]

    words = [word.strip() for word in clean.split() if word.strip()]
    tokens = []
    index = 0
    while index < len(words):
        matched = None
        max_words = min(4, len(words) - index)
        for size in range(max_words, 1, -1):
            candidate = "_".join(words[index:index + size])
            if _danbooru_tag_exists(candidate):
                matched = candidate
                index += size
                break
        if matched:
            tokens.append(matched)
        else:
            tokens.append(words[index])
            index += 1
    return tokens


def _normalize_danbooru_search_tags(value):
    raw = str(value or "").strip()
    if not raw:
        return ""

    tokens = []
    chunks = [part.strip() for part in re.split(r"[,;\n\r]+", raw) if part.strip()]
    for chunk in chunks:
        tokens.extend(_normalize_danbooru_chunk(chunk))

    normalized = []
    seen = set()
    for token in tokens:
        clean = token.strip().strip(",")
        if not clean:
            continue
        if ":" not in clean:
            clean = clean.replace(" ", "_")
        if clean not in seen:
            normalized.append(clean)
            seen.add(clean)
    return " ".join(normalized)


def _limit_danbooru_public_query(tags, has_auth):
    if has_auth:
        return tags

    content_tags = []
    meta_tags = []
    for token in str(tags or "").split():
        if ":" in token:
            meta_tags.append(token)
        else:
            content_tags.append(token)
    if len(content_tags) <= 2:
        return tags
    return " ".join(content_tags[:2] + meta_tags)


def _danbooru_media_variant_url(post, preferred_types):
    media_asset = post.get("media_asset")
    variants = media_asset.get("variants") if isinstance(media_asset, dict) else None
    if not isinstance(variants, list):
        return None
    by_type = {
        str(variant.get("type") or ""): variant.get("url")
        for variant in variants
        if isinstance(variant, dict) and variant.get("url")
    }
    for variant_type in preferred_types:
        url = by_type.get(variant_type)
        if url:
            return url
    for url in by_type.values():
        if url:
            return url
    return None


def _response_text_sample(response):
    try:
        return response.text[:1000]
    except Exception:
        return ""


def _is_cloudflare_challenge(response):
    text = _response_text_sample(response).lower()
    return response.status_code in (403, 503) and (
        "cloudflare" in text
        or "just a moment" in text
        or "enable javascript and cookies" in text
    )


def _danbooru_get_posts(params, headers, auth):
    try:
        from curl_cffi import requests as curl_requests
        curl_headers = dict(headers)
        curl_headers.pop("User-Agent", None)
        return curl_requests.get(
            f"{DANBOORU_BASE}/posts.json",
            params=params,
            headers=curl_headers,
            auth=auth,
            timeout=20,
            impersonate="chrome",
        )
    except ImportError:
        pass

    import requests
    return requests.get(
        f"{DANBOORU_BASE}/posts.json",
        params=params,
        headers=headers,
        auth=auth,
        timeout=20,
    )


def _is_allowed_danbooru_image_url(url):
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
    except Exception:
        return False
    return parsed.scheme == "https" and parsed.netloc.lower() in {
        "cdn.donmai.us",
        "danbooru.donmai.us",
    }


def _danbooru_image_proxy_url(url):
    if not url:
        return ""
    return "/umiapp/danbooru/image?" + urllib.parse.urlencode({"url": url})


def _danbooru_get_image(url):
    headers = {
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
        "Referer": f"{DANBOORU_BASE}/",
    }
    try:
        from curl_cffi import requests as curl_requests
        return curl_requests.get(
            url,
            headers=headers,
            timeout=30,
            impersonate="chrome",
        )
    except ImportError:
        pass

    import requests
    headers["User-Agent"] = "Mozilla/5.0"
    return requests.get(url, headers=headers, timeout=30)


def _danbooru_post_payload(post):
    categories = {
        "artist": _split_danbooru_tags(post.get("tag_string_artist")),
        "copyright": _split_danbooru_tags(post.get("tag_string_copyright")),
        "character": _split_danbooru_tags(post.get("tag_string_character")),
        "general": _split_danbooru_tags(post.get("tag_string_general")),
        "meta": _split_danbooru_tags(post.get("tag_string_meta")),
    }
    all_tags = []
    for tags in categories.values():
        for tag in tags:
            if tag not in all_tags:
                all_tags.append(tag)
    preview_url = post.get("preview_file_url") or _danbooru_media_variant_url(post, ("180x180", "360x360")) or post.get("large_file_url") or post.get("file_url")
    large_url = post.get("large_file_url") or _danbooru_media_variant_url(post, ("sample", "720x720", "original")) or post.get("file_url") or post.get("preview_file_url")
    file_url = post.get("file_url") or _danbooru_media_variant_url(post, ("original", "sample")) or post.get("large_file_url") or post.get("preview_file_url")
    return {
        "id": post.get("id"),
        "rating": post.get("rating"),
        "score": post.get("score"),
        "source": post.get("source") or "",
        "post_url": f"{DANBOORU_BASE}/posts/{post.get('id')}",
        "preview_url": _danbooru_image_proxy_url(preview_url),
        "large_url": _danbooru_image_proxy_url(large_url),
        "file_url": _danbooru_image_proxy_url(file_url),
        "source_preview_url": preview_url or "",
        "source_large_url": large_url or "",
        "source_file_url": file_url or "",
        "width": post.get("image_width"),
        "height": post.get("image_height"),
        "tags": categories,
        "all_tags": all_tags,
    }


def _target_lora_path(filename):
    return folder_paths.get_full_path("loras", filename)


def _lora_companion_paths(full_path):
    base, _ = os.path.splitext(full_path)
    candidates = [
        full_path,
        f"{base}.civitai.info",
        f"{base}.json",
    ]
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        candidates.append(f"{base}.preview{ext}")
        candidates.append(f"{base}{ext}")
    return candidates


def _resolved_lora_roots():
    """Realpath-resolved LoRA model roots; deletions must stay inside these."""
    try:
        candidates = folder_paths.get_folder_paths("loras") or []
    except Exception:
        candidates = []
    roots = []
    for root in candidates:
        try:
            if root and os.path.isdir(root):
                roots.append(os.path.realpath(root))
        except OSError:
            continue
    return roots


def _real_path_inside_any(path, roots):
    """Return the symlink-resolved path if it lies inside one of the resolved
    roots, else None. Resolving first means a symlinked directory inside a
    root cannot redirect operations outside it."""
    try:
        real = os.path.realpath(path)
    except OSError:
        return None
    real_cmp = os.path.normcase(real)
    for root in roots:
        root_cmp = os.path.normcase(root)
        try:
            if os.path.commonpath([real_cmp, root_cmp]) == root_cmp:
                return real
        except ValueError:
            continue
    return None


def _delete_lora_files_sync(lora_name):
    """Delete a LoRA file and its companion files. Returns (payload, status)."""
    full_path = _target_lora_path(lora_name)
    if not full_path or not os.path.exists(full_path):
        return {"success": False, "error": "LoRA not found"}, 404
    roots = _resolved_lora_roots()
    real_full = _real_path_inside_any(full_path, roots)
    if real_full is None or not os.path.isfile(real_full):
        return {"success": False, "error": "LoRA path is not a file inside the allowed LoRA folders"}, 400
    deleted = []
    lora_dir = os.path.dirname(full_path)
    for candidate in _lora_companion_paths(full_path):
        if not os.path.isfile(candidate):
            continue
        if _real_path_inside_any(candidate, roots) is None:
            continue
        os.remove(candidate)
        deleted.append(os.path.relpath(candidate, lora_dir).replace("\\", "/"))
    target_key = _lora_key(lora_name).lower()
    with _LORA_OVERRIDES_LOCK:
        overrides = _load_lora_overrides()
        next_overrides = {
            key: value for key, value in overrides.items()
            if _lora_key(key).lower() != target_key
        }
        if len(next_overrides) != len(overrides):
            _save_lora_overrides(next_overrides)
    with _CIVITAI_CACHE_LOCK:
        cache = _load_civitai_cache()
        next_cache = {
            key: value for key, value in cache.items()
            if _lora_key(key).lower() != target_key
        }
        if len(next_cache) != len(cache):
            _save_civitai_cache(next_cache)
    return {"success": True, "deleted": deleted}, 200


def _lora_overrides_path():
    return os.path.join(BASE_DIR, "lora_overrides.json")


def _load_json_file(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed loading {path}: {e}")
        return default


def _save_json_file(path, data):
    _atomic_write_json(path, data, indent=2)


def _load_lora_overrides():
    return _load_json_file(_lora_overrides_path(), {})


def _save_lora_overrides(data):
    _save_json_file(_lora_overrides_path(), data)


def _load_civitai_cache():
    return _load_json_file(os.path.join(BASE_DIR, "civitai_cache.json"), {})


def _save_civitai_cache(data):
    _save_json_file(os.path.join(BASE_DIR, "civitai_cache.json"), data)


def _merge_civitai_cache_entries(entries):
    """Merge freshly fetched entries into the on-disk Civitai cache under a
    lock, re-reading the file first so concurrent single/batch fetches cannot
    clobber each other's results with a stale snapshot."""
    if not entries:
        return
    with _CIVITAI_CACHE_LOCK:
        cache = _load_civitai_cache()
        cache.update(entries)
        _save_civitai_cache(cache)


def _to_civitai_red_url(value):
    if not isinstance(value, str):
        return value
    return value.replace(CIVITAI_LEGACY_BASE, CIVITAI_SITE_BASE).replace("http://civitai.com", CIVITAI_SITE_BASE)


def _normalize_civitai_entry(entry):
    if not isinstance(entry, dict):
        return {}
    normalized = dict(entry)
    for key in ("url", "model_url", "creator_url"):
        if key in normalized:
            normalized[key] = _to_civitai_red_url(normalized[key])
    if not normalized.get("url") and normalized.get("id"):
        normalized["url"] = f"{CIVITAI_SITE_BASE}/models/{normalized.get('id')}"
    return normalized


def _lora_key(name):
    return os.path.splitext(str(name or "").replace("/", "\\").strip())[0]


def _lora_basename(key):
    """Path-style-independent basename for cache keys from any OS."""
    return str(key or "").replace("\\", "/").rsplit("/", 1)[-1]


def _find_lora_cache_entry(cache, name):
    key = _lora_key(name).lower()
    base = _lora_basename(key)
    # A basename fallback is useful for caches created before folders were
    # recorded, but it must never shadow an exact path match.
    exact = _find_exact_lora_cache_entry(cache, name)
    if exact:
        return exact
    for cache_key, value in cache.items():
        normalized = _lora_key(cache_key).lower()
        if _lora_basename(normalized) == base:
            return _normalize_civitai_entry(value)
    return {}


def _find_exact_lora_cache_entry(cache, name):
    key = _lora_key(name).lower()
    for cache_key, value in cache.items():
        normalized = _lora_key(cache_key).lower()
        if normalized == key:
            return _normalize_civitai_entry(value)
    return {}


def _build_civitai_cache_index(cache):
    """One-pass index over the Civitai cache so a listing request does not
    rescan the whole cache per LoRA. Exact relative paths take priority over
    the first legacy basename match."""
    exact = {}
    by_base = {}
    for position, (cache_key, value) in enumerate(cache.items()):
        normalized = _lora_key(cache_key).lower()
        if normalized not in exact:
            exact[normalized] = (position, value)
        base = _lora_basename(normalized)
        if base not in by_base:
            by_base[base] = (position, value)
    return exact, by_base


def _find_lora_cache_entry_indexed(index, name):
    exact, by_base = index
    key = _lora_key(name).lower()
    base = _lora_basename(key)
    match = exact.get(key) or by_base.get(base)
    return _normalize_civitai_entry(match[1]) if match is not None else {}


def _sha256_file(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _lora_hash_cache_path():
    return os.path.join(BASE_DIR, "cache", "lora_hash_cache.json")


def _remember_lora_hash(lora_name, file_hash, size, mtime):
    """Keep the SHA-256 of a LoRA that Civitai does not know.

    A found LoRA keeps its hash in the Civitai cache entry. One that is not
    there has no entry, so every batch used to read the whole file again just
    to ask the same question.
    """
    try:
        with _LORA_HASH_CACHE_LOCK:
            path = _lora_hash_cache_path()
            data = _load_json_file(path, {})
            data[str(lora_name)] = {"sha256": file_hash, "hash_size": size, "hash_mtime": mtime}
            os.makedirs(os.path.dirname(path), exist_ok=True)
            _atomic_write_json(path, data, indent=None)
    except Exception as e:
        umi_debug_print(f"[UmiAI] Could not store LoRA hash for {lora_name}: {e}")


def _cached_lora_sha256(cache, lora_name, full_path):
    """Return (sha256, size, mtime) for a LoRA file, reusing the hash stored
    in the cache entry for this exact key when the file's size and mtime are
    unchanged. Avoids re-reading multi-GB files on repeat Civitai fetches."""
    stat = os.stat(full_path)
    remembered = _load_json_file(_lora_hash_cache_path(), {}).get(str(lora_name))
    for cached in (cache.get(lora_name), remembered):
        if isinstance(cached, dict):
            sha = cached.get("sha256")
            if sha and cached.get("hash_size") == stat.st_size and cached.get("hash_mtime") == stat.st_mtime:
                return sha, stat.st_size, stat.st_mtime
    return _sha256_file(full_path), stat.st_size, stat.st_mtime


def _civitai_tags(model):
    tags = model.get("tags") if isinstance(model, dict) else []
    if not isinstance(tags, list):
        return []
    clean = []
    for tag in tags:
        if isinstance(tag, dict):
            value = tag.get("name")
        else:
            value = tag
        value = str(value or "").strip()
        if value and value not in clean:
            clean.append(value)
    return clean


def _civitai_creator_name(model):
    if not isinstance(model, dict):
        return ""
    creator = model.get("creator")
    if isinstance(creator, dict):
        return str(creator.get("username") or creator.get("name") or "").strip()
    return str(creator or "").strip()


def _civitai_preview_url(version):
    images = version.get("images") if isinstance(version, dict) else []
    if not isinstance(images, list):
        return ""
    for image in images:
        if not isinstance(image, dict):
            continue
        url = image.get("url")
        if url:
            return str(url)
    return ""


def _preview_prompt_text(meta, *keys):
    if not isinstance(meta, dict):
        return ""
    for key in keys:
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _civitai_preview_prompts_from_images(images):
    if not isinstance(images, list):
        return []
    prompts = []
    for idx, image in enumerate(images):
        if not isinstance(image, dict):
            continue
        meta = image.get("meta") if isinstance(image.get("meta"), dict) else {}
        resources = image.get("resources") if isinstance(image.get("resources"), list) else []
        entry = {
            "index": idx + 1,
            "url": str(image.get("url") or ""),
            "prompt": _preview_prompt_text(meta, "prompt", "Prompt"),
            "negative_prompt": _preview_prompt_text(meta, "negativePrompt", "negative_prompt", "Negative prompt", "Negative Prompt"),
            "model": _preview_prompt_text(meta, "Model", "model", "checkpoint"),
            "sampler": _preview_prompt_text(meta, "sampler", "Sampler"),
            "scheduler": _preview_prompt_text(meta, "scheduler", "Schedule type", "Schedule Type"),
            "steps": meta.get("steps") or meta.get("Steps") or "",
            "cfg_scale": meta.get("cfgScale") or meta.get("cfg_scale") or meta.get("CFG scale") or "",
            "seed": meta.get("seed") or meta.get("Seed") or "",
            "size": _preview_prompt_text(meta, "Size", "size"),
            "resources": [
                {
                    "name": str(resource.get("name") or ""),
                    "type": str(resource.get("type") or ""),
                    "weight": resource.get("weight", ""),
                }
                for resource in resources
                if isinstance(resource, dict) and (resource.get("name") or resource.get("type"))
            ],
        }
        if any(entry.get(key) for key in ("prompt", "negative_prompt", "model", "sampler", "scheduler", "steps", "cfg_scale", "seed", "size", "resources")):
            prompts.append(entry)
    return prompts


def _civitai_preview_prompts(version):
    if not isinstance(version, dict):
        return []
    return _civitai_preview_prompts_from_images(version.get("images"))


def _civitai_nsfw_label(version, model):
    value = None
    if isinstance(model, dict):
        value = model.get("nsfw")
    if value is None and isinstance(version, dict):
        value = version.get("nsfw") or version.get("nsfwLevel")
    if value in (None, False, 0, "0", ""):
        return "None"
    if value is True:
        return "Yes"
    return str(value)


def _civitai_cache_entry_from_version(version):
    if not isinstance(version, dict):
        return {}
    model = version.get("model") if isinstance(version.get("model"), dict) else {}
    model_id = version.get("modelId") or model.get("id")
    version_id = version.get("id")
    trained_words = version.get("trainedWords") or version.get("triggerWords") or []
    if not isinstance(trained_words, list):
        trained_words = []
    entry = {
        "id": model_id,
        "model_version_id": version_id,
        "name": model.get("name") or version.get("modelName") or version.get("name") or "",
        "version_name": version.get("name") or "",
        "description": model.get("description") or version.get("description") or "",
        "tags": _civitai_tags(model),
        "creator": _civitai_creator_name(model),
        "url": f"{CIVITAI_SITE_BASE}/models/{model_id}" if model_id else "",
        "trigger_words": [str(word).strip() for word in trained_words if str(word).strip()],
        "base_model": version.get("baseModel") or version.get("base_model") or "",
        "preview_url": _civitai_preview_url(version),
        "preview_prompts": _civitai_preview_prompts(version),
        "nsfw": _civitai_nsfw_label(version, model),
    }
    return _normalize_civitai_entry({k: v for k, v in entry.items() if v not in (None, "", [])})


def _civitai_info_sidecar_from_entry(entry, version):
    data = dict(version) if isinstance(version, dict) else {}
    if entry:
        data.setdefault("modelId", entry.get("id"))
        data.setdefault("modelVersionId", entry.get("model_version_id"))
        data.setdefault("modelName", entry.get("name"))
        data.setdefault("name", entry.get("version_name") or entry.get("name"))
        data.setdefault("baseModel", entry.get("base_model"))
        data.setdefault("trainedWords", entry.get("trigger_words", []))
        data.setdefault("description", entry.get("description", ""))
        data.setdefault("preview_url", entry.get("preview_url", ""))
        data.setdefault("url", entry.get("url", ""))
    return data


def _fetch_civitai_version_by_hash(file_hash, api_token=None):
    import requests

    headers = {
        "Accept": "application/json",
        "User-Agent": "UmiAI-ComfyUI/1.0",
    }
    api_token = str(api_token or "").strip() or os.environ.get("CIVITAI_API_TOKEN") or os.environ.get("CIVITAI_API_KEY")
    if api_token:
        headers["Authorization"] = f"Bearer {api_token}"
    errors = []
    for base_url in (CIVITAI_SITE_BASE, CIVITAI_LEGACY_BASE):
        url = f"{base_url}/api/v1/model-versions/by-hash/{file_hash}"
        try:
            response = requests.get(url, headers=headers, timeout=30)
            if response.status_code == 404:
                errors.append(f"Not found on {base_url}")
                continue
            if response.status_code in (401, 403):
                errors.append(f"{base_url} returned HTTP {response.status_code}; set CIVITAI_API_TOKEN if this model needs account access")
                continue
            if response.status_code != 200:
                errors.append(f"{base_url} returned HTTP {response.status_code}")
                continue
            payload = response.json()
            if isinstance(payload, dict) and payload.get("error"):
                errors.append(f"{base_url}: {payload.get('error')}")
                continue
            return payload, base_url
        except Exception as e:
            errors.append(f"{base_url}: {e}")
    raise RuntimeError("; ".join(errors) or "CivitAI lookup failed")


def _write_lora_metadata_files(full_path, entry, version, mode):
    base, _ = os.path.splitext(full_path)
    if mode == "update_missing":
        civitai_path = f"{base}.civitai.info"
        json_path = f"{base}.json"
        if not os.path.exists(civitai_path):
            _save_json_file(civitai_path, _civitai_info_sidecar_from_entry(entry, version))
        if not os.path.exists(json_path):
            _save_json_file(json_path, entry)
        return
    if mode in {"replace_civitai_info", "replace_json_and_civitai", "replace_all"}:
        _save_json_file(f"{base}.civitai.info", _civitai_info_sidecar_from_entry(entry, version))
    if mode in {"replace_json_info", "replace_json_and_civitai", "replace_all"}:
        _save_json_file(f"{base}.json", entry)


def _lora_preview_paths(full_path):
    base, _ = os.path.splitext(full_path)
    paths = []
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        paths.extend((f"{base}.preview{ext}", f"{base}{ext}"))
    return paths


def _validated_preview_bytes(data):
    if not data:
        raise ValueError("Preview image is empty")
    if len(data) > 25 * 1024 * 1024:
        raise ValueError("Preview image exceeds the 25 MB limit")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as image:
            image_format = str(image.format or "").upper()
            image.verify()
    except Exception as e:
        raise ValueError(f"Invalid preview image: {e}") from e
    extensions = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
    if image_format not in extensions:
        raise ValueError("Preview must be a PNG, JPEG, or WebP image")
    return extensions[image_format]


def _write_lora_preview(full_path, data, replace=True):
    ext = _validated_preview_bytes(data)
    base, _ = os.path.splitext(full_path)
    destination = f"{base}.preview{ext}"
    temp_path = f"{destination}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(temp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
        if replace:
            for candidate in _lora_preview_paths(full_path):
                if candidate != destination and os.path.isfile(candidate):
                    os.remove(candidate)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
    return destination


def _download_lora_preview(full_path, url, replace=True):
    if not str(url or "").lower().startswith(("https://", "http://")):
        raise ValueError("CivitAI did not provide a preview URL")
    import requests
    response = requests.get(
        url,
        headers={"Accept": "image/*", "User-Agent": "UmiAI-ComfyUI/1.0"},
        stream=True,
        timeout=30,
    )
    response.raise_for_status()
    content_length = _safe_int(response.headers.get("Content-Length"), 0, minimum=0)
    if content_length > 25 * 1024 * 1024:
        raise ValueError("Preview image exceeds the 25 MB limit")
    data = bytearray()
    for chunk in response.iter_content(64 * 1024):
        if not chunk:
            continue
        data.extend(chunk)
        if len(data) > 25 * 1024 * 1024:
            raise ValueError("Preview image exceeds the 25 MB limit")
    return _write_lora_preview(full_path, bytes(data), replace=replace)


def _update_lora_preview_from_entry(full_path, entry, mode):
    has_preview = any(os.path.isfile(path) for path in _lora_preview_paths(full_path))
    should_replace = mode in {"replace_previews", "replace_all"}
    should_fill = mode == "update_missing" and not has_preview
    if not should_replace and not should_fill:
        return False, ""
    try:
        _download_lora_preview(full_path, entry.get("preview_url"), replace=should_replace)
        return True, ""
    except Exception as e:
        return False, str(e)


def _fetch_and_cache_lora_civitai(lora_name, cache, mode="update_missing", api_token=None):
    full_path = _target_lora_path(lora_name)
    if not full_path or not os.path.exists(full_path):
        return {"success": False, "error": "LoRA not found", "lora_name": lora_name}
    real_full = _real_path_inside_any(full_path, _resolved_lora_roots())
    if real_full is None or not os.path.isfile(real_full):
        return {"success": False, "error": "LoRA is outside the allowed LoRA folders", "lora_name": lora_name}
    full_path = real_full

    # Mutation must never trust an ambiguous legacy basename match: doing so
    # can write another folder's metadata beside this LoRA.
    existing = _find_exact_lora_cache_entry(cache, lora_name)
    if existing and mode == "update_missing":
        _write_lora_metadata_files(full_path, existing, existing, mode)
        preview_updated, preview_error = _update_lora_preview_from_entry(full_path, existing, mode)
        result = {
            "success": True,
            "cached": True,
            "updated": preview_updated,
            "preview_updated": preview_updated,
            "entry": existing,
        }
        if preview_error:
            result["warning"] = f"Metadata updated, but preview download failed: {preview_error}"
        return result

    try:
        file_hash, file_size, file_mtime = _cached_lora_sha256(cache, lora_name, full_path)
    except Exception as e:
        return {"success": False, "error": str(e), "lora_name": lora_name}
    try:
        version, source = _fetch_civitai_version_by_hash(file_hash, api_token=api_token)
    except Exception as e:
        # The lookup failed, not the hashing. Keep the hash so the next
        # attempt costs one request instead of another full read of the file.
        _remember_lora_hash(lora_name, file_hash, file_size, file_mtime)
        return {"success": False, "error": str(e), "lora_name": lora_name}

    entry = _civitai_cache_entry_from_version(version)
    if not entry:
        return {"success": False, "error": "CivitAI response did not include model info", "lora_name": lora_name}

    entry["sha256"] = file_hash
    entry["hash_size"] = file_size
    entry["hash_mtime"] = file_mtime
    cache[lora_name] = entry
    _write_lora_metadata_files(full_path, entry, version, mode)
    preview_updated, preview_error = _update_lora_preview_from_entry(full_path, entry, mode)
    result = {
        "success": True,
        "cached": False,
        "updated": True,
        "preview_updated": preview_updated,
        "source": source,
        "entry": entry,
    }
    if preview_error:
        result["warning"] = f"Metadata updated, but preview download failed: {preview_error}"
    return result


@lru_cache(maxsize=256)
def _cached_lora_sidecar_json(path, mtime_ns, ctime_ns, size):
    # Stat fields form the freshness key. Failed parses are never cached.
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_lora_sidecar_json(full_path, suffix):
    base, _ = os.path.splitext(full_path)
    path = f"{base}{suffix}"
    try:
        stat = os.stat(path)
        # Avoid retaining unusually large metadata files in memory.
        if stat.st_size > 256 * 1024:
            return _load_json_file(path, {})
        value = _cached_lora_sidecar_json(path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        return copy.deepcopy(value) if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_lora_metadata_tags(full_path):
    tags = []
    try:
        from safetensors import safe_open
        with safe_open(full_path, framework="pt", device="cpu") as f:
            metadata = f.metadata() or {}
        raw = metadata.get("ss_tag_frequency") or metadata.get("tag_frequency")
        if raw:
            data = json.loads(raw) if isinstance(raw, str) else raw
            counts = Counter()
            if isinstance(data, dict):
                for value in data.values():
                    if isinstance(value, dict):
                        for tag, count in value.items():
                            try:
                                counts[str(tag)] += int(count)
                            except Exception:
                                counts[str(tag)] += 1
            tags = [{"tag": tag, "count": count} for tag, count in counts.most_common()]
    except Exception as e:
        umi_debug_print(f"[UmiAI] Could not read LoRA internal tags: {e}")
    return tags


def _collect_loras_sync(force=False):
    """Blocking LoRA collection (filename listing, stat, preview probing,
    sidecar JSON reads, cache/override merging); called via asyncio.to_thread
    so the listing does not stall the aiohttp event loop."""
    loras = []
    base_models = set()
    if force:
        _cached_lora_sidecar_json.cache_clear()
    overrides = _load_lora_overrides()
    civitai_index = _build_civitai_cache_index(_load_civitai_cache())
    for name in _get_lora_filename_list(force=force):
        full_path = _target_lora_path(name)
        if not full_path:
            continue
        base, _ = os.path.splitext(full_path)
        rel_folder = os.path.dirname(name).replace("\\", "/") or "(root)"
        try:
            stat = os.stat(full_path)
            file_size = stat.st_size
            file_mtime = stat.st_mtime
        except Exception:
            file_size = 0
            file_mtime = 0

        local_preview = None
        preview_mtime = 0
        for ext in [".preview.png", ".preview.jpg", ".preview.jpeg", ".preview.webp", ".png", ".jpg", ".jpeg", ".webp"]:
            preview_candidate = f"{base}{ext}"
            if os.path.exists(preview_candidate):
                local_preview = name.rsplit(".", 1)[0] + ext
                try:
                    preview_mtime = os.path.getmtime(preview_candidate)
                except OSError:
                    preview_mtime = 0
                break

        override = overrides.get(name) or overrides.get(_lora_key(name)) or {}
        civitai = _find_lora_cache_entry_indexed(civitai_index, name)
        info = _read_lora_sidecar_json(full_path, ".civitai.info")
        local_json = _read_lora_sidecar_json(full_path, ".json")
        civitai_info_tags = []
        for source in (info, civitai):
            words = source.get("trainedWords") or source.get("trigger_words") or source.get("triggerWords") or []
            if isinstance(words, list):
                civitai_info_tags.extend(str(word) for word in words if str(word).strip())
        base_model = override.get("base_model") or civitai.get("base_model") or info.get("baseModel") or info.get("base_model") or ""
        preview_prompts = civitai.get("preview_prompts")
        if not isinstance(preview_prompts, list):
            preview_prompts = _civitai_preview_prompts_from_images(info.get("images"))
        if base_model:
            base_models.add(str(base_model))

        loras.append({
            "name": name,
            "filename": name,
            "folder": rel_folder,
            "size": file_size,
            "mtime": file_mtime,
            "civitai": civitai,
            "override": override,
            "local": local_json,
            "local_preview": local_preview,
            "preview_mtime": preview_mtime,
            "civitai_info_tags": sorted(set(civitai_info_tags)),
            "preview_prompts": preview_prompts,
            "base_model": str(base_model),
            "tags": civitai.get("tags", []) if isinstance(civitai.get("tags", []), list) else [],
        })
    return {"loras": loras, "base_models": sorted(base_models)}


@PromptServer.instance.routes.get("/umiapp/loras")
async def get_loras(request):
    force = str(request.query.get("force", "")).lower() in {"1", "true", "yes"}
    try:
        payload = await asyncio.to_thread(_collect_loras_sync, force)
    except Exception as e:
        print(f"[UmiAI] /umiapp/loras failed: {e}")
        traceback.print_exc()
        return web.json_response({
            "success": False,
            "error": f"LoRA listing failed on the server ({type(e).__name__}). Check the ComfyUI log for details.",
            "loras": [],
            "base_models": [],
        }, status=500)
    return web.json_response(payload)


@PromptServer.instance.routes.post("/umiapp/loras/internal_tags")
async def get_lora_internal_tags(request):
    try:
        data = await request.json()
        lora_name = data.get("lora_name") or data.get("filename")
        full_path = _target_lora_path(lora_name)
        if not full_path or not os.path.exists(full_path):
            return web.json_response({"success": False, "error": "LoRA not found", "tag_pairs": []}, status=404)
        return web.json_response({"success": True, "tag_pairs": _read_lora_metadata_tags(full_path)})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e), "tag_pairs": []}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/overrides/save")
async def save_lora_override(request):
    try:
        data = await request.json()
        lora_name = data.get("lora_name")
        override = data.get("override") or {}
        if not lora_name or not isinstance(override, dict):
            return web.json_response({"success": False, "error": "Invalid override"}, status=400)
        if "activation_text" in override:
            # The text is what the user edits. The browser sends its previous
            # override back alongside it, so an existing activation_tags list
            # must not win: it did, and every edit after the first was ignored
            # by cards, search and Insert.
            override["activation_tags"] = [part.strip() for part in str(override.get("activation_text") or "").split(",") if part.strip()]
        with _LORA_OVERRIDES_LOCK:
            overrides = _load_lora_overrides()
            overrides[lora_name] = override
            _save_lora_overrides(overrides)
        return web.json_response({"success": True, "override": override})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/upload_preview")
async def upload_lora_preview(request):
    try:
        reader = await request.multipart()
        lora_name = ""
        image_bytes = bytearray()
        too_large = False
        async for part in reader:
            if part.name == "lora_name":
                lora_name = (await part.text()).strip()
            elif part.name == "image":
                while True:
                    chunk = await part.read_chunk()
                    if not chunk:
                        break
                    image_bytes.extend(chunk)
                    if len(image_bytes) > 25 * 1024 * 1024:
                        too_large = True
                        break
        if too_large:
            return web.json_response({"success": False, "error": "Preview image exceeds the 25 MB limit"}, status=413)
        full_path = _target_lora_path(lora_name)
        if not full_path or not os.path.exists(full_path) or not image_bytes:
            return web.json_response({"success": False, "error": "Missing LoRA or image"}, status=400)
        real_full = _real_path_inside_any(full_path, _resolved_lora_roots())
        if real_full is None or not os.path.isfile(real_full):
            return web.json_response({"success": False, "error": "LoRA is outside the allowed LoRA folders"}, status=400)
        full_path = real_full
        try:
            preview_path = await asyncio.to_thread(_write_lora_preview, full_path, bytes(image_bytes), True)
        except ValueError as e:
            return web.json_response({"success": False, "error": str(e)}, status=400)
        with _LORA_OVERRIDES_LOCK:
            overrides = _load_lora_overrides()
            override = overrides.get(lora_name, {})
            if isinstance(override, dict) and override.pop("preview_url", None) is not None:
                overrides[lora_name] = override
                _save_lora_overrides(overrides)
        return web.json_response({"success": True, "preview": os.path.basename(preview_path)})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/preview/replace_url")
async def replace_lora_preview_url(request):
    try:
        data = await request.json()
        lora_name = data.get("lora_name")
        url = _to_civitai_red_url(str(data.get("url") or "").strip())
        if not lora_name or not re.match(r'^https?://', url, flags=re.IGNORECASE):
            return web.json_response({"success": False, "error": "Invalid LoRA or URL"}, status=400)
        with _LORA_OVERRIDES_LOCK:
            overrides = _load_lora_overrides()
            override = overrides.get(lora_name, {})
            if not isinstance(override, dict):
                override = {}
            override["preview_url"] = url
            overrides[lora_name] = override
            _save_lora_overrides(overrides)
        return web.json_response({"success": True, "override": override})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/manage/open")
async def open_lora_folder(request):
    try:
        data = await request.json()
        lora_name = data.get("filename") or data.get("lora_name")
        full_path = _target_lora_path(lora_name)
        if not full_path or not os.path.exists(full_path):
            return web.json_response({"success": False, "error": "LoRA not found"}, status=404)
        folder = os.path.dirname(full_path)
        if os.name == "nt":
            os.startfile(folder)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
        return web.json_response({"success": True})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/manage/delete")
async def delete_lora_files(request):
    try:
        data = await request.json()
        lora_name = data.get("filename") or data.get("lora_name")
        payload, status = await asyncio.to_thread(_delete_lora_files_sync, lora_name)
        return web.json_response(payload, status=status)
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/civitai/single")
async def fetch_lora_civitai_single(request):
    try:
        data = await request.json()
        lora_name = data.get("lora_name")
        mode = data.get("mode") or "replace_civitai_info"
        api_token = data.get("api_token")
        if not lora_name:
            return web.json_response({"success": False, "error": "Missing LoRA name"}, status=400)
        cache = _load_civitai_cache()
        # Hashing the LoRA file and the network fetch are blocking; keep them
        # off the aiohttp event loop so the ComfyUI UI stays responsive.
        result = await asyncio.to_thread(
            _fetch_and_cache_lora_civitai, lora_name, cache, mode=mode, api_token=api_token
        )
        if result.get("success") and result.get("updated") and result.get("entry"):
            await asyncio.to_thread(_merge_civitai_cache_entries, {lora_name: result.get("entry")})
        status = 200 if result.get("success") else 502
        return web.json_response(result, status=status)
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/loras/civitai/batch")
async def fetch_lora_civitai_batch(request):
    try:
        data = await request.json()
        mode = data.get("mode") or "update_missing"
        requested_loras = data.get("loras")
        api_token = data.get("api_token")
        cache = _load_civitai_cache()
        names = requested_loras if isinstance(requested_loras, list) and requested_loras else _get_lora_filename_list()
        if not _CIVITAI_BATCH_GUARD.acquire(blocking=False):
            return web.json_response({
                "success": False,
                "error": "A Civitai batch fetch is already running.",
                "count": 0,
            }, status=409)
        try:
            count = 0
            cached = 0
            errors = []
            updated_entries = {}
            try:
                for name in names:
                    # Per-file hashing + fetch is blocking; run off the event loop.
                    result = await asyncio.to_thread(
                        _fetch_and_cache_lora_civitai, str(name), cache, mode=mode, api_token=api_token
                    )
                    if result.get("success"):
                        count += 1
                        if result.get("cached"):
                            cached += 1
                        elif result.get("entry"):
                            updated_entries[str(name)] = result.get("entry")
                    else:
                        errors.append({
                            "lora_name": name,
                            "error": result.get("error") or "Unknown error",
                        })
                    if len(updated_entries) >= 10:
                        # Save as we go. A long batch that is interrupted (tab
                        # closed, server stopped) used to lose every result,
                        # hashes included, and start from nothing next time.
                        await asyncio.to_thread(_merge_civitai_cache_entries, dict(updated_entries))
                        updated_entries.clear()
            finally:
                if updated_entries:
                    # Not awaited: this also runs while the request is being
                    # cancelled, when another await would be cancelled too.
                    _merge_civitai_cache_entries(updated_entries)
        finally:
            _CIVITAI_BATCH_GUARD.release()
        return web.json_response({
            "success": True,
            "count": count,
            "cached": cached,
            "updated": max(0, count - cached),
            "errors": errors[:100],
            "error_count": len(errors),
        })
    except Exception as e:
        return web.json_response({"success": False, "error": str(e), "count": 0}, status=500)


@PromptServer.instance.routes.get("/umiapp/danbooru/search")
async def danbooru_search(request):
    query = _normalize_danbooru_search_tags(request.query.get("tags", ""))
    rating = (request.query.get("rating", "") or "").strip()
    page = _safe_int(request.query.get("page", 1), 1, minimum=1)
    limit = _safe_int(request.query.get("limit", 24), 24, minimum=1, maximum=100)

    tags = query
    rating_map = {
        "general": "g",
        "sensitive": "s",
        "questionable": "q",
        "explicit": "e",
    }
    rating_value = rating_map.get(rating, rating)
    if rating_value and rating_value != "any" and f"rating:{rating_value}" not in tags:
        tags = f"{tags} rating:{rating_value}".strip()

    try:
        headers = {
            "Accept": "application/json",
            "User-Agent": "UmiAI-ComfyUI/1.0",
        }
        auth = None
        danbooru_login = os.environ.get("DANBOORU_LOGIN")
        danbooru_api_key = os.environ.get("DANBOORU_API_KEY")
        if danbooru_login and danbooru_api_key:
            auth = (danbooru_login, danbooru_api_key)
        tags = _limit_danbooru_public_query(tags, bool(auth))
        # Synchronous HTTP client; run off the event loop.
        response = await asyncio.to_thread(
            _danbooru_get_posts, {"tags": tags, "limit": limit, "page": page}, headers, auth
        )
        if response.status_code != 200:
            error = f"Danbooru returned HTTP {response.status_code}"
            if _is_cloudflare_challenge(response):
                error += "; Cloudflare blocked the backend request. Install curl_cffi or try again later."
            return web.json_response({
                "success": False,
                "error": error,
                "posts": [],
            }, status=502)
        try:
            posts = response.json()
        except Exception:
            return web.json_response({
                "success": False,
                "error": "Danbooru returned a non-JSON response",
                "posts": [],
            }, status=502)
        if not isinstance(posts, list):
            posts = []
        payload_posts = [_danbooru_post_payload(post) for post in posts if isinstance(post, dict)]
        umi_debug_print(f"[UmiAI] Danbooru search query='{tags}' status={response.status_code} posts={len(payload_posts)}")
        return web.json_response({
            "success": True,
            "query": tags,
            "page": page,
            "limit": limit,
            "count": len(payload_posts),
            "posts": payload_posts,
        })
    except Exception as e:
        return web.json_response({"success": False, "error": str(e), "posts": []}, status=500)


@PromptServer.instance.routes.get("/umiapp/danbooru/image")
async def danbooru_image(request):
    url = request.query.get("url", "")
    if not _is_allowed_danbooru_image_url(url):
        return web.Response(status=400, text="Invalid Danbooru image URL")
    try:
        # Synchronous HTTP client; run off the event loop.
        response = await asyncio.to_thread(_danbooru_get_image, url)
        if response.status_code != 200:
            return web.Response(status=502, text=f"Danbooru image returned HTTP {response.status_code}")
        content_type = response.headers.get("content-type") or "application/octet-stream"
        return web.Response(
            body=response.content,
            content_type=content_type.split(";", 1)[0],
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except Exception as e:
        return web.Response(status=502, text=str(e))


def _series_import_manifest_root():
    return os.path.join(BASE_DIR, "cache", "series_imports")


@PromptServer.instance.routes.get("/umiapp/series-import/search")
async def series_import_search(request):
    query = (request.query.get("query", "") or "").strip()
    media_type = (request.query.get("type", "ANIME") or "ANIME").upper()
    page = _safe_int(request.query.get("page"), 1, minimum=1, maximum=1000)
    if not query:
        return web.json_response({"success": True, "items": [], "page_info": {"current_page": 1, "has_next_page": False}})
    try:
        result = await asyncio.to_thread(series_importer.search_anilist_media, query, media_type, page)
        return web.json_response({"success": True, **result})
    except Exception as e:
        umi_debug_print(f"[UmiAI] AniList series search failed: {e}")
        return web.json_response({"success": False, "error": str(e), "items": []}, status=502)


@PromptServer.instance.routes.get("/umiapp/series-import/characters")
async def series_import_characters(request):
    media_id = _safe_int(request.query.get("media_id"), 0, minimum=0)
    character_limit = _safe_int(request.query.get("limit"), 250, minimum=0, maximum=2000)
    if not media_id:
        return web.json_response({"success": False, "error": "A valid AniList media ID is required"}, status=400)
    try:
        media, characters = await asyncio.to_thread(
            series_importer.fetch_anilist_characters, media_id, character_limit
        )
        result = await asyncio.to_thread(
            series_importer.enrich_characters,
            media,
            characters,
            os.path.join(BASE_DIR, "autocomplete-tags"),
        )
        return web.json_response({"success": True, **result})
    except Exception as e:
        umi_debug_print(f"[UmiAI] Series character import failed for AniList {media_id}: {e}")
        return web.json_response({"success": False, "error": str(e), "characters": []}, status=502)


@PromptServer.instance.routes.post("/umiapp/series-import/variants")
async def series_import_variants(request):
    try:
        data = await request.json()
        tags = data.get("tags") if isinstance(data, dict) else []
        if not isinstance(tags, list):
            return web.json_response({"success": False, "error": "tags must be a list"}, status=400)
        tags = list(dict.fromkeys(str(tag or "").strip() for tag in tags if str(tag or "").strip()))[:100]
        index = await asyncio.to_thread(series_importer.load_tag_index, os.path.join(BASE_DIR, "autocomplete-tags"))
        results = {}
        errors = {}
        online_disabled_error = None
        for position, tag in enumerate(tags):
            local = series_importer.discover_local_variants(tag, index)
            if online_disabled_error:
                online = []
                errors[tag] = online_disabled_error
            else:
                try:
                    online = await asyncio.to_thread(
                        series_importer.discover_online_variants,
                        tag,
                        index,
                        100,
                        0.10 if position else 0.0,
                    )
                except Exception as e:
                    online = []
                    errors[tag] = str(e)
                    if "403" in str(e) or "cloudflare" in str(e).lower():
                        online_disabled_error = str(e)
            merged = {}
            for variant in [*local, *online]:
                current = merged.get(variant["tag"])
                if current is None or variant.get("verified"):
                    merged[variant["tag"]] = variant
            results[tag] = sorted(merged.values(), key=lambda item: (-item.get("post_count", 0), item["tag"]))
        return web.json_response({"success": True, "variants": results, "errors": errors})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e), "variants": {}}, status=500)


@PromptServer.instance.routes.post("/umiapp/series-import/write")
async def series_import_write(request):
    try:
        data = await request.json()
        if not isinstance(data, dict):
            return web.json_response({"success": False, "error": "Invalid request body"}, status=400)
        characters = data.get("characters")
        if not isinstance(characters, list) or len(characters) > 1000:
            return web.json_response({"success": False, "error": "characters must be a list of at most 1000 entries"}, status=400)
        result = await asyncio.to_thread(
            series_importer.write_wildcard_import,
            data,
            _wildcard_root(),
            _series_import_manifest_root(),
        )
        return web.json_response(result)
    except ValueError as e:
        return web.json_response({"success": False, "error": str(e)}, status=400)
    except Exception as e:
        umi_debug_print(f"[UmiAI] Series wildcard write failed: {e}")
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.get("/umiapp/series-import/manifests")
async def series_import_manifests(request):
    manifest_id = (request.query.get("id", "") or "").strip()
    try:
        if manifest_id:
            manifest = await asyncio.to_thread(series_importer.read_manifest, _series_import_manifest_root(), manifest_id)
            if manifest is None:
                return web.json_response({"success": False, "error": "Import manifest not found"}, status=404)
            return web.json_response({"success": True, "manifest": manifest})
        items = await asyncio.to_thread(series_importer.list_manifests, _series_import_manifest_root())
        return web.json_response({"success": True, "items": items})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e), "items": []}, status=500)


def _scan_images_sync(query):
    """Blocking image scan body; called via asyncio.to_thread."""
    output_root = _image_output_root()
    recursive = query.get("recursive", "1") != "0"
    quick = query.get("quick", "0") == "1"
    limit = _safe_int(query.get("limit"), 30, minimum=1, maximum=200)
    offset = _safe_int(query.get("offset"), 0, minimum=0)
    sort_mode = query.get("sort", "newest")
    annotations = _load_image_annotations().get("items", {})
    scan_cache = _load_image_scan_cache()
    cache_changed = _upgrade_image_scan_cache(scan_cache)
    cache_items = scan_cache.setdefault("items", {})
    seen_paths = set()
    image_exts = {".png", ".jpg", ".jpeg", ".webp"}

    all_items = []
    walker = os.walk(output_root) if recursive else [(output_root, [], os.listdir(output_root) if os.path.isdir(output_root) else [])]
    for root, _, files in walker:
        for filename in files:
            ext = os.path.splitext(filename)[1].lower()
            if ext not in image_exts:
                continue
            path = os.path.join(root, filename)
            if not _is_path_inside(path, output_root):
                continue
            try:
                stat = os.stat(path)
            except OSError:
                continue
            relative_path = os.path.relpath(path, output_root).replace("\\", "/")
            seen_paths.add(relative_path)
            metadata, derived, changed, metadata_complete = _cached_image_metadata(cache_items, relative_path, stat, path, quick)
            cache_changed = cache_changed or changed
            item_annotations = annotations.get(relative_path) or annotations.get(filename) or {}
            if not isinstance(item_annotations, dict):
                item_annotations = {}
            item_annotations.setdefault("tags", [])
            item_annotations.setdefault("favorite", False)
            folder = os.path.dirname(relative_path).replace("\\", "/") or "(root)"
            item = {
                "filename": filename,
                "relative_path": relative_path,
                "folder": folder,
                # Filled in for the returned page only; see _page_item below.
                "url": None,
                "thumbnail_url": f"{stat.st_mtime_ns}-{stat.st_ctime_ns}-{stat.st_size}",
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "metadata": metadata,
                "derived": derived,
                "metadata_complete": metadata_complete,
                "annotations": item_annotations,
                # Server-side only: matched by the search box, never sent.
                "search_text": (cache_items.get(relative_path) or {}).get("search", ""),
            }
            all_items.append(item)

    stale_paths = [path for path in cache_items if path not in seen_paths
                   and (recursive or "/" not in path)]
    for path in stale_paths:
        cache_items.pop(path, None)
        cache_changed = True
    if cache_changed:
        _save_image_scan_cache(scan_cache)

    items = [item for item in all_items if _image_matches_query(item, query)]

    def _sort_number(item, key, *, metadata=False):
        source = item.get("metadata", {}) if metadata else item.get("derived", {})
        value = _coerce_number(source.get(key))
        # Unknown values belong at the end of descending numeric sorts.
        return float("-inf") if value is None else value

    def _resolution_pixels(item):
        metadata = item.get("metadata", {})
        width = _coerce_number(metadata.get("width"))
        height = _coerce_number(metadata.get("height"))
        if width is None or height is None:
            return float("-inf")
        return width * height

    if sort_mode == "oldest":
        items.sort(key=lambda item: item.get("mtime", 0))
    elif sort_mode == "name":
        items.sort(key=lambda item: item.get("relative_path", "").lower())
    elif sort_mode == "size":
        items.sort(key=lambda item: item.get("size", 0), reverse=True)
    elif sort_mode == "resolution":
        items.sort(key=_resolution_pixels, reverse=True)
    elif sort_mode in {"steps", "cfg", "seed"}:
        items.sort(key=lambda item: _sort_number(item, sort_mode), reverse=True)
    else:
        items.sort(key=lambda item: item.get("mtime", 0), reverse=True)

    # Facets are disjunctive: when Model A is selected, keep Model B visible so
    # the user can add it as an OR filter.  Counting only the already-filtered
    # result made every disjoint option disappear after the first click.
    def _facet_source(*excluded_params):
        if not any(query.get(param) for param in excluded_params):
            # Nothing to relax: this facet sees exactly the filtered result, so
            # five more passes over every image would only recompute `items`.
            return items
        facet_query = dict(query)
        for param in excluded_params:
            facet_query.pop(param, None)
        return [item for item in all_items if _image_matches_query(item, facet_query)]

    def _page_item(item):
        # URLs are only needed for the images actually sent. Building them for
        # the whole folder on every request was a fifth of the scan time.
        page_item = {key: value for key, value in item.items() if key != "search_text"}
        page_item["url"] = _image_url(item["relative_path"])
        page_item["thumbnail_url"] = "/umiapp/images/thumbnail?" + urllib.parse.urlencode({
            "relative_path": item["relative_path"], "v": item["thumbnail_url"]})
        return page_item

    folder_counts = Counter(item.get("folder", "") for item in _facet_source("folder"))
    model_counts = Counter(model for item in _facet_source("models") for model in item.get("derived", {}).get("models", []))
    lora_counts = Counter(lora for item in _facet_source("loras") for lora in item.get("derived", {}).get("loras", []))
    sampler_counts = Counter(item.get("derived", {}).get("sampler", "") for item in _facet_source("samplers"))
    tag_counts = Counter(tag for item in _facet_source("tags") for tag in item.get("annotations", {}).get("tags", []))

    return {
        "images": [_page_item(item) for item in items[offset:offset + limit]],
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "cache": {"items": len(cache_items), "updated": cache_changed},
        "facets": {
            "folders": _facet_items(folder_counts),
            "models": _facet_items(model_counts),
            "loras": _facet_items(lora_counts),
            "samplers": _facet_items(sampler_counts),
            "tags": _facet_items(tag_counts),
        },
    }


@PromptServer.instance.routes.get("/umiapp/images/scan")
async def scan_images(request):
    # The scan walks the output folder and reads image metadata; keep that
    # blocking work off the aiohttp event loop.
    query = dict(request.query)
    try:
        # Only share identical requests that are currently running. Completed
        # results are not retained, so Refresh and later requests stay fresh.
        key = (asyncio.get_running_loop(), tuple(sorted(query.items())))
        task = _IMAGE_SCAN_TASKS.get(key)
        if task is None or task.done():
            task = asyncio.create_task(asyncio.to_thread(_scan_images_sync, query))
            _IMAGE_SCAN_TASKS[key] = task
            def finished(done):
                if _IMAGE_SCAN_TASKS.get(key) is done:
                    _IMAGE_SCAN_TASKS.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Retrieve failures even if all callers left.
            task.add_done_callback(finished)
        payload = await asyncio.shield(task)
    except Exception as e:
        # Full details (which may include local paths) go to the server log;
        # the response carries only a concise, path-free summary.
        print(f"[UmiAI] /umiapp/images/scan failed: {e}")
        traceback.print_exc()
        return web.json_response({
            "success": False,
            "error": f"Image scan failed on the server ({type(e).__name__}). Check the ComfyUI log for details.",
            "images": [],
            "total": 0,
            "facets": {},
            "limit": _safe_int(query.get("limit"), 30, minimum=1, maximum=200),
            "offset": _safe_int(query.get("offset"), 0, minimum=0),
        }, status=500)
    return web.json_response(payload)


@PromptServer.instance.routes.post("/umiapp/images/annotations/update")
async def update_image_annotations(request):
    try:
        data = await request.json()
        relative_path = str(data.get("relative_path", "")).replace("\\", "/").strip("/")
        if not relative_path:
            return web.json_response({"success": False, "error": "Missing relative_path"}, status=400)

        output_root = _image_output_root()
        target = _safe_join(output_root, relative_path)
        if not target:
            return web.json_response({"success": False, "error": "Invalid image path"}, status=400)

        with _IMAGE_ANNOTATIONS_LOCK:
            annotations = _load_image_annotations()
            items = annotations.setdefault("items", {})
            item = items.get(relative_path, {})
            if not isinstance(item, dict):
                item = {}

            if "favorite" in data:
                item["favorite"] = bool(data.get("favorite"))
            if "tags" in data:
                tags = data.get("tags") or []
                if not isinstance(tags, list):
                    tags = []
                item["tags"] = sorted({str(tag).strip() for tag in tags if str(tag).strip()})

            item.setdefault("tags", [])
            item.setdefault("favorite", False)
            items[relative_path] = item
            _save_image_annotations(annotations)
        return web.json_response({"success": True, "item": item})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)
