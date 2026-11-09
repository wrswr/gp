from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from webui.services.c6_model_artifact_installer import install_pinned_kronos_mini
from webui.services.paths import project_root, user_root


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline install of hash-pinned C6 Kronos-mini artifacts")
    parser.add_argument(
        "--source-models",
        type=Path,
        default=project_root() / "lab_tmp" / "c6_kronos_mini_runtime_20261103" / "models",
        help="Directory containing Kronos-mini and Kronos-Tokenizer-2k",
    )
    parser.add_argument("--user-root", type=Path, default=user_root())
    args = parser.parse_args()
    result = install_pinned_kronos_mini(args.source_models, args.user_root)
    print(json.dumps({"status": "PINNED_MODEL_INSTALLED", "artifacts": result,
                      "destination": str(args.user_root / "models" / "c6-pinned")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
