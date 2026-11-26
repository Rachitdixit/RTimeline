"""Background integration test. Set ATI_ZIP, ATI_DOCX, ATI_AUDIO, ATI_MODELS and ATI_WHEELS."""

import importlib
import json
import os
import time
from pathlib import Path

import bpy

archive = Path(os.environ["ATI_ZIP"])
repo = next(repo for repo in bpy.context.preferences.extensions.repos
            if repo.enabled and not repo.use_remote_url)
assert bpy.ops.extensions.package_install_files(
    filepath=str(archive), directory=str(archive.parent), files=[{"name": archive.name}],
    repo=repo.module, enable_on_install=True,
) == {"FINISHED"}
package = f"bl_ext.{repo.module}.audio_timeline_intelligence"
ui = importlib.import_module(f"{package}.blender_ui")
prefs = bpy.context.preferences.addons[package].preferences
prefs.models = os.environ["ATI_MODELS"]
prefs.wheelhouse = os.environ["ATI_WHEELS"]


def wait_for_job():
    deadline = time.monotonic() + 120
    while ui.JOB is not None:
        assert time.monotonic() < deadline, "ATI worker timed out"
        ui.poll_job()
        time.sleep(0.1)
    settings = bpy.context.scene.ati
    assert not settings.status.startswith("Error:"), settings.diagnostics
    return settings


scene = bpy.context.scene
assert bpy.ops.ati.setup_audio() == {"FINISHED"}
settings = wait_for_job()
assert "is ready" in settings.status, settings.diagnostics
assert bpy.ops.ati.parse_document(filepath=os.environ["ATI_DOCX"]) == {"FINISHED"}
parsed = json.loads(settings.document.as_string())
assert len(parsed["storyboard"]) == 17
first = parsed["storyboard"][0]
assert bpy.ops.ati.correct_pair(entry=first["id"], narration=first["narration"],
                               visual=first["visual_description"]) == {"FINISHED"}
assert json.loads(settings.document.as_string())["storyboard"][0]["pairing_manually_confirmed"]
settings.audio = os.environ["ATI_AUDIO"]
assert bpy.ops.ati.analyze_audio() == {"FINISHED"}
settings = wait_for_job()
project, analysis = ui.checked_analysis(settings)
assert len(analysis["words"]) > 400
assert len(analysis["sentences"]) > 20
assert any(row["text"].endswith(",") for row in analysis["sentences"])
assert len(analysis["scenes"]) == 17
assert all(scene["mapping_status"] == "mapped" for scene in analysis["scenes"])
assert settings.analysis_mode == "ARTIST"
settings.analysis_mode = "FASTER"
assert bpy.ops.ati.analyze_audio(force=True) == {"FINISHED"}
settings = wait_for_job()
cached = ui.checked_analysis(settings)[1]
assert cached["analysis_mode"] == "FASTER" and cached["audio_cache_hit"]
assert cached["words"] == analysis["words"]
settings.analysis_mode = "ARTIST"
assert bpy.ops.ati.analyze_audio() == {"FINISHED"}
assert ui.JOB is None and "saved analysis" in settings.status
assert bpy.ops.ati.analyze_audio(pauses_only=True) == {"FINISHED"}
settings = wait_for_job()
assert ui.checked_analysis(settings)[1]["words"] == analysis["words"]
assert bpy.ops.ati.analyze_audio(force=True) == {"FINISHED"}
assert bpy.ops.ati.cancel() == {"FINISHED"}
settings = wait_for_job()
assert settings.status == "ATI task cancelled"
assert ui.checked_analysis(settings)[1]["audio_sha256"] == analysis["audio_sha256"]

settings.review_group = "sentences"
sentence = analysis["sentences"][0]
assert bpy.ops.ati.correct_timing(entry=sentence["id"], start=0.05, end=sentence["end_time"]) == {"FINISHED"}
assert ui.checked_analysis(settings)[1]["sentences"][0]["status"] == "manually_corrected"
assert bpy.ops.ati.view_analysis() == {"FINISHED"}

