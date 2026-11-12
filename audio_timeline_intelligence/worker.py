"""Isolated runtime setup and offline audio analysis. This module never imports bpy."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen
from zipfile import BadZipFile

MODEL_REVISION = "729c1a6730fb549c20a1c73a3d3f96f11020225e"
MODEL_URL = f"https://huggingface.co/onnx-community/wav2vec2-base-960h-ONNX/resolve/{MODEL_REVISION}"
MODEL_FILES = {
    "onnx/model_quantized.onnx": "1d9a366c27b2966625cd5035ac3db8847c53bba617169912bb251b42975a3a22",
    "vocab.json": "4178db26b3c7570f6a47f14ac6a1c7b32950b8c2800fb097287e53776934f1c5",
}
REQUIREMENTS = Path(__file__).with_name("worker-requirements.txt")
ENGINE_VERSION = 2
ACOUSTIC_CACHE_VERSION = 1
MAX_ACOUSTIC_CACHE_BYTES = 64 * 1024 * 1024


def progress(message):
    print(message, flush=True)


def fingerprint(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def document_signature(document):
    content = json.dumps([document["story"], document["storyboard"]], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        except Exception:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def worker_python(root):
    return root / "runtime" / "Scripts" / "python.exe"


def verify_models(models):
    for source, expected in MODEL_FILES.items():
        path = models / Path(source).name
        if not path.is_file() or fingerprint(path) != expected:
            raise ValueError(f"{path.name} is missing or damaged. Run Set Up / Repair.")


def setup(root, models, wheelhouse):
    import msvcrt

    root.parent.mkdir(parents=True, exist_ok=True)
    with (root.parent / "setup.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise ValueError("ATI setup is already running in another Blender window.") from error
        setup_runtime(root, models, wheelhouse)


def setup_runtime(root, models, wheelhouse):
    if sys.platform != "win32" or sys.version_info[:2] not in {(3, 11), (3, 13), (3, 14)} or sys.maxsize <= 2**32:
        raise ValueError("Use a supported 64-bit Windows Python installation.")
    ready = root / "ready.json"
    ready.unlink(missing_ok=True)
    python = worker_python(root)
    if not python.is_file():
        progress("Creating the isolated audio runtime")
        subprocess.run([sys.executable, "-m", "venv", str(root / "runtime")], check=True)
    progress("Installing audio runtime and decoder")
    install = [str(python), "-m", "pip", "--disable-pip-version-check", "install",
               "--only-binary=:all:", "-r", str(REQUIREMENTS)]
    if wheelhouse:
        install.extend(["--no-index", "--find-links", str(wheelhouse)])
    subprocess.run(install, check=True)

    models.mkdir(parents=True, exist_ok=True)
    for source, expected in MODEL_FILES.items():
        path = models / Path(source).name
        if path.is_file() and fingerprint(path) == expected:
            continue
        if wheelhouse:
            raise ValueError("Copy the verified model files into the model folder before offline setup.")
        progress(f"Downloading speech model component {path.name}")
        temporary = path.with_suffix(f".{os.getpid()}.download")
        try:
            with urlopen(f"{MODEL_URL}/{source}", timeout=60) as response, temporary.open("wb") as output:
                total = int(response.headers.get("Content-Length", "0"))
                received = 0
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    received += len(chunk)
                    if total and (received // (8 * 1024 * 1024) != (received - len(chunk)) // (8 * 1024 * 1024)):
                        progress(f"Downloading speech model ({received / total:.0%})")
            if fingerprint(temporary) != expected:
                raise ValueError(f"Integrity check failed for {path.name}. Retry setup.")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    progress("Checking the decoder and speech model")
    subprocess.run([str(python), __file__, "check", str(models)], check=True)
    write_json(ready, {
        "model_revision": MODEL_REVISION, "models": str(models),
        "model_bytes": sum((models / Path(name).name).stat().st_size for name in MODEL_FILES),
        "runtime_bytes": sum(file.stat().st_size for file in (root / "runtime").rglob("*") if file.is_file()),
    })
    progress("Audio analysis is ready")


def available_cpus():
    if sys.platform == "win32":
        import ctypes

        process_mask = ctypes.c_size_t()
        system_mask = ctypes.c_size_t()
        if ctypes.windll.kernel32.GetProcessAffinityMask(
                ctypes.c_void_p(-1), ctypes.byref(process_mask), ctypes.byref(system_mask)):
            return max(1, process_mask.value.bit_count())
    return getattr(os, "process_cpu_count", os.cpu_count)() or 1


def session_for(models, mode="ARTIST"):
    import onnxruntime as ort

    options = ort.SessionOptions()
    available = available_cpus()
    options.intra_op_num_threads = min(2 if mode == "ARTIST" else 8, available)
    if mode == "ARTIST" or available <= 4:
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(models / "model_quantized.onnx"), options,
                                providers=["CPUExecutionProvider"])


def decode(audio_path, mode="ARTIST"):
    import imageio_ffmpeg
    import numpy as np

    if not audio_path.is_file():
        raise ValueError("The narration file is missing. Select it again in Project.")
    command = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", "-threads",
               "1" if mode == "ARTIST" else "0", "-i", str(audio_path),
               "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"]
    result = subprocess.run(command, capture_output=True)
    if result.returncode or not result.stdout:
        raise ValueError("Could not decode this narration. Choose a valid WAV, MP3, FLAC, or M4A file.")
    audio = np.frombuffer(result.stdout, dtype="<f4")
    if not np.isfinite(audio).all():
        raise ValueError("The narration contains invalid samples.")
    return audio


def cached_logits(cache_path, key, frames, labels, compute):
    import numpy as np

    if cache_path is None:
        return compute(), False
    try:
        if cache_path.stat().st_size <= MAX_ACOUSTIC_CACHE_BYTES:
            with np.load(cache_path, allow_pickle=False) as archive:
                if archive["key"].item() == key:
                    logits = archive["logits"]
                    if (logits.shape == (frames, labels) and logits.dtype == np.float32
                            and np.isfinite(logits).all()):
                        progress("Reusing cached audio analysis")
                        return logits, True
    except (OSError, ValueError, KeyError, EOFError, BadZipFile):
        pass

    logits = compute()
    if logits.nbytes + 4096 <= MAX_ACOUSTIC_CACHE_BYTES:
        temporary = None
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=cache_path.parent, delete=False) as file:
                temporary = Path(file.name)
                np.savez(file, key=key, logits=logits)
            temporary.replace(cache_path)
        except OSError:
            progress("Audio cache could not be saved. Continuing with this analysis.")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return logits, False


def run_analysis(request_path, output_path):
    from alignment import analyze, detect_pauses, speech_logits

    request = json.loads(request_path.read_text(encoding="utf-8"))
    models = Path(request["models"])
    audio_path = Path(request["audio"])
    mode = request.get("mode", "ARTIST")
    if mode not in {"ARTIST", "FASTER"}:
        raise ValueError("Choose Artist or Faster analysis mode.")
    previous = request.get("pause_refresh")
    progress("Decoding narration")
    audio_hash = fingerprint(audio_path)
    audio = decode(audio_path, mode)
    if fingerprint(audio_path) != audio_hash:
        raise ValueError("The narration changed during decoding. Retry analysis.")
    if previous:
        if (previous["audio_sha256"] != audio_hash
                or previous.get("document_signature") != document_signature(request["document"])
                or previous["docx_sha256"] != request["document"]["source_sha256"]):
            raise ValueError("The input files changed. Run full narration analysis.")
        progress("Refreshing pause detection")
        settings = request["settings"]
        result = dict(previous, pauses=detect_pauses(audio, settings["minimum"], settings["major"], settings["long"]))
        settings["confidence"] = previous["settings"]["confidence"]
    else:
        progress("Verifying local speech model")
        verify_models(models)
        vocabulary = json.loads((models / "vocab.json").read_text(encoding="utf-8"))
        cache_path = Path(request["audio_cache"]) if request.get("audio_cache") else None
        cache_key = f"{ACOUSTIC_CACHE_VERSION}:{MODEL_REVISION}:{audio_hash}"
        cache_hit = False

        def compute_logits():
            progress("Loading local speech model")
            return speech_logits(session_for(models, mode), audio, progress)

        def load_logits():
            nonlocal cache_hit
            frames = max(0, (len(audio) - 400) // 320 + 1)
            logits, cache_hit = cached_logits(cache_path, cache_key, frames, len(vocabulary), compute_logits)
            return logits

        result = analyze(request["document"], audio, vocabulary, **request["settings"],
                         progress=progress, load_logits=load_logits)
        result["audio_cache_hit"] = cache_hit
        result["analysis_mode"] = mode
    result.update(schema_version=1, engine_version=ENGINE_VERSION, model_revision=MODEL_REVISION,
                  audio_sha256=audio_hash, docx_sha256=request["document"]["source_sha256"],
                  document_signature=document_signature(request["document"]),
                  settings=request["settings"], analyzed_at=datetime.now(timezone.utc).isoformat())
    write_json(output_path, result)
    progress("Analysis complete")


def main():
    cli = argparse.ArgumentParser()
    commands = cli.add_subparsers(dest="action", required=True)
    install = commands.add_parser("setup")
    install.add_argument("root", type=Path)
    install.add_argument("models", type=Path)
    install.add_argument("--wheelhouse", type=Path)
    check = commands.add_parser("check")
    check.add_argument("models", type=Path)
    run = commands.add_parser("analyze")
    run.add_argument("request", type=Path)
    run.add_argument("output", type=Path)
    intent = commands.add_parser("interpret")
    intent.add_argument("request", type=Path)
    intent.add_argument("output", type=Path)
    args = cli.parse_args()
    try:
        if args.action == "setup":
            setup(args.root, args.models, args.wheelhouse)
        elif args.action == "check":
            import imageio_ffmpeg
            import numpy as np

            verify_models(args.models)
            session = session_for(args.models)
            assert session.run(None, {session.get_inputs()[0].name: np.zeros((1, 16000), dtype=np.float32)})[0].shape[-1] == 32
            subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-version"], check=True,
                           stdout=subprocess.DEVNULL)
        elif args.action == "interpret":
            from animation_intent import interpret

            request = json.loads(args.request.read_text(encoding="utf-8"))
            write_json(args.output, interpret(request["sentence"], request["model"], Path(request["cache"])))
        else:
            run_analysis(args.request, args.output)
    except Exception as error:
        progress(f"Error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
