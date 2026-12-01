import asyncio
import glob
import hashlib
import importlib
import json
import logging
import os
import re
import tempfile

import folder_paths
import yaml
from aiohttp import web
from server import PromptServer
from .version import CORE_API_VERSION, __version__
from . import wildcard_packs


BASE_DIR = os.path.dirname(__file__)


def _read_overlay_manifest(module_name):
    module_path = os.path.join(BASE_DIR, f"{module_name}.py")
    if not os.path.isfile(module_path):
        return None, "not installed"
    manifest_path = os.path.join(BASE_DIR, f"{module_name}.manifest.json")
    try:
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        minimum_api = int(manifest["minimum_core_api"])
        maximum_api = int(manifest["maximum_core_api"])
        bundle_version = str(manifest["bundle_version"])
    except Exception as exc:
        return None, f"error: invalid or missing overlay manifest: {exc}"
    if not minimum_api <= CORE_API_VERSION <= maximum_api:
        return None, (
            f"incompatible: bundle {bundle_version} requires core API "
            f"{minimum_api}..{maximum_api}; installed API is {CORE_API_VERSION}"
        )
    return manifest, None


UI_TOOLS_MANIFEST, _UI_TOOLS_ERROR = _read_overlay_manifest("optional_ui_tools")
UI_TOOLS_ENABLED = UI_TOOLS_MANIFEST is not None

from .nodes_core import (
    DEFAULT_UMI_SETTINGS,
    UMI_SETTINGS,
    UmiSaveImage,
    load_umi_settings,
    validate_processing_settings,
    umi_debug_print,
)
from .shared_utils import _atomic_write_json, get_all_wildcard_paths, set_debug_output
from .nodes_lite import (
    TagLoader,
    FILE_MTIME_CACHE_LITE,
    GLOBAL_CACHE_LITE,
    GLOBAL_INDEX_LITE,
    PROMPT_CACHE_LOCK,
    UmiAIWildcardNodeLite,
    UmiAIWildcardNodeMini,
    UmiBypassModelSwitch,
    UmiPromptSyntaxLint,
    UmiTextBypass,
)


WEB_DIRECTORY = "./js"


def _is_path_inside(path, root):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except (OSError, ValueError):
        return False


def _safe_join(root, *parts):
    candidate = os.path.abspath(os.path.join(root, *parts))
    if not _is_path_inside(candidate, root):
        return None
    return candidate


def _wildcard_root():
    return os.path.join(BASE_DIR, "wildcards")


# The editor handles both. Text files are one candidate per line; YAML files
# are a mapping of named entries. Everything else in wildcards/ is ignored.
WILDCARD_EXTENSIONS = ("txt", "yaml", "yml")


def _normalize_wildcard_name(name):
    normalized = str(name or "").replace("\\", "/").strip().strip("/")
    for ext in WILDCARD_EXTENSIONS:
        if normalized.lower().endswith("." + ext):
            normalized = normalized[: -(len(ext) + 1)]
            break
    normalized = re.sub(r"[^A-Za-z0-9_./ -]+", "_", normalized).strip(" .")
    return normalized


def _wildcard_ext(value, default="txt"):
    """Normalise a requested extension, refusing anything unrecognised.

    Defaults to txt so every existing caller keeps working without sending it.
    """
    ext = str(value or default).strip().lstrip(".").lower()
    return ext if ext in WILDCARD_EXTENSIONS else default


def _is_yaml_ext(ext):
    return _wildcard_ext(ext) in ("yaml", "yml")


def _wildcard_file_path(name, ext="txt"):
    existing = _safe_join(_wildcard_root(), f"{str(name or '').replace(chr(92), '/')}.{_wildcard_ext(ext)}")
    if existing and os.path.isfile(existing):
        return existing
    normalized = _normalize_wildcard_name(name)
    if not normalized:
        return None
    return _safe_join(_wildcard_root(), f"{normalized}.{_wildcard_ext(ext)}")


