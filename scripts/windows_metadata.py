"""Prepare Windows version resources and portable third-party notices."""

import argparse
import re
import runpy
import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = runpy.run_path(str(ROOT / "mate" / "__init__.py"))["__version__"]
RUNTIME = [
    "annotated-doc",
    "annotated-types",
    "anyio",
    "certifi",
    "click",
    "colorama",
    "fastapi",
    "greenlet",
    "h11",
    "httpcore",
    "httpx",
    "idna",
    "playwright",
    "psutil",
    "pydantic",
    "pydantic-core",
    "packaging",
    "pygments",
    "pyinstaller",
    "pytest",
    "pywin32",
    "setuptools",
    "starlette",
    "tree-sitter",
    "tree-sitter-javascript",
    "typing-extensions",
    "typing-inspection",
    "uvicorn",
]


def version_resource():
    if not re.fullmatch(r"\d+\.\d+\.\d+", VERSION):
        raise ValueError("Expected a three-part version")
    number = (*map(int, VERSION.split(".")), 0)
    return f"""VSVersionInfo(
 ffi=FixedFileInfo(filevers={number}, prodvers={number}, mask=63, flags=0,
                    OS=0x40004, fileType=1, subtype=0, date=(0,0)),
 kids=[StringFileInfo([StringTable('040904B0', [
   StringStruct('FileDescription', 'MATE for Windows'),
   StringStruct('ProductName', 'MATE'),
   StringStruct('FileVersion', '{VERSION}'),
   StringStruct('ProductVersion', '{VERSION}'),
   StringStruct('OriginalFilename', 'MATE.exe')])]),
   VarFileInfo([VarStruct('Translation', [1033,1200])])])
"""


def notices(dest):
    shutil.copytree(ROOT / "licenses", dest, dirs_exist_ok=True)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", dest / "Python.txt")
    for file in (ROOT / "web").glob("*-license.txt"):
        shutil.copyfile(file, dest / file.name)
    for file in (ROOT / "library").glob("*/*.txt"):
        if file.stem.lower() in {"notice", "license"}:
            shutil.copyfile(file, dest / f"{file.parent.name}-{file.name}")
    for name in RUNTIME:
        dist = metadata.distribution(name)
        files = [
            f
            for f in dist.files or ()
            if ".dist-info/" in str(f)
            and f.name.lower().startswith(("license", "copying", "notice"))
        ]
        if not files:
            raise ValueError(f"Missing license for {name}")
        for index, file in enumerate(files):
            shutil.copyfile(
                dist.locate_file(file), dest / f"{name}-{dist.version}-{index}.txt"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("resource", type=Path)
    parser.add_argument("--notices", type=Path)
    args = parser.parse_args()
    if args.notices:
        notices(args.notices)
    else:
        args.resource.parent.mkdir(exist_ok=True, parents=True)
        args.resource.write_text(version_resource(), encoding="utf-8")
