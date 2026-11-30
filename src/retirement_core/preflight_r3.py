"""Run a redacted, local-only readiness check using the trusted Retirement loader."""

import argparse
import importlib.util
import sys
from pathlib import Path

from retirement_core.application.r3_preflight import assess_r3
from retirement_core.infrastructure.rules.json_provider import JsonRuleDatasetProvider


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--retirement-root", type=Path, required=True, help="Trusted local r3 folder"
    )
    parser.add_argument("--rules-path", type=Path, default=Path("data/rules"))
    parser.add_argument("--end-year", type=int)
    args = parser.parse_args()
    root: Path = args.retirement_root.resolve()
    spec = importlib.util.spec_from_file_location(
        "_private_r3_sources", root / "engine" / "sources.py"
    )
    if spec is None or spec.loader is None:
        print("blocked: local source loader not found")
        return 2
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
        bundle = module.load(root)
        rows = assess_r3(bundle, JsonRuleDatasetProvider(args.rules_path), end_year=args.end_year)
    except OSError, ValueError, TypeError, KeyError, ImportError:
        print(
            "blocked: local source, release, or horizon validation failed; private details omitted"
        )
        return 2
    for row in rows:
        print(f"{row.status}: {row.area}: {row.detail}")
    return 2 if any(row.status == "blocked" for row in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