def _content_version(text):
    """Identifies the text an editor started from, so an overwrite can tell
    whether the file changed underneath it."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _validate_yaml_text(text):
    """None when the text is a usable wildcard mapping, else why it is not.

    Saving a YAML file that does not parse means it stops matching anything,
    with nothing said about it until someone notices a prompt has gone quiet.
    """
    if not str(text or "").strip():
        return None
    try:
        data = yaml.safe_load(text)
    except Exception as exc:
        return "YAML did not parse: " + str(exc).split("\n")[0]
    if data is None:
        return None
    if not isinstance(data, dict):
        return "A YAML wildcard must be a mapping of entry names, not a list or a bare value."
    return None


def _count_yaml_entries(path):
    """Candidates in a YAML wildcard, and why it cannot be read if it cannot.

    A YAML file's candidates are its named entries, not its lines, so counting
    lines the way a text wildcard is counted would report a number that means
    nothing to the person reading it.
    """
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:
        return None, str(exc).split("\n")[0]
    if data is None:
        return 0, None
    if not isinstance(data, dict):
        return None, "the file is not a mapping of entries"
    return sum(1 for value in data.values() if isinstance(value, dict)), None


def _list_wildcard_text_files():
    root = _wildcard_root()
    files = []
    if not os.path.isdir(root):
        return files
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            if not filename.lower().endswith(".txt"):
                continue
            path = os.path.join(dirpath, filename)
            rel = os.path.relpath(path, root).replace("\\", "/")
            files.append(rel[:-4])
    return sorted(files, key=str.lower)


def _wildcard_roots():
    roots = [_wildcard_root()]
    try:
        roots.extend(folder_paths.get_folder_paths("wildcards") or [])
    except Exception:
        pass
    try:
        roots.append(os.path.join(folder_paths.models_dir, "wildcards"))
    except Exception:
        pass
    return [os.path.abspath(root) for root in roots if root and os.path.isdir(root)]


def _safe_int(value, default, minimum=None, maximum=None):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number


_PREVIEW_MEDIA_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif",
    ".mp4", ".webm", ".mov",
}


def _is_allowed_lora_preview_file(path):
    return (
        bool(path)
        and os.path.isfile(path)
        and os.path.splitext(path)[1].lower() in _PREVIEW_MEDIA_EXTENSIONS
    )


def _format_tag_line(tags, separator=", "):
    seen = []
    for tag in tags or []:
        clean = str(tag).strip().replace(" ", "_")
        if clean and clean not in seen:
            seen.append(clean)
    return separator.join(seen)


def _wildcard_sources():
    return {hashlib.sha256(os.path.normcase(os.path.abspath(root)).encode('utf-8')).hexdigest()[:16]: root
            for root in get_all_wildcard_paths()}


def get_wildcard_data():
    # Use the execution catalog, including external roots, YML and CSV. Legacy
    # `files` remains TXT-only for older consumers; `wildcards` is the full list.
    with PROMPT_CACHE_LOCK:
        loader = TagLoader(get_all_wildcard_paths(), {'verbose': False, 'use_folder_paths': True})
        sources = {}
        txt_files = set()
        yaml_files = set()
        basenames = {}
        source_ids = {root: key for key, root in _wildcard_sources().items()}
        for entry in loader.file_catalog:
            key, extension = os.path.splitext(entry['relative_path'])
            if extension == '.txt':
                txt_files.add(key)
            elif extension in ('.yaml', '.yml'):
                yaml_files.add(key)
            basenames.setdefault(key.rsplit('/', 1)[-1], key)
            sources.setdefault(key, []).append({
                'source': source_ids.get(entry['root']), 'root': entry['root'],
                'relative_path': entry['relative_path'], 'ext': extension[1:],
            })
        return {
            'files': sorted(txt_files), 'wildcards': sorted(sources),
            'prompt_files': sorted(txt_files), 'yaml_files': sorted(yaml_files),
            'tags': sorted(loader.umi_tags),
            'entry_names': sorted(str(info['entry_key']) for info in loader.entry_names.values()),
            'sources': sources, 'basenames': basenames,
            'loras': _get_lora_filename_list(),
            'lint_cleaner_enabled': UMI_SETTINGS.get('lint_cleaner_enabled', False),
        }


def _all_wildcard_details():
    data = get_wildcard_data()
    bundled = {(e['name'], e.get('ext', 'txt')): e for e in _wildcard_text_details()}
    details = []
    local = os.path.normcase(os.path.abspath(_wildcard_root()))
    for name, sources in data['sources'].items():
        for priority, source in enumerate(sources):
            is_local = os.path.normcase(os.path.abspath(source['root'])) == local
            detail = dict(bundled.get((name, source['ext']), {}) if is_local else {})
            detail.update(name=name, **source, lines=detail.get('lines'),
                          readonly=not is_local or source['ext'] == 'csv',
                          alternatives=len(sources), priority=priority)
            details.append(detail)
    return details


def _get_lora_filename_list(force=False):
    if force:
        try:
            folder_paths.filename_list_cache.pop("loras", None)
        except Exception:
            pass

    try:
        names = set(folder_paths.get_filename_list("loras"))
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed loading LoRAs from folder_paths: {e}")
        names = set()

    if not force and names:
        return sorted(name.replace("\\", "/") for name in names)

    try:
        lora_exts = folder_paths.folder_names_and_paths.get("loras", ([], set()))[1]
        for root in folder_paths.get_folder_paths("loras"):
            if not os.path.isdir(root):
                continue
            for dirpath, _, filenames in os.walk(root):
                for filename in filenames:
                    if os.path.splitext(filename)[1].lower() not in lora_exts:
                        continue
                    names.add(os.path.relpath(os.path.join(dirpath, filename), root))
    except Exception as e:
        umi_debug_print(f"[UmiAI] Failed fallback LoRA scan: {e}")

    return sorted(name.replace("\\", "/") for name in names)


@PromptServer.instance.routes.get("/umiapp/run_inspector/latest")
async def get_latest_run_inspector(request):
    if not UMI_SETTINGS.get("persist_run_inspector", False):
        return web.json_response(
            {
                "success": False,
                "disabled": True,
                "error": "Run Inspector persistence is disabled in Umi settings.",
            },
            status=404,
        )
    cache_path = os.path.join(BASE_DIR, "cache", "run_inspector_latest.json")
    if not os.path.exists(cache_path):
        return web.json_response({"success": False, "error": "No Umi run has been cached yet."}, status=404)
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return web.json_response({"success": True, **data})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.get("/umiapp/wildcards")
async def fetch_wildcards(request):
    return web.json_response(await asyncio.to_thread(get_wildcard_data))


@PromptServer.instance.routes.get("/umiapp/globals")
async def fetch_globals(request):
    variables = {}
    for root in _wildcard_roots():
        globals_path = os.path.join(root, "globals.yaml")
        if not os.path.exists(globals_path):
            continue
        try:
            with open(globals_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            if isinstance(data, dict):
                for key, value in data.items():
                    var_name = key if str(key).startswith("$") else f"${key}"
                    variables.setdefault(var_name, str(value))
        except Exception as e:
            umi_debug_print(f"[UmiAI] Error loading globals.yaml: {e}")
    return web.json_response({"variables": variables, "count": len(variables)})


@PromptServer.instance.routes.get("/umiapp/preview")
async def preview_content(request):
    path = request.query.get("path")
    if path:
        if not UI_TOOLS_ENABLED:
            return web.Response(status=404, text="Preview not found")
        for root in folder_paths.get_folder_paths("loras"):
            full_path = _safe_join(root, path)
            if _is_allowed_lora_preview_file(full_path):
                return web.FileResponse(full_path)
        return web.Response(status=404, text="Preview not found")

    filename = request.query.get("file", "")
    normalized = filename.replace("\\", "/").strip("/")
    if not normalized:
        return web.json_response({"error": "No file specified"}, status=400)

    wildcard_root = _wildcard_root()
    for ext in ("txt", "yaml", "yml", "csv"):
        file_path = _safe_join(wildcard_root, f"{normalized}.{ext}")
        if file_path and os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
                return web.json_response({"filename": filename, "type": ext, "content": content, "count": len(content.splitlines())})
            except Exception as e:
                return web.json_response({"error": str(e)}, status=500)

    return web.json_response({"error": "File not found"}, status=404)


@PromptServer.instance.routes.post("/umiapp/refresh")
async def refresh_wildcards(request):
    data = await asyncio.to_thread(_refresh_wildcards_sync)
    return web.json_response({"status": "success", "count": len(data.get("files", [])) + len(data.get("tags", [])), **data})


def _refresh_wildcards_sync():
    with PROMPT_CACHE_LOCK:
        GLOBAL_CACHE_LITE.clear()
        GLOBAL_INDEX_LITE["built"] = False
        GLOBAL_INDEX_LITE["files"] = set()
        GLOBAL_INDEX_LITE["entries"] = {}
        GLOBAL_INDEX_LITE["tags"] = set()
        GLOBAL_INDEX_LITE["entry_names"] = {}
        FILE_MTIME_CACHE_LITE.clear()
        data = get_wildcard_data()
        return data


@PromptServer.instance.routes.get("/umiapp/settings")
async def get_settings(request):
    return web.json_response({"settings": UMI_SETTINGS})


def _apply_umi_settings(new_settings):
    """Swap the live settings without ever leaving the dict empty.

    clear() followed by update() gave a generation running on another thread a
    moment in which every setting read as its fallback default.
    """
    UMI_SETTINGS.update(new_settings)
    for key in [key for key in UMI_SETTINGS if key not in new_settings]:
        UMI_SETTINGS.pop(key, None)
    # shared_utils caches the debug flag on first use; without this the Debug
    # toggle only reached half of the debug output until a restart.
    set_debug_output(UMI_SETTINGS.get("enable_debug_output", False))


@PromptServer.instance.routes.post("/umiapp/settings/update")
async def update_settings(request):
    try:
        data = await request.json()
        requested = data.get("settings") if isinstance(data, dict) else None
        if not isinstance(requested, dict):
            return web.json_response(
                {"status": "error", "message": 'Expected a JSON body of the form {"settings": {...}}.'},
                status=400,
            )
        allowed = set(load_umi_settings().keys())
        current_settings = dict(UMI_SETTINGS)
        current_settings.update({k: v for k, v in requested.items() if k in allowed})
        try:
            validate_processing_settings(current_settings)
        except ValueError as exc:
            return web.json_response({"status": "error", "message": str(exc)}, status=400)

        settings_path = os.path.join(BASE_DIR, "umi_settings.json")
        _atomic_write_json(settings_path, current_settings, indent=4)

        _apply_umi_settings(load_umi_settings())
        return web.json_response({"status": "success", "settings": UMI_SETTINGS})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)


def _preview_roll_sync(payload):
    """Expand a prompt the way the node would, without touching the graph.

    dry_run short-circuits LoRA loading, so no model or clip is needed and
    nothing is cached or mutated. The node's own process() is used rather than a
    reimplementation, so a preview cannot drift from a real run.
    """
    text = str(payload.get("text") or "")
    if not text.strip():
        return {"success": False, "error": "Nothing to preview: the prompt is empty."}, 400

    kwargs = {
        "text": text,
        "seed": _safe_int(payload.get("seed"), 0, minimum=0),
        "dry_run": True,
        "model": None,
        "clip": None,
    }
    # Pass through the node settings that change the expansion, when supplied.
    for key in ("prompt_profile", "prompt_preset", "preset_placement",
                "section_order", "input_negative", "anima_prompt_mode",
                "anima_artist_mode", "bypass_phrases", "lora_tags_behavior",
                "lora_cache_limit", "width", "height"):
        if payload.get(key) is not None:
            kwargs[key] = payload[key]

    try:
        result = UmiAIWildcardNodeLite().process(**kwargs)
    except Exception as exc:
        umi_debug_print(f"[UmiAI] Roll preview failed: {exc}")
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}, 500

    # RETURN_NAMES: model, clip, text, negative_text, width, height, lora_info,
    #               input_text, input_negative, bypass_matches, explain_json, ...
    try:
        explain = json.loads(result[10]) if result[10] else {}
    except Exception:
        explain = {}

    trace = explain.get("wildcard_trace") or []
    return {
        "success": True,
        "prompt": result[2],
        # This is the resolved prompt immediately before LoRA extraction.  It
        # intentionally still contains <lora:...> so the Pin button can reuse
        # the roll without silently dropping model patches.
        "frozen_prompt": explain.get("processed_prompt_before_lora") or result[2],
        "negative": result[3],
        "width": result[4],
        "height": result[5],
        "picks": len(trace),
        "reused": sum(1 for item in trace if item.get("mode") == "cached"),
        "warnings": explain.get("warnings") or [],
        "trace": trace,
    }, 200


@PromptServer.instance.routes.post("/umiapp/preview-roll")
async def preview_roll(request):
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"success": False, "error": "Malformed request body."}, status=400)

    body, status = await asyncio.to_thread(_preview_roll_sync, payload)
    return web.json_response(body, status=status)


def _prompt_history_path():
    return os.path.join(BASE_DIR, "prompt_history.json")


@PromptServer.instance.routes.get("/umiapp/prompt-history")
async def get_prompt_history(request):
    """Stored prompt history, newest first.

    Persistence is opt-in (persist_prompt_history). When it is off this still
    returns 200 with an empty list and persist=False, so the panel can show its
    in-session history and offer the toggle instead of reporting an error.
    """
    persist = bool(UMI_SETTINGS.get("persist_prompt_history", False))
    entries = []
    if persist:
        try:
            path = _prompt_history_path()
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    entries = list(reversed(data))
        except Exception as e:
            return web.json_response(
                {"success": False, "persist": persist, "entries": [], "error": str(e)},
                status=500,
            )
    return web.json_response({"success": True, "persist": persist, "entries": entries})


@PromptServer.instance.routes.post("/umiapp/prompt-history/clear")
async def clear_prompt_history(request):
    try:
        path = _prompt_history_path()
        if os.path.exists(path):
            _atomic_write_json(path, [], indent=2)
        return web.json_response({"success": True, "entries": []})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/settings/reset")
async def reset_settings(request):
    defaults = dict(DEFAULT_UMI_SETTINGS)
    try:
        settings_path = os.path.join(BASE_DIR, "umi_settings.json")
        _atomic_write_json(settings_path, defaults, indent=4)
        _apply_umi_settings(load_umi_settings())
        return web.json_response({"status": "success", "settings": UMI_SETTINGS})
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=500)


def _collect_autocomplete_tags(query, limit):
    """Blocking CSV scan for autocomplete; called via asyncio.to_thread."""
    tags = []
    tag_dir = os.path.join(BASE_DIR, "autocomplete-tags")
    if not query or not os.path.isdir(tag_dir):
        return tags
    pattern = re.compile(re.escape(query).replace("\\ ", "[_ ]"), re.IGNORECASE)
    for csv_path in glob.glob(os.path.join(tag_dir, "*.csv")):
        try:
            with open(csv_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split(",", 3)
                    tag = parts[0].strip()
                    if tag and pattern.search(tag):
                        count = _safe_int(parts[2].strip() if len(parts) > 2 else 0, 0, minimum=0)
                        category = _safe_int(parts[1].strip() if len(parts) > 1 else 0, 0, minimum=0)
                        tags.append({
                            "tag": tag,
                            "value": tag.replace("_", " "),
                            "count": count,
                            "category": category,
                        })
                        if len(tags) >= limit:
                            return tags
        except Exception:
            continue
    return tags


@PromptServer.instance.routes.get("/umiapp/autocomplete/tags")
async def get_autocomplete_tags(request):
    if not UMI_SETTINGS.get("enable_tag_autocomplete", True):
        return web.json_response({"tags": [], "count": 0, "total": 0, "disabled": True})

    query = (request.query.get("query", "") or "").strip().lower()
    limit = _safe_int(request.query.get("limit"), 50, minimum=1, maximum=200)
    tags = await asyncio.to_thread(_collect_autocomplete_tags, query, limit)
    return web.json_response({"tags": tags, "count": len(tags), "total": len(tags)})


def _wildcard_text_details():
    """Per-file metadata for the wildcard browser and health report.

    Blank lines and comments are excluded from the count, because what matters
    is how many candidates a wildcard actually offers -- a file of 40 lines that
    are all comments offers none.
    """
    root = _wildcard_root()
    details = []
    if not os.path.isdir(root):
        return details
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            lowered = filename.lower()
            ext = next((e for e in WILDCARD_EXTENSIONS if lowered.endswith("." + e)), None)
            if ext is None:
                continue
            path = os.path.join(dirpath, filename)
            rel = os.path.relpath(path, root).replace("\\", "/")
            entry = {
                "name": rel[: -(len(ext) + 1)],
                "ext": ext,
                "lines": 0,
                "blank": 0,
                "comments": 0,
                "bytes": 0,
            }
            try:
                stat = os.stat(path)
                entry["bytes"] = stat.st_size
                entry["mtime"] = stat.st_mtime
                if ext == "txt":
                    with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
                        for raw in handle:
                            line = raw.strip()
                            if not line:
                                entry["blank"] += 1
                            elif line.startswith("#"):
                                entry["comments"] += 1
                            else:
                                entry["lines"] += 1
                else:
                    # For YAML the candidates are the named entries.
                    count, problem = _count_yaml_entries(path)
                    if problem:
                        entry["error"] = problem
                        entry["lines"] = None
                    else:
                        entry["lines"] = count
            except Exception as exc:
                entry["error"] = str(exc)
            details.append(entry)
    return sorted(details, key=lambda item: (item["name"].lower(), item.get("ext", "")))


def _wildcard_health_sync():
    """Structural problems across the wildcard collection.

    Only things that can be determined from the files themselves are reported.
    "Unused file" is deliberately absent: knowing it would mean scanning every
    workflow and saved prompt, and a wrong answer there invites deleting
    something that is used.
    """
    details = _wildcard_text_details()
    findings = []

    empty, single, unreadable, big = [], [], [], []
    dupes_within = []
    line_owners = {}

    root = _wildcard_root()
    for entry in details:
        name = entry["name"]
        ext = entry.get("ext", "txt")
        label = name if ext == "txt" else f"{name}.{ext}"
        if entry.get("error"):
            unreadable.append({"name": label, "note": entry["error"]})
            continue
        if entry["lines"] == 0:
            empty.append({"name": label, "note": "no candidate lines"})
            continue
        if entry["lines"] == 1:
            single.append({"name": label, "note": "one candidate, so it always resolves the same"})
        if entry["lines"] > 5000:
            big.append({"name": label, "note": f"{entry['lines']} candidates"})

        # The duplicate checks below compare candidate lines. A YAML file's
        # candidates are entries spread across many lines, so running them
        # over one would report noise rather than duplicates.
        if ext != "txt":
            continue

        path = _safe_join(root, f"{name}.txt")
        if not path or not os.path.exists(path):
            continue
        seen = {}
        try:
            with open(path, "r", encoding="utf-8-sig", errors="replace") as handle:
                for number, raw in enumerate(handle, 1):
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    key = line.lower()
                    if key in seen:
                        seen[key] += 1
                    else:
                        seen[key] = 1
                    line_owners.setdefault(key, set()).add(name)
        except Exception:
            continue

        repeated = sorted((text, count) for text, count in seen.items() if count > 1)
        if repeated:
            shown = ", ".join(f"{text!r} x{count}" for text, count in repeated[:3])
            more = "" if len(repeated) <= 3 else f" (+{len(repeated) - 3} more)"
            dupes_within.append({
                "name": name,
                "note": f"{len(repeated)} repeated line(s): {shown}{more}",
            })

    shared = [
        {"name": ", ".join(sorted(owners)), "note": f"{text!r} appears in {len(owners)} files"}
        for text, owners in line_owners.items() if len(owners) > 2
    ]
    shared.sort(key=lambda item: item["note"])

    def group(key, title, severity, items, why):
        if items:
            findings.append({
                "key": key, "title": title, "severity": severity,
                "why": why, "items": items[:60], "total": len(items),
            })

    group("unreadable", "Files that could not be read", "error", unreadable,
          "These never resolve; a prompt referencing one gets [WILDCARD_NOT_FOUND].")
    group("empty", "Files with no candidates", "error", empty,
          "Only blank lines or comments, so referencing one produces nothing.")
    group("single", "Files with one candidate", "warn", single,
          "A wildcard with one line always resolves the same and could be plain text.")
    group("dupes-within", "Repeated lines inside a file", "warn", dupes_within,
          "Duplicates weight the roll toward that value, usually unintentionally.")
    group("shared", "Lines shared across three or more files", "info", shared,
          "Often fine, but can mean a file was copied rather than referenced.")
    group("large", "Very large files", "info", big,
          "Large files are read on every expansion; worth knowing about.")

    counts = {"error": 0, "warn": 0, "info": 0}
    for finding in findings:
        counts[finding["severity"]] += finding["total"]

    return {
        "success": True,
        "files": len(details),
        "candidates": sum(entry["lines"] for entry in details),
        "counts": counts,
        "findings": findings,
    }


@PromptServer.instance.routes.get("/umiapp/wildcards/health")
async def wildcard_health(request):
    try:
        return web.json_response(await asyncio.to_thread(_wildcard_health_sync))
    except Exception as exc:
        return web.json_response({"success": False, "error": str(exc)}, status=500)


@PromptServer.instance.routes.get("/umiapp/wildcards/text/list")
async def list_text_wildcards(request):
    # `files` keeps its original flat shape: the Danbooru and LoRA browsers
    # both read it. `details` is additive.
    payload = {"success": True, "files": _list_wildcard_text_files()}
    if request.query.get("details") == "1":
        payload["details"] = await asyncio.to_thread(
            _all_wildcard_details if request.query.get("all") == "1" else _wildcard_text_details)
        payload["root"] = _wildcard_root()
    return web.json_response(payload)


@PromptServer.instance.routes.get("/umiapp/wildcards/text/read")
async def read_text_wildcard(request):
    name = request.query.get("name", "")
    ext = _wildcard_ext(request.query.get("ext"))
    source = request.query.get("source")
    if source:
        root = _wildcard_sources().get(source)
        ext = request.query.get("ext", "txt")
        if root is None or ext not in ('txt', 'yaml', 'yml', 'csv'):
            return web.json_response({"success": False, "error": "Unknown wildcard source or format"}, status=400)
        path = _safe_join(root, f"{name}.{ext}")
    else:
        path = _wildcard_file_path(name, ext)
    if not path:
        return web.json_response({"success": False, "error": "Invalid wildcard name"}, status=400)
    if not os.path.exists(path):
        return web.json_response({"success": True, "name": _normalize_wildcard_name(name), "ext": ext, "content": "", "exists": False, "version": None})
    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        return web.json_response({"success": True, "name": _normalize_wildcard_name(name), "ext": ext, "content": content, "exists": True,
                                  "version": _content_version(content)})
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


@PromptServer.instance.routes.post("/umiapp/wildcards/text/write")
async def write_text_wildcard(request):
    try:
        data = await request.json()
        name = data.get("name", "")
        if data.get('source'):
            return web.json_response({"success": False, "error": "Source browsing is read-only; edit external files in their source folder."}, status=400)
        mode = data.get("mode", "append")
        ext = _wildcard_ext(data.get("ext"))
        content = str(data.get("content", "") or "")
        tags = data.get("tags")
        if tags is not None:
            content = _format_tag_line(tags)
        path = _wildcard_file_path(name, ext)
        if not path:
            return web.json_response({"success": False, "error": "Invalid wildcard name"}, status=400)
        if _is_yaml_ext(ext):
            # A YAML file is a mapping, so appending a line to it produces a
            # file that no longer parses and silently stops matching anything.
            if mode != "overwrite":
                return web.json_response(
                    {"success": False,
                     "error": "A YAML wildcard can only be saved whole, not appended to."},
                    status=400)
            problem = _validate_yaml_text(content)
            if problem:
                return web.json_response(
                    {"success": False, "error": problem, "invalid_yaml": True}, status=400)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        existing = ""
        exists = os.path.exists(path)
        if exists:
            with open(path, "r", encoding="utf-8") as f:
                existing = f.read()
        # expected_version is the version the editor read (null: the file must
        # not exist yet). Without it an overwrite replaces whatever is there.
        # No await runs between this check and the replace below.
        if mode == "overwrite" and "expected_version" in data:
            current_version = _content_version(existing) if exists else None
            if data["expected_version"] != current_version:
                if data["expected_version"] is None:
                    error = "A file with this name already exists."
                elif exists:
                    error = "This file changed on disk since it was opened."
                else:
                    error = "This file was deleted since it was opened."
                return web.json_response({
                    "success": False, "conflict": True, "exists": exists,
                    "version": current_version, "error": error,
                }, status=409)
        if mode == "overwrite":
            next_content = content.rstrip() + ("\n" if content.strip() else "")
        elif mode == "append":
            line = content.strip()
            next_content = existing
            if line:
                if next_content and not next_content.endswith("\n"):
                    next_content += "\n"
                if line not in {entry.strip() for entry in next_content.splitlines()}:
                    next_content += line + "\n"
        else:
            return web.json_response({"success": False, "error": "Unsupported write mode"}, status=400)
        # Stage beside the destination so a failed write cannot truncate a
        # working wildcard, and readers see either complete version.
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                    dir=os.path.dirname(path), prefix=".umi-wildcard-",
                    suffix=".tmp", delete=False) as f:
                temp_path = f.name
                f.write(next_content)
            os.replace(temp_path, path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)
        return web.json_response({
            "success": True,
            "name": _normalize_wildcard_name(name),
            "content": next_content,
            "version": _content_version(next_content),
            "path": os.path.relpath(path, _wildcard_root()).replace("\\", "/"),
        })
    except Exception as e:
        return web.json_response({"success": False, "error": str(e)}, status=500)


def _pack_plan_sync(data):
    """Which files a pack request covers: (records, unresolved, name)."""
    with PROMPT_CACHE_LOCK:
        loader = TagLoader(get_all_wildcard_paths(), {'verbose': False, 'use_folder_paths': True})
        if isinstance(data.get("folder"), str):
            folder = data["folder"]
            return wildcard_packs.folder_records(folder, loader), [], folder.strip("/\\").replace("\\", "/")
        text = str(data.get("text") or "")
        records, unresolved = wildcard_packs.collect_dependencies(text, loader, GLOBAL_INDEX_LITE)
        return records, unresolved, ""


def _pack_file_name(name):
    safe = re.sub(r'[^\w.-]+', '_', name).strip('._') or "prompt"
    return f"umi-pack-{safe}.zip"


@PromptServer.instance.routes.post("/umiapp/wildcards/pack/plan")
async def plan_wildcard_pack(request):
    """List what a pack would contain, without building it."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"success": False, "error": "Malformed request body."}, status=400)
    records, unresolved, _ = await asyncio.to_thread(_pack_plan_sync, data)
    return web.json_response({
        "success": True,
        "files": [record["relative_path"] for record in records],
        "bytes": sum(record["size"] for record in records),
        "unresolved": unresolved,
    })


