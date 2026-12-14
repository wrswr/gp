"""Collect only the installed platform's TdxAiData runtime assets.

The vendor's INI is bundled with an empty token. Deployments must supply their
own data-service Key outside the image/application package.
"""
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_submodules, get_package_paths


package_dir, _ = get_package_paths("tdxaidata")
package_dir = Path(package_dir)
lib_dir = package_dir / "lib"

if sys.platform == "win32":
    library_suffixes = {".dll"}
elif sys.platform == "darwin":
    library_suffixes = {".dylib"}
else:
    library_suffixes = {".so"}

datas = []
binaries = []
ini_path = lib_dir / "TdxAiData.ini"
if ini_path.is_file():
    datas.append((str(ini_path), "tdxaidata/lib"))
for license_path in package_dir.glob("LICENSE*"):
    if license_path.is_file():
        datas.append((str(license_path), "tdxaidata"))
for path in lib_dir.rglob("*"):
    if path.is_file() and path.suffix.lower() in library_suffixes:
        destination = Path("tdxaidata/lib") / path.parent.relative_to(lib_dir)
        binaries.append((str(path), str(destination)))

hiddenimports = collect_submodules("tdxaidata")
