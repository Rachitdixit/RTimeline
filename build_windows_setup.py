"""Package the Windows installer with verified models and offline audio wheels."""
import argparse
import hashlib
from pathlib import Path
import runpy
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


def build(offline, destination):
    repo = Path(__file__).resolve().parent
    addon = repo / "audio_timeline_intelligence"
    runpy.run_path(str(addon / "worker.py"))["verify_models"](offline / "models")
    wheels = sorted((offline / "wheels").glob("*.whl"))
    if not wheels:
        raise ValueError("Supply the offline audio dependency wheels.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".zip.part")
    try:
        with tempfile.TemporaryDirectory() as directory:
            extension = runpy.run_path(str(addon / "build_release.py"))["build"](Path(directory))
            with ZipFile(temporary, "w", ZIP_DEFLATED) as archive:
                for name in ("Install-RTimeline.bat", "Install-RTimeline.ps1", "install_rtimeline.py"):
                    archive.write(repo / name, "RTimeline Setup/" + name)
                archive.write(extension, "RTimeline Setup/RTimeline.zip")
                for path in [offline / "models/model_quantized.onnx", offline / "models/vocab.json", *wheels]:
                    archive.write(path, "RTimeline Setup/" + path.relative_to(offline).as_posix())
                archive.writestr("RTimeline Setup/START HERE.txt",
                    "Extract this ZIP completely and double-click Install-RTimeline.bat.\r\n"
                    "Save your work and close Blender when prompted. Setup continues automatically.\r\n"
                    "Setup installs RTimeline and its bundled audio dependencies and speech model offline.\r\n"
                    "The newest installed Blender 4.5 through 5.3 is chosen automatically.\r\n"
                    "If Blender is not found, choose blender.exe in the file picker.\r\n"
                    "When complete, open Blender, press N in the 3D Viewport, and choose RTimeline.\r\n"
                    "Backups and logs are in %LOCALAPPDATA%\\ATI\\installer.\r\n")
            with ZipFile(temporary) as archive:
                if archive.testzip():
                    raise ValueError("Setup archive integrity check failed.")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix(".zip.sha256").write_text(f"{digest}  {destination.name}\n", encoding="ascii")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("offline", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    print(build(args.offline, args.destination))
