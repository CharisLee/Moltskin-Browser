"""Check the packaged dashboard against the web assets in this checkout."""

from __future__ import annotations

import argparse
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


def check_assets(staged: Path, source: Path = WEB) -> list[str]:
    problems = []
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.name.startswith(".") or path.suffix == ".pyc":
            continue
        relative = path.relative_to(source)
        target = staged / relative
        if not target.is_file():
            problems.append(f"Missing web asset {relative}")
        elif path.read_bytes() != target.read_bytes():
            problems.append(f"Outdated web asset {relative}")
    return problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staged", type=Path, help="staged web directory")
    parser.add_argument("--source", type=Path, default=WEB, help="source web directory (default: repo web/)")
    args = parser.parse_args()
    errors = check_assets(args.staged, args.source)
    if errors:
        raise SystemExit("\n".join(errors))
