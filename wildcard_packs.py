"""Wildcard packs: a prompt and the wildcard files it needs, as one zip.

A prompt that reads `__outfits/formal__` is useless to anyone who does not have
that file, and the file usually pulls in others. A pack is the closure of those
references, with paths kept relative to the wildcard folder so every reference
still resolves after import.

Nothing here touches the network; a pack is a local file the user moves around.
"""

import io
import json
import os
import re
import zipfile

from .prompt_parser import is_wildcard_pattern, parse_angle_yaml_specs, parse_wildcard_specs
from .version import __version__

PACK_MANIFEST = "umi_pack.json"
PACK_EXTENSIONS = (".txt", ".yaml", ".yml", ".csv")
# Engine configuration, not content. Importing someone else's would change how
# every prompt on the machine resolves.
PACK_SKIPPED_NAMES = frozenset({"globals", "aliases"})
MAX_PACK_FILES = 5000
MAX_PACK_BYTES = 256 * 1024 * 1024

_LOGIC_WORD_RE = re.compile(r"[^\s()]+")
_LOGIC_OPERATORS = frozenset({"and", "or", "not", "xor"})


def _is_dynamic(name):
    return "$" in name or "{" in name


def _records_for_logic(expression, index):
    """Files holding entries a tag expression could select.

    Every tag named in the expression counts, including one behind NOT: a pack
    with a file too many still works, a pack with one too few does not.
    """
    paths = set()
    named = index.get("entry_names", {}).get(expression.lower())
    if named:
        return {named["file"]}
    for word in _LOGIC_WORD_RE.findall(expression):
        word = word.lower()
        if word in _LOGIC_OPERATORS:
            continue
        named = index.get("entry_names", {}).get(word)
        if named:
            paths.add(named["file"])
        for entry in index.get("entries", {}).get(word, []):
            paths.add(entry["file"])
    return paths


def collect_dependencies(text, tag_loader, index):
    """Catalog records a prompt can read, following references inside files.

    Returns (records, unresolved). `unresolved` lists references that cannot be
    followed without running the prompt: missing files and names built from
    variables or choices.
    """
    by_path = {record["path"]: record for record in tag_loader.file_catalog}
    found = {}
    unresolved = []
    pending = [text]

    def add(record):
        name = record["lookup_key"].rsplit("/", 1)[-1]
        if name in PACK_SKIPPED_NAMES or record["path"] in found:
            return
        found[record["path"]] = record
        try:
            with open(record["path"], "r", encoding="utf-8-sig") as handle:
                pending.append(handle.read())
        except (OSError, UnicodeError):
            pass

    def note(reference):
        if reference not in unresolved:
            unresolved.append(reference)

    while pending:
        body = pending.pop()
        for spec in parse_wildcard_specs(body) + parse_angle_yaml_specs(body):
            if spec.kind in ("yaml_logic", "angle_yaml"):
                if _is_dynamic(spec.logic) and not _records_for_logic(spec.logic, index):
                    note(f"<[{spec.logic}]>")
                for path in _records_for_logic(spec.logic, index):
                    if path in by_path:
                        add(by_path[path])
                continue
            key = spec.key
            if key.startswith("@") and ":" in key:
                key = key.split(":", 1)[1].strip()
            key = str(tag_loader.resolve_wildcard_alias(key)).replace("\\", "/")
            if _is_dynamic(key):
                note(f"__{spec.key}__")
                continue
            if is_wildcard_pattern(key):
                records = tag_loader._pattern_records(key)
            else:
                records = tag_loader.catalog_keys.get(key.lower(), [])[:1]
            if not records and not spec.fallback:
                note(f"__{spec.key}__")
            for record in records:
                add(record)

    return sorted(found.values(), key=lambda record: record["relative_path"].lower()), unresolved


def folder_records(folder, tag_loader):
    """Every catalog file under a folder of the wildcard tree ("" is everything)."""
    prefix = folder.replace("\\", "/").strip("/").lower()
    seen = set()
    records = []
    for record in tag_loader.file_catalog:
        key = record["lookup_key"]
        if key in seen or key.rsplit("/", 1)[-1] in PACK_SKIPPED_NAMES:
            continue
        if not prefix or key.startswith(prefix + "/"):
            seen.add(key)
            records.append(record)
    return sorted(records, key=lambda record: record["relative_path"].lower())


def build_pack(records, name="", prompt="", unresolved=()):
    """Zip bytes for the given catalog records plus a manifest."""
    manifest = {
        "schema": "umi.wildcard_pack.v1",
        "name": name,
        "c_umi_version": __version__,
        "prompt": prompt,
        "files": [record["relative_path"].replace("\\", "/") for record in records],
        "unresolved": list(unresolved),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(PACK_MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
        for record in records:
            archive.write(record["path"], "wildcards/" + record["relative_path"].replace("\\", "/"))
    return buffer.getvalue()


def _pack_member_target(member, root):
    """Where a zip member lands under root, or None if it must not be written."""
    name = member.filename.replace("\\", "/")
    if member.is_dir() or not name.startswith("wildcards/"):
        return None
    relative = name[len("wildcards/"):]
    parts = relative.split("/")
    if not relative or any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    stem, extension = os.path.splitext(parts[-1])
    if extension.lower() not in PACK_EXTENSIONS or stem.lower() in PACK_SKIPPED_NAMES:
        return None
    target = os.path.abspath(os.path.join(root, *parts))
    if os.path.commonpath([target, os.path.abspath(root)]) != os.path.abspath(root):
        return None
    return target


def import_pack(data, root, overwrite=False):
    """Extract a pack into a wildcard folder.

    A file that already exists with different content is kept unless
    `overwrite` is set, and is reported so the user can decide. Returns a
    summary dict; raises ValueError for something that is not a usable pack.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("This file is not a zip archive.")
    with archive:
        members = archive.infolist()
        if len(members) > MAX_PACK_FILES:
            raise ValueError(f"The pack has more than {MAX_PACK_FILES:,} files.")
        if sum(member.file_size for member in members) > MAX_PACK_BYTES:
            raise ValueError("The pack is larger than 256 MiB unpacked.")
        manifest = {}
        if PACK_MANIFEST in archive.namelist():
            try:
                manifest = json.loads(archive.read(PACK_MANIFEST).decode("utf-8"))
            except (ValueError, UnicodeError):
                manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}

        summary = {"added": [], "unchanged": [], "replaced": [], "kept": [], "skipped": []}
        for member in members:
            if member.filename == PACK_MANIFEST or member.is_dir():
                continue
            target = _pack_member_target(member, root)
            relative = member.filename.replace("\\", "/")
            if target is None:
                summary["skipped"].append(relative)
                continue
            relative = relative[len("wildcards/"):]
            content = archive.read(member)
            if os.path.exists(target):
                with open(target, "rb") as handle:
                    if handle.read() == content:
                        summary["unchanged"].append(relative)
                        continue
                if not overwrite:
                    summary["kept"].append(relative)
                    continue
                summary["replaced"].append(relative)
            else:
                summary["added"].append(relative)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            staged = target + ".umi-pack.tmp"
            with open(staged, "wb") as handle:
                handle.write(content)
            os.replace(staged, target)

    if not (summary["added"] or summary["unchanged"] or summary["replaced"] or summary["kept"]):
        raise ValueError("The archive has no wildcard files under wildcards/; it is not a wildcard pack.")
    summary["name"] = str(manifest.get("name") or "")
    summary["prompt"] = str(manifest.get("prompt") or "")
    return summary
