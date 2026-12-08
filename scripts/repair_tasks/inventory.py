"""Record portable bootstrap build inputs, without Docker layers or source clones."""

import argparse
import json
from pathlib import Path

from recovery import parent_links
from workflow import dump, sha


def inventory(metadata_files, out):
    images, visited = {}, set()

    def visit(path):
        path = Path(path).resolve()
        if path in visited:
            return
        visited.add(path)
        data = json.loads(path.read_text())
        for parent in parent_links(data):
            visit(path.parent / parent if not Path(parent).is_absolute() else Path(parent))
        files = {}
        for p in sorted(path.parent.rglob("*")):
            rel = p.relative_to(path.parent)
            if "repo" in rel.parts or ".git" in rel.parts or "__pycache__" in rel.parts:
                continue
            if not p.is_file() or not (
                p.name in {"Dockerfile", "image.json", "installed.txt"}
                or p.suffix in {".lock", ".in", ".py"}
            ):
                continue
            if p.is_symlink():
                raise ValueError("Symlink in build inputs")
            files[str(rel)] = dict(path=str(p.resolve()), sha256=sha(p))
        if not files:
            raise ValueError("No portable environment files")
        images[data["image_tag"]] = dict(image_digest=data["image_digest"], files=files)

    for path in metadata_files:
        visit(path)
    dump(out, dict(images=images))
    return dict(environments=len(images), output=str(out))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", type=Path, action="append", required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args()
    print(json.dumps(inventory(a.image, a.out)))
