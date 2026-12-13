"""Offline Codex capability snapshots; never initialize an app-server or model.

Schema identity is an input to qualification, not proof of runtime behavior.
The v1 inventory remains readable; v2 also retains referenced schema definitions.
"""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

INSTRUMENTATION = "codex-capability-v2"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pointer(document, path):
    """Read an RFC 6901 pointer, rejecting missing or malformed selections."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("nonempty absolute JSON pointer required")
    value = document
    for token in path[1:].split("/"):
        if re.search(r"~(?![01])", token):
            raise ValueError("invalid JSON pointer escape")
        key = token.replace("~1", "/").replace("~0", "~")
        try:
            if isinstance(value, list) and not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise ValueError("invalid array index")
            value = value[int(key)] if isinstance(value, list) else value[key]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError("missing schema selection: " + path) from exc
    return value


def _entries(record):
    if (not isinstance(record, dict) or type(record.get("inventory_version")) is not int
            or record.get("inventory_version") not in (1, 2)
            or record.get("surface") != "codex-app-server-stdio"
            or record.get("launch_authorized") is not False):
        raise ValueError("expected an unqualified offline Codex inventory")
    if not re.fullmatch(r"[0-9a-f]{64}", record.get("binary_sha256", "")):
        raise ValueError("invalid binary pin")
    if not isinstance(record.get("cli_version"), str) or not record["cli_version"]:
        raise ValueError("CLI version required")
    methods = record.get("selected_methods")
    if (not isinstance(methods, list) or not methods
            or not all(isinstance(x, str) and x for x in methods)
            or len(set(methods)) != len(methods)):
        raise ValueError("unique selected methods required")
    rows = record.get("schema_evidence")
    if not isinstance(rows, list) or not rows:
        raise ValueError("schema evidence required")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("schema_file"), str):
            raise ValueError("schema evidence row requires a filename")
        name = row["schema_file"]
        path = PurePosixPath(name)
        if (path.is_absolute() or ".." in path.parts or "\\" in name
                or path.as_posix() != name or not name.endswith(".json")
                or name in result):
            raise ValueError("unique relative schema filenames required")
        if not re.fullmatch(r"[0-9a-f]{64}", row.get("sha256", "")):
            raise ValueError("invalid schema pin")
        if not isinstance(row.get("excerpts"), dict) or not row["excerpts"]:
            raise ValueError("schema excerpts required")
        result[name] = row
    return result


def _references(document, excerpts):
    """Close local $refs, including cycles, without fetching external resources."""
    found = {}

    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "$ref":
                    if not isinstance(child, str) or not child.startswith("#/"):
                        raise ValueError("only local schema references are supported")
                    target = child[1:]
                    if target not in found:
                        found[target] = pointer(document, target)
                        visit(found[target])
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(excerpts)
    return dict(sorted(found.items()))


def read_schemas(directory, template):
    directory = Path(directory).resolve(strict=True)
    rows = []
    for name, old in _entries(template).items():
        path = directory / name
        if path.is_symlink() or directory not in path.resolve(strict=True).parents:
            raise ValueError("schema path escapes generated directory")
        document = json.loads(path.read_text(encoding="utf-8"))
        excerpts = {}
        for selection, old_value in old["excerpts"].items():
            value = pointer(document, selection)
            if selection == "/oneOf":
                if (not isinstance(old_value, dict) or set(old_value) != {"selection", "value"}
                        or not isinstance(value, list)):
                    raise ValueError("expected a labelled method union selection")
                value = dict(selection=old_value["selection"], value=[
                    item for item in value if set(item.get("properties", {}).get(
                        "method", {}).get("enum", [])) & set(template["selected_methods"])])
            excerpts[selection] = value
        rows.append(dict(schema_file=name, sha256=digest(path), excerpts=excerpts,
                         referenced_definitions=_references(document, excerpts)))
    return rows


def capture(binary, template, observed_on, *, timeout=30):
    """Run only --version and generate-json-schema with a bounded timeout."""
    _entries(template)
    date.fromisoformat(observed_on)
    binary = Path(binary).resolve(strict=True)
    before = digest(binary)
    commands = []

    def run(args):
        command = [str(binary)] + args
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=timeout, check=False)
        commands.append(dict(argv=command, exit=result.returncode,
                             stdout=result.stdout, stderr=result.stderr))
        if result.returncode:
            raise ValueError("offline Codex command failed: " + result.stderr.strip())
        return result.stdout.strip()

    version = run(["--version"])
    if not re.fullmatch(r"codex-cli [0-9][a-zA-Z0-9.+-]*", version):
        raise ValueError("unexpected Codex version response")
    with tempfile.TemporaryDirectory(prefix="harnessmith-capability-") as temporary:
        run(["app-server", "generate-json-schema", "--experimental", "--out", temporary])
        evidence = read_schemas(temporary, template)
    if digest(binary) != before:
        raise ValueError("Codex executable changed during capture")
    return dict(inventory_version=2, instrumentation=INSTRUMENTATION,
                instrumentation_sha256=digest(__file__),
                observed_on=observed_on, surface="codex-app-server-stdio",
                basis="offline-installed-binary-schema; no server initialized and no provider request",
                cli_version=version.removeprefix("codex-cli "), binary_path=str(binary),
                binary_sha256=before, commands=commands,
                selected_methods=template["selected_methods"], schema_evidence=evidence,
                unresolved=list(template.get("unresolved", [])), launch_authorized=False,
                runtime_qualified=False,
                scope_note="Selected excerpts plus transitive local references; full generated file hashes retained.")


def _changes(before, after, path=""):
    """Exact JSON changes, not a claim of backwards compatibility."""
    if json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        changes = []
        for key in sorted(before.keys() | after.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before:
                changes.append(dict(pointer=child, kind="added", after=after[key]))
            elif key not in after:
                changes.append(dict(pointer=child, kind="removed", before=before[key]))
            else:
                changes.extend(_changes(before[key], after[key], child))
        return changes
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [c for i, (a, b) in enumerate(zip(before, after))
                for c in _changes(a, b, path + "/" + str(i))]
    return [dict(pointer=path, kind="changed", before=before, after=after)]


def compare(before, after):
    old, new = _entries(before), _entries(after)
    scope_equal = (before["selected_methods"] == after["selected_methods"]
                   and old.keys() == new.keys()
                   and all(old[n]["excerpts"].keys() == new[n]["excerpts"].keys() for n in old))
    rows = []
    for name in sorted(old.keys() | new.keys()):
        a, b = old.get(name), new.get(name)
        common_refs = a is not None and b is not None and all(
            "referenced_definitions" in x for x in (a, b))
        rows.append(dict(schema_file=name,
            before_sha256=a["sha256"] if a else None,
            after_sha256=b["sha256"] if b else None,
            file_hash_equal=a is not None and b is not None and a["sha256"] == b["sha256"],
            excerpt_changes=_changes(a["excerpts"] if a else {}, b["excerpts"] if b else {}),
            reference_scope_comparable=common_refs,
            reference_changes=_changes(a["referenced_definitions"], b["referenced_definitions"]) if common_refs else None))
    identity_equal = all(before[k] == after[k] for k in ("binary_sha256", "cli_version", "surface"))
    exact_match = (scope_equal and identity_equal and all(
        r["file_hash_equal"] and not r["excerpt_changes"] and not r["reference_changes"] for r in rows))
    return dict(comparison_version=1, exact_match=exact_match, selection_scope_equal=scope_equal,
                binary_identity_equal=identity_equal, schemas=rows,
                before_identity={k: before[k] for k in ("binary_sha256", "cli_version", "surface")},
                after_identity={k: after[k] for k in ("binary_sha256", "cli_version", "surface")},
                runtime_qualified=False, launch_authorized=False,
                limitation="Exact identity/JSON comparison only. Old v1 excerpts omit referenced definitions; unchanged excerpts cannot clear whole-file drift or qualify runtime behavior.")


def write_new(path, value):
    """Preserve all earlier inventories, even if the chosen filename exists."""
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, indent=2, sort_keys=True) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "check"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--record", required=True, type=Path,
                         help="Existing inventory defining the inspection scope")
        cmd.add_argument("--binary", required=True, type=Path)
        cmd.add_argument("--date", required=True, help="Observation date, YYYY-MM-DD")
        if name == "capture":
            cmd.add_argument("--output", required=True, type=Path)
    cmd = sub.add_parser("compare")
    cmd.add_argument("before", type=Path)
    cmd.add_argument("after", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            result = compare(json.loads(args.before.read_text()), json.loads(args.after.read_text()))
        else:
            if args.command == "capture" and args.output.exists():
                raise ValueError("output already exists; preserve historical inventories")
            record = json.loads(args.record.read_text())
            current = capture(args.binary, record, args.date)
            if args.command == "capture":
                write_new(args.output, current)
                print("Saved offline inventory: " + str(args.output))
                return 0
            result = compare(record, current)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["exact_match"] else 1
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print("Capability inspection failed: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