@PromptServer.instance.routes.post("/umiapp/wildcards/pack/export")
async def export_wildcard_pack(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"success": False, "error": "Malformed request body."}, status=400)

    def build():
        records, unresolved, default_name = _pack_plan_sync(data)
        name = str(data.get("name") or default_name)
        text = str(data.get("text") or "")
        return wildcard_packs.build_pack(records, name, text, unresolved), name, len(records)

    body, name, count = await asyncio.to_thread(build)
    if not count:
        return web.json_response({"success": False, "error": "Nothing to pack: no wildcard files are referenced."}, status=400)
    return web.Response(body=body, content_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{_pack_file_name(name)}"',
    })


@PromptServer.instance.routes.post("/umiapp/wildcards/pack/import")
async def import_wildcard_pack(request):
    """Extract an uploaded pack into the C-UMI wildcards folder."""
    body = await request.read()
    overwrite = request.query.get("overwrite") == "1"

    def extract():
        os.makedirs(_wildcard_root(), exist_ok=True)
        summary = wildcard_packs.import_pack(body, _wildcard_root(), overwrite)
        _refresh_wildcards_sync()
        return summary

    try:
        summary = await asyncio.to_thread(extract)
    except ValueError as exc:
        return web.json_response({"success": False, "error": str(exc)}, status=400)
    return web.json_response({"success": True, **summary})


