"""Create the Blender extension ZIP from the manifest and bundled wheels."""

import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def build(destination):
    source = Path(__file__).resolve().parent
    manifest_path = source / "blender_manifest.toml"
    manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    paths = [item for item in manifest["build"]["paths"] if not item.endswith("/")]
    files = ["blender_manifest.toml", *paths, *manifest["wheels"]]
    for file in files:
        if not (source / file).is_file():
            raise FileNotFoundError(source / file)
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / f'{manifest["name"]}-{manifest["version"]}.zip'
    with ZipFile(archive, "x", ZIP_DEFLATED) as output:
        for file in files:
            output.write(source / file, Path(file).as_posix())
    with ZipFile(archive) as output:
        if output.testzip() is not None:
            raise ValueError("The packaged extension did not pass archive validation.")
    return archive.resolve()


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("output")))
