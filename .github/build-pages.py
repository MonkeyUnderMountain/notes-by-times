#!/usr/bin/env python3
"""Manage note selection and assemble the selected PDFs for GitHub Pages."""

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import quote


REPOSITORY = Path(__file__).resolve().parent.parent
MANIFEST = "notes.json"


def relative_path(value, suffix, location):
    if not isinstance(value, str) or not value:
        raise ValueError(f"{location}: expected a nonempty {suffix} path string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or path.suffix != suffix:
        raise ValueError(f"{location}: expected a relative {suffix} path: {value}")
    # latex-action expands source paths as shell patterns. URLs must also stay
    # unescaped relative paths, without query strings or fragments.
    if any(c.isspace() or c in "*?[]()\\#%:" for c in value):
        raise ValueError(f"{location}: use a plain relative path without spaces or patterns")
    if path.name.startswith("-"):
        raise ValueError(f"{location}: the filename must not start with '-'")
    return path


def read_manifest(repository):
    try:
        return json.loads((repository / MANIFEST).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(
            f"{MANIFEST}:{error.lineno}:{error.colno}: invalid JSON: {error.msg}"
        ) from error


def load_manifest(repository):
    return validate_manifest(repository, read_manifest(repository))


def validate_manifest(repository, manifest):
    if not isinstance(manifest, dict) or not isinstance(manifest.get("notes"), list):
        raise ValueError(f"{MANIFEST}: expected an object with a 'notes' array")
    if type(manifest.get("schemaVersion")) is not int or manifest["schemaVersion"] != 1:
        raise ValueError(f"{MANIFEST}: schemaVersion must be 1")
    build = manifest.get("build")
    if not isinstance(build, dict) or build.get("engine") != "xelatex":
        raise ValueError(f"{MANIFEST}: build.engine must be 'xelatex' for noteformyself")
    seen = {field: set() for field in ("id", "tex", "url")}
    normalized_notes = []
    for index, note in enumerate(manifest["notes"]):
        location = f"{MANIFEST}:notes[{index}]"
        if not isinstance(note, dict):
            raise ValueError(f"{location}: expected a note object")
        for field in ("id", "title"):
            value = note.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{location}.{field}: expected a nonempty string")
        if type(note.get("compile")) is not bool:
            raise ValueError(f"{location}.compile: expected true or false")
        status = note.get("status")
        if not isinstance(status, dict) or any(
            type(status.get(field)) is not int or status[field] not in (0, 1)
            for field in ("published", "finished")
        ):
            raise ValueError(f"{location}.status: published and finished must each be 0 or 1")
        tex = relative_path(note.get("tex"), ".tex", f"{location}.tex")
        url = relative_path(note.get("url"), ".pdf", f"{location}.url")
        if url.parts[0] != "pdf":
            raise ValueError(f"{location}.url: PDF URLs must start with 'pdf/'")
        note = {**note, "tex": tex.as_posix(), "url": url.as_posix()}
        for field in seen:
            value = note[field]
            if value in seen[field]:
                raise ValueError(f"{location}.{field}: duplicate value: {value}")
            seen[field].add(value)
        source = repository / tex
        if not source.resolve().is_relative_to(repository.resolve()):
            raise ValueError(f"{location}: path resolves outside the repository")
        if note["compile"] and not source.is_file():
            raise ValueError(f"{location}.tex: file does not exist: {tex}")
        normalized_notes.append(note)
    return {**manifest, "notes": normalized_notes}


def choose_directory(label, directories):
    options = sorted(directories)
    if not options:
        raise ValueError(f"No {label} found")
    print(f"\nAvailable {label}")
    for number, directory in enumerate(options, start=1):
        print(f"  {number}) {directory.name}")
    while True:
        answer = input("Choose a number (or q to cancel): ").strip()
        if answer.lower() == "q":
            return None
        try:
            number = int(answer)
        except ValueError:
            number = 0
        if 1 <= number <= len(options):
            return options[number - 1]
        print(f"Enter a number from 1 to {len(options)}, or q.")


def write_manifest(path, manifest):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(manifest, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def append_note(repository, tex, title):
    import fcntl

    # Lock the directory so concurrent runs use the latest manifest, even
    # after the previous run atomically replaces the file.
    directory = os.open(repository, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        manifest = read_manifest(repository)
        existing = validate_manifest(repository, manifest)["notes"]
        if any(note["tex"] == tex.as_posix() for note in existing):
            print(f"Already listed in {MANIFEST}: {tex}")
            return

        used_ids = {note["id"] for note in existing}
        base_id = tex.stem
        if base_id in used_ids:
            base_id = f"{tex.parent.parent.name}-{tex.stem}"
        note_id = base_id
        suffix = 2
        while note_id in used_ids:
            note_id = f"{base_id}-{suffix}"
            suffix += 1

        manifest["notes"].append({
            "id": note_id,
            "title": title,
            "tex": tex.as_posix(),
            "url": (Path("pdf") / tex.with_suffix(".pdf")).as_posix(),
            "compile": True,
            "status": {"published": 0, "finished": 0},
        })
        validate_manifest(repository, manifest)
        write_manifest(repository / MANIFEST, manifest)
        print(f"Added {title} to {MANIFEST}.")
    finally:
        os.close(directory)


def add_section(repository):
    try:
        chapter = choose_directory(
            "chapters", (path for path in (repository / "chapters").iterdir() if path.is_dir())
        )
        if chapter is None:
            return
        section = choose_directory(
            f"sections in {chapter.name}",
            (path for path in chapter.iterdir() if (path / f"{path.name}.tex").is_file()),
        )
        if section is None:
            return
        tex = (section / f"{section.name}.tex").relative_to(repository)
        default_title = tex.stem.replace("-", " ").replace("_", " ").strip().title() or tex.stem
        title = input(f"Site title [{default_title}]: ").strip() or default_title
    except (EOFError, KeyboardInterrupt):
        print()
        return
    append_note(repository, tex, title)


def selected_notes(manifest):
    return [note for note in manifest["notes"] if note["compile"]]


def write_roots(manifest):
    notes = selected_notes(manifest)
    roots = "\n".join(note["tex"] for note in notes)
    if roots:
        print(roots)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"compile_required={str(bool(notes)).lower()}\n")
            stream.write(f"engine={manifest['build']['engine']}\n")
            stream.write(f"root_files<<__NOTE_ROOTS__\n{roots}\n__NOTE_ROOTS__\n")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("Selected notes:\n\n" if notes else "No notes selected.\n")
            for note in notes:
                stream.write(f"- `{note['tex']}` → `{note['url']}`\n")


def assemble_site(repository, manifest):
    notes = selected_notes(manifest)
    # Check every expected output before staging. An incomplete build must not
    # replace the previously deployed site with a partial collection.
    for note in notes:
        pdf = (repository / note["tex"]).with_suffix(".pdf")
        if not pdf.resolve().is_relative_to(repository.resolve()):
            raise ValueError(f"PDF resolves outside the repository: {pdf}")
        with pdf.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError(f"Not a compiled PDF: {pdf}")

    template = (repository / ".github/pages/index.html").read_text(encoding="utf-8")
    site = repository / "_site"
    if site.exists():
        shutil.rmtree(site)
    site.mkdir()
    items = []
    for note in notes:
        pdf = Path(note["tex"]).with_suffix(".pdf")
        route = Path(note["url"])
        destination = site / route
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repository / pdf, destination)
        publication = "Published" if note["status"]["published"] else "Unpublished"
        completion = "Finished" if note["status"]["finished"] else "Draft"
        items.append(
            f'<li><a href="{quote(route.as_posix())}">'
            f'{html.escape(note["title"])}<span class="format">PDF</span></a>'
            f'<div class="statuses"><span class="status">{publication}</span>'
            f'<span class="status">{completion}</span></div></li>'
        )
    content = (
        '<ul class="notes">\n' + "\n".join(items) + "\n</ul>"
        if items else '<p class="empty">No notes have been published yet.</p>'
    )
    (site / "index.html").write_text(
        template.replace("<!-- NOTE_LIST -->", content), encoding="utf-8"
    )
    (site / ".nojekyll").touch()
    # Expose the same per-document metadata as the sibling sites, limited to
    # the entries whose PDFs are included in this deployment.
    (site / MANIFEST).write_text(
        json.dumps({**manifest, "notes": notes}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (site / "build.json").write_text(
        json.dumps({
            "commit": os.environ.get("GITHUB_SHA"),
            "builtAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Staged {len(notes)} PDF(s) in {site}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("roots", "site", "add"))
    args = parser.parse_args()
    try:
        if args.command == "add":
            add_section(REPOSITORY)
        else:
            manifest = load_manifest(REPOSITORY)
            if args.command == "roots":
                write_roots(manifest)
            else:
                assemble_site(REPOSITORY, manifest)
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
