"""Check local links, matrix/case identity and column counts. No hardware or network."""
import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "docs" / "spec"
TOPICS = {"runtime": "R", "probes": "P", "acquisition": "A"}


def validate():
    errors = []
    links = 0
    for path in sorted(SPEC.glob("*.md")):
        width = None
        for line_no, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            where = f"{path.name}:{line_no}"
            if text.startswith("|"):
                count = len(re.split(r"(?<!\\)\|", text))
                if width is None:
                    width = count
                elif count != width:
                    errors.append(f"{where}: table column count differs")
            else:
                width = None
            if re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]", text):
                errors.append(f"{where}: local drive path")
            for href in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
                if href.startswith(("https://", "http://")):
                    continue
                rel, _, title = unquote(href).partition("#")
                target = (path.parent / rel).resolve() if rel else path
                links += 1
                if not target.exists() or not target.is_relative_to(ROOT):
                    errors.append(f"{where}: bad link {href}")
                elif title and target.suffix == ".md" and target.parent == SPEC:
                    headers = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
                    anchors = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headers}
                    if title not in anchors:
                        errors.append(f"{where}: missing heading {href}")

    total = 0
    for topic, prefix in TOPICS.items():
        spec = (SPEC / f"{topic}.md").read_text(encoding="utf-8")
        cases = (SPEC / f"{topic}-cases.md").read_text(encoding="utf-8")
        ids = re.findall(rf"^\| ({prefix}\d+) ", spec, re.M)
        tests = re.findall(rf"^\| T-({prefix}\d+) \|", cases, re.M)
        if not ids or len(set(ids)) != len(ids) or sorted(ids) != sorted(tests):
            errors.append(f"{topic}: missing, duplicate or unmatched IDs: {set(ids) ^ set(tests)}")
        for key in ids:
            row = next(line for line in spec.splitlines() if line.startswith(f"| {key} "))
            if f"| T-{key} |" not in row:
                errors.append(f"{topic}: missing test for {key}")
        total += len(ids)
    compat = (SPEC / "versions.md").read_text(encoding="utf-8")
    extra = re.findall(r"^\| (C\d+)\b", compat, re.M)
    if not extra or len(set(extra)) != len(extra) or sorted(extra) != sorted(re.findall(r"\bT-(C\d+)\b", compat)):
        errors.append("compatibility: missing, duplicate or unmatched checks")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"{total} feature cases, {len(extra)} compatibility cases, {links} local links")


if __name__ == "__main__":
    validate()
