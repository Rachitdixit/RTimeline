"""Install the bundled extension and prepare its existing isolated audio runtime."""
import importlib
import os
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from zipfile import ZipFile

import bpy

if not (4, 5, 0) <= bpy.app.version < (5, 4, 0):
    raise RuntimeError("Use Blender 4.5 through 5.3.")
package = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
python = Path(sys.prefix) / "bin" / "python.exe"
if not python.is_file():
    raise RuntimeError("The Blender installation is missing its Python executable.")
base = Path(os.environ["LOCALAPPDATA"]) / "ATI"
runtime = base / f"py{sys.version_info.major}{sys.version_info.minor}"
models = base / "models"
bundle = package.parent
wheelhouse = bundle / "wheels"
bundled_models = bundle / "models"
with tempfile.TemporaryDirectory(prefix="rtimeline-setup-") as directory:
    source = Path(directory)
    with ZipFile(package) as archive:
        # Only the setup worker and its pinned dependency list need extraction.
        for name in ("worker.py", "worker-requirements.txt"):
            (source / name).write_bytes(archive.read(name))
    command = [str(python), "-u", str(source / "worker.py"), "setup", str(runtime), str(models)]
    if wheelhouse.is_dir() and bundled_models.is_dir():
        runpy.run_path(str(source / "worker.py"))["verify_models"](bundled_models)
        models.mkdir(parents=True, exist_ok=True)
        for name in ("model_quantized.onnx", "vocab.json"):
            temporary = models / (name + ".install")
            shutil.copyfile(bundled_models / name, temporary)
            temporary.replace(models / name)
        command.extend(["--wheelhouse", str(wheelhouse)])
    subprocess.run(command, check=True)

repos = bpy.context.preferences.extensions.repos
repo = next((repo for repo in repos if repo.module == "user_default" and not repo.use_remote_url), None)
if repo is None:
    repo = next((repo for repo in repos if repo.enabled and not repo.use_remote_url), None)
if repo is None:
    raise RuntimeError("No local Blender extension repository is available.")
repo.enabled = True
backup = base / "installer" / ("backup-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
config = Path(bpy.utils.user_resource("CONFIG")) / "userpref.blend"
installed = Path(repo.directory) / "audio_timeline_intelligence"
if config.is_file() or installed.is_dir():
    backup.mkdir(parents=True, exist_ok=True)
    if config.is_file():
        shutil.copy2(config, backup / "userpref.blend")
    if installed.is_dir():
        shutil.copytree(installed, backup / "audio_timeline_intelligence")
    print(f"Existing settings and extension backed up to {backup}", flush=True)
result = bpy.ops.extensions.package_install_files(
    filepath=str(package), directory=str(package.parent), files=[{"name": package.name}],
    repo=repo.module, enable_on_install=True,
)
if result != {"FINISHED"}:
    raise RuntimeError("Blender could not install RTimeline.")
module = f"bl_ext.{repo.module}.audio_timeline_intelligence"
ui = importlib.import_module(module + ".blender_ui")
prefs = bpy.context.preferences.addons[module].preferences
prefs.python = ""
prefs.models = str(models)
prefs.wheelhouse = ""
importlib.import_module(module + ".worker").verify_models(models)
if module not in bpy.context.preferences.addons:
    raise RuntimeError("RTimeline was installed but could not be enabled.")
if bpy.ops.wm.save_userpref() != {"FINISHED"}:
    raise RuntimeError("Blender could not save the enabled extension.")
print("RTimeline and audio dependencies are ready.", flush=True)