assert bpy.ops.ati.marker_categories(sentences_only=True) == {"FINISHED"}
assert bpy.ops.ati.preview_markers() == {"FINISHED"}
assert bpy.ops.ati.generate_markers() == {"FINISHED"}
assert len(scene.timeline_markers) > len(analysis["sentences"])
assert any("/W" in key for key in ui.ledger(scene))
assert all(row["name"] == row["caption"] for row in ui.ledger(scene).values())
assert all(row["category"] == "sentence" for row in ui.ledger(scene).values())
record = next(row for row in ui.ledger(scene).values() if row["frame"] > 500)
existing = ui.marker_matches(scene, record)
assert len(existing) == 1
scene.timeline_markers.remove(existing[0])
def action_for_missing():
    return next(action for row, action, _ in ui.current_plan(scene) if row["id"] == record["id"])
assert action_for_missing() == "Missing (recreation off)"
settings.recreate_missing = True
assert action_for_missing() == "Create"
assert bpy.ops.ati.preview_markers() == {"FINISHED"}
assert bpy.ops.ati.generate_markers() == {"FINISHED"}
assert len(ui.marker_matches(scene, record)) == 1
scene.timeline_markers.new(record["name"], frame=record["frame"])
assert action_for_missing() == "Ambiguous match"
other = scene.timeline_markers.new("Artist note", frame=record["frame"])
before = ui.ledger(scene)
assert bpy.ops.ati.remove_duplicate_markers() == {"FINISHED"}
assert len(ui.marker_matches(scene, record)) == 1
assert other in list(scene.timeline_markers)
assert ui.ledger(scene) == before
scene.timeline_markers.remove(other)
assert bpy.ops.ati.remove_markers() == {"FINISHED"}

assert bpy.ops.ati.marker_categories(enabled=False) == {"FINISHED"}
settings.scene.enabled = True
settings.include_uncertain = True
other = scene.timeline_markers.new("Artist marker", frame=77)
assert bpy.ops.ati.preview_markers() == {"FINISHED"}
assert bpy.ops.ati.generate_markers() == {"FINISHED"}
assert len(scene.timeline_markers) == 18
assert all(row["category"] == "scene" for row in ui.ledger(scene).values())

for marker in scene.timeline_markers:
    marker.select = False
owned = [marker for marker in scene.timeline_markers if marker.name != other.name]
edited, locked = owned[:2]
edited.frame += 1
edited_frame = edited.frame
locked.select = True
locked_frame = locked.frame
assert bpy.ops.ati.lock_markers(locked=True) == {"FINISHED"}
settings.audio_offset = 2.0
assert bpy.ops.ati.preview_markers() == {"FINISHED"}
assert bpy.ops.ati.generate_markers() == {"FINISHED"}
assert len(scene.timeline_markers) == 18
assert edited.frame == edited_frame and locked.frame == locked_frame and other.frame == 77

blend = Path(os.environ["BLENDER_USER_RESOURCES"]) / "verification.blend"
assert bpy.ops.wm.save_as_mainfile(filepath=str(blend)) == {"FINISHED"}
assert blend.with_suffix(".ati").is_dir()
old_sidecar = Path(settings.sidecar)
assert ui.sidecar_source(settings).parent == blend.with_suffix(".ati"), old_sidecar
assert bpy.ops.wm.open_mainfile(filepath=str(blend)) == {"FINISHED"}
scene = bpy.context.scene
assert ui.checked_analysis(scene.ati)[1]["sentences"][0]["status"] == "manually_corrected"
assert bpy.ops.ati.remove_markers() == {"FINISHED"}
assert len(scene.timeline_markers) == 3 and scene.timeline_markers.get("Artist marker").frame == 77
other_scene = bpy.data.scenes.new("Other scene")
other_scene.timeline_markers.new("Keep", frame=1)
scene["ati_preview"] = "stale preview"
assert bpy.ops.ati.remove_all_markers() == {"FINISHED"}
assert len(scene.timeline_markers) == 0
assert "ati_markers" not in scene and "ati_preview" not in scene
assert len(other_scene.timeline_markers) == 1
assert bpy.ops.ati.preview_markers() == {"FINISHED"}
assert bpy.ops.ati.generate_markers() == {"FINISHED"}
assert len(scene.timeline_markers) == 17
editor = scene.sequence_editor_create()
strip = editor.strips.new_sound(name="Narration", filepath=os.environ["ATI_AUDIO"], channel=1, frame_start=120)
strip.select = False
strip.frame_final_start = 130
strip.frame_final_end = 220
assert bpy.ops.ati.detect_audio_range() == {"FINISHED"}
assert (scene.frame_start, scene.frame_end) == (130, 219)
assert scene.ati.sequence_audio_name == strip.name
print(f"ATI end-to-end PASS on Blender {bpy.app.version_string}")