@PromptServer.instance.routes.get("/umiapp/modules")
async def umi_module_status(request):
    """Report the core and optional overlay state for support/debugging."""
    return web.json_response(
        {
            "core": "loaded",
            "version": __version__,
            "core_api_version": CORE_API_VERSION,
            "optional": dict(OPTIONAL_MODULE_STATUS),
            "ui_tools_enabled": UI_TOOLS_ENABLED,
            "node_count": len(NODE_CLASS_MAPPINGS),
            "nodes": sorted(NODE_CLASS_MAPPINGS),
        }
    )


class _UmiAIWildcardNodeLiteCompat(UmiAIWildcardNodeLite):
    """Alias so workflows saved with the old 'UmiAIWildcardNodeLite' class name
    keep loading. DEPRECATED hides it from the node menu on newer frontends."""
    DEPRECATED = True


CORE_NODE_CLASS_MAPPINGS = {
    "UmiAIWildcardNode": UmiAIWildcardNodeLite,
    "UmiAIWildcardNodeLite": _UmiAIWildcardNodeLiteCompat,
    "UmiAIWildcardNodeMini": UmiAIWildcardNodeMini,
    "UmiSaveImage": UmiSaveImage,
    "UmiTextBypass": UmiTextBypass,
    "UmiPromptSyntaxLint": UmiPromptSyntaxLint,
    "UmiBypassModelSwitch": UmiBypassModelSwitch,
}

