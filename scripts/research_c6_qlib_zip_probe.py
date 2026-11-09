"""Build a tiny, hash-verified Qlib data probe from a quarantined public ZIP."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.c6_public_parquet_audit import verify_public_zip_against_manifest


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def make_probe(archive_path: Path, manifest_path: Path, destination: Path, *, symbols: int = 5) -> dict:
    if destination.exists():
        raise FileExistsError(f"refusing to overwrite existing probe directory: {destination}")
    if not 1 <= symbols <= 20:
        raise ValueError("symbol count must be between 1 and 20")

    audit = verify_public_zip_against_manifest(archive_path, manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    listed = {row["path"]: (row["size"], row["sha256"]) for row in manifest["files"]}
    root = "cn_data/"
    fixed = ["cn_data/calendars/day.txt", "cn_data/instruments/all.txt", "cn_data/stock_basic.csv"]
    if any(name not in listed for name in fixed):
        raise ValueError("required Qlib probe metadata is missing from manifest")

    with zipfile.ZipFile(archive_path) as zf:
        instrument_bytes = zf.read("cn_data/instruments/all.txt")
        active_symbols: list[str] = []
        for line in instrument_bytes.decode("utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0] and parts[0] not in active_symbols:
                active_symbols.append(parts[0])
            if len(active_symbols) == symbols:
                break
        if len(active_symbols) != symbols:
            raise ValueError("could not select the requested deterministic instrument sample")

        selected = set(fixed)
        feature_files_by_symbol: dict[str, list[str]] = {symbol: [] for symbol in active_symbols}
        for name in listed:
            if name.startswith(root + "features/"):
                relative = name[len(root + "features/"):]
                symbol = relative.split("/", 1)[0]
                if symbol in feature_files_by_symbol:
                    feature_files_by_symbol[symbol].append(name)
        for symbol, files in feature_files_by_symbol.items():
            if not files:
                raise ValueError(f"no Qlib feature files for selected symbol {symbol}")
            selected.update(files)

        infos: dict[str, zipfile.ZipInfo] = {}
        for info in zf.infolist():
            if info.is_dir():
                continue
            if info.filename in selected:
                if info.filename in infos:
                    raise ValueError("duplicate ZIP member in selected probe")
                infos[info.filename] = info
        if set(infos) != selected:
            raise ValueError("selected probe members do not match the ZIP inventory")

        destination.mkdir(parents=True, exist_ok=False)
        outputs = []
        for name in sorted(selected):
            posix = PurePosixPath(name)
            if posix.is_absolute() or "\\" in name or any(part in ("", ".", "..") for part in posix.parts):
                raise ValueError("unsafe ZIP member path")
            if not name.startswith(root):
                raise ValueError("probe member escaped cn_data root")
            output_path = destination.joinpath(*posix.parts[1:])
            output_path.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            byte_count = 0
            with zf.open(infos[name]) as source, output_path.open("xb") as target:
                while chunk := source.read(1024 * 1024):
                    byte_count += len(chunk)
                    if byte_count > listed[name][0]:
                        raise ValueError("member stream exceeded manifest size")
                    digest.update(chunk)
                    target.write(chunk)
            if byte_count != listed[name][0] or digest.hexdigest() != listed[name][1]:
                raise ValueError(f"member failed manifest verification: {name}")
            outputs.append({"path": name, "size": byte_count, "sha256": digest.hexdigest()})

    return {
        "schema": "c6-public-qlib-probe-v1",
        "purpose": "engineering_reader_smoke_only",
        "dataset": manifest.get("dataset"),
        "source_archive_sha256": audit["archive_sha256"],
        "source_manifest_sha256": audit["manifest_sha256"],
        "instrument_selection": {"method": "first_symbols_in_publisher_all_list", "random": False,
                                  "symbols": active_symbols},
        "members_extracted": len(outputs),
        "bytes_extracted": sum(row["size"] for row in outputs),
        "files": outputs,
        "publisher_authenticity": "not_confirmed",
        "redistribution_rights": "not_confirmed",
        "point_in_time_semantics": "not_confirmed",
        "product_source_admission": "not_accepted",
        "forecast_effect": "not_confirmed",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True, help="new directory for extracted cn_data subset")
    parser.add_argument("--report", type=Path, required=True, help="new JSON receipt path")
    parser.add_argument("--symbols", type=int, default=5)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("report already exists; choose a new path")
    result = make_probe(args.archive, args.manifest, args.destination, symbols=args.symbols)
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(payload)
    print(json.dumps({"status": "probe_subset_ready", "symbols": len(result["instrument_selection"]["symbols"]),
                      "files": result["members_extracted"], "bytes": result["bytes_extracted"],
                      "report": str(args.report)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