CORE_NODE_DISPLAY_NAME_MAPPINGS = {
    "UmiAIWildcardNode": "UmiAI Wildcard Processor",
    "UmiAIWildcardNodeLite": "UmiAI Wildcard Processor",
    "UmiAIWildcardNodeMini": "UmiAI Wildcard Processor Minimal",
    "UmiSaveImage": "Umi Save Image (with metadata)",
    "UmiTextBypass": "Umi Bypass",
    "UmiPromptSyntaxLint": "Umi Prompt Syntax Lint",
    "UmiBypassModelSwitch": "Umi Bypass Model Switch",
}

NODE_CLASS_MAPPINGS = dict(CORE_NODE_CLASS_MAPPINGS)
NODE_DISPLAY_NAME_MAPPINGS = dict(CORE_NODE_DISPLAY_NAME_MAPPINGS)

# Optional features are overlay modules. A core-only installation simply does
# not contain these files; dropping one of the optional archives over the core
# folder makes its nodes available after the next ComfyUI restart.
OPTIONAL_NODE_MODULES = (
    "optional_krea",
    "optional_moss",
    "optional_anima_edit",
    "optional_klein_edit",
    "optional_ui_tools",
)
OPTIONAL_MODULE_STATUS = {}


def _load_optional_node_module(module_name):
    overlay_manifest, manifest_error = _read_overlay_manifest(module_name)
    if manifest_error:
        OPTIONAL_MODULE_STATUS[module_name] = manifest_error
        if manifest_error != "not installed":
            logging.warning("[UmiAI] Optional module %s: %s", module_name, manifest_error)
        return
    bundle_version = str(overlay_manifest["bundle_version"])

    try:
        module = importlib.import_module(f".{module_name}", __package__)
    except ModuleNotFoundError as exc:
        # Absence of the overlay itself is normal. A missing dependency inside
        # an installed overlay is different and should be visible to the user.
        if str(exc.name or "").rsplit(".", 1)[-1] == module_name:
            OPTIONAL_MODULE_STATUS[module_name] = "not installed"
            return
        OPTIONAL_MODULE_STATUS[module_name] = f"error: {exc}"
        logging.warning("[UmiAI] Optional module %s could not load: %s", module_name, exc)
        return
    except Exception as exc:
        OPTIONAL_MODULE_STATUS[module_name] = f"error: {exc}"
        logging.warning("[UmiAI] Optional module %s could not load: %s", module_name, exc)
        return

    class_mappings = getattr(module, "NODE_CLASS_MAPPINGS", {})
    display_mappings = getattr(module, "NODE_DISPLAY_NAME_MAPPINGS", {})
    duplicates = sorted(set(NODE_CLASS_MAPPINGS).intersection(class_mappings))
    if duplicates:
        OPTIONAL_MODULE_STATUS[module_name] = f"error: duplicate nodes {', '.join(duplicates)}"
        logging.warning(
            "[UmiAI] Optional module %s was skipped because it duplicates: %s",
            module_name,
            ", ".join(duplicates),
        )
        return
    NODE_CLASS_MAPPINGS.update(class_mappings)
    NODE_DISPLAY_NAME_MAPPINGS.update(display_mappings)
    OPTIONAL_MODULE_STATUS[module_name] = (
        f"loaded bundle {bundle_version} ({len(class_mappings)} nodes)"
    )


for _optional_module_name in OPTIONAL_NODE_MODULES:
    _load_optional_node_module(_optional_module_name)

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "OPTIONAL_MODULE_STATUS",
    "CORE_API_VERSION",
    "__version__",
    "WEB_DIRECTORY",
]
