"""Disposable Blender fixture. Set RCTRL_SOURCE to the RCTRL checkout."""

import json
import os
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import addon_utils
import bpy

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), os.environ["RCTRL_SOURCE"]]
addon_utils.enable("rctrl", default_set=True)
addon_utils.enable("audio_timeline_intelligence", default_set=True)
import rctrl
from rctrl import kimodo, mocap
from audio_timeline_intelligence import animation_intent, blender_ui as ui
from audio_timeline_intelligence.timeline import analysis_revision

context = bpy.context
scene = context.scene
bpy.ops.object.armature_add()
target = context.object
target.name = "Fixture Rig"
bpy.ops.object.mode_set(mode="EDIT")
target.data.edit_bones.remove(target.data.edit_bones[0])
for name in sorted(set(mocap.CORE) | set(kimodo.reference_mapping().values())):
    bone = target.data.edit_bones.new(name)
    bone.head, bone.tail = (0, 0, 1), (0, 0, 2)
bpy.ops.object.mode_set(mode="OBJECT")


def make_action(label):
    action = bpy.data.actions.new(label)
    slot = action.slots.new("OBJECT", target.name)
    channelbag = action.layers.new("Fixture").strips.new(type="KEYFRAME").channelbag(slot, ensure=True)
    curve = channelbag.fcurves.new('pose.bones["torso"].location', index=0)
    curve.keyframe_points.insert(1, 0.0)
    curve.keyframe_points.insert(10, 1.0)
    return action


def synthetic_bvh():
    joints = [
        ("Hips", None, (0, 0, 100)),
        ("Spine1", "Hips", (0, 0, 10)),
        ("Spine2", "Spine1", (0, 0, 10)),
        ("Chest", "Spine2", (0, 0, 10)),
        ("Head", "Chest", (0, 0, 15)),
        ("LeftArm", "Chest", (15, 0, 0)),
        ("RightArm", "Chest", (-15, 0, 0)),
        ("LeftLeg", "Hips", (10, 0, -10)),
        ("RightLeg", "Hips", (-10, 0, -10)),
        ("LeftShin", "LeftLeg", (0, 0, -30)),
        ("RightShin", "RightLeg", (0, 0, -30)),
    ]
    lines = ["HIERARCHY"]

    def joint(name, offset, indent=""):
        root = not indent
        lines.extend((indent + ("ROOT " if root else "JOINT ") + name, indent + "{",
                      indent + "  OFFSET " + " ".join(map(str, offset)),
                      indent + ("  CHANNELS 6 Xposition Yposition Zposition" if root else "  CHANNELS 3")
                      + " Zrotation Xrotation Yrotation"))
        children = [(child, location) for child, parent, location in joints if parent == name]
        if children:
            for child, location in children:
                joint(child, location, indent + "  ")
        else:
            lines.extend(indent + line for line in ("  End Site", "  {", "    OFFSET 0 0 5", "  }"))
        lines.append(indent + "}")

    joint(joints[0][0], joints[0][2])
    lines.extend(("MOTION", "Frames: 4", "Frame Time: 0.0416666667"))
    for frame in range(4):
        lines.append(" ".join(map(str, [frame * 3, 0, 0, 0, 0, 0] + [frame, 0, 0] * (len(joints) - 1))))
    return "\n".join(lines) + "\n"


artist_action = make_action("Artist animation")
anim = target.animation_data_create()
artist_track = anim.nla_tracks.new()
artist_track.name = "Artist NLA"
artist_strip = artist_track.strips.new("Artist strip", 50, artist_action)
artist_strip.action_slot = artist_action.slots[0]
artist_strip.extrapolation = "NOTHING"
anim.nla_tracks.active = artist_track
artist_track.select = True
artist_strip.select = True
scene.frame_set(37, subframe=0.25)
marker = scene.timeline_markers.new("She walked.", frame=70)
manual = scene.timeline_markers.new("Artist note", frame=12)
marker.select, manual.select = True, False
sentence = dict(id="S001", text="She walked.", start_time=0.5, end_time=1.25,
                word_ids=["W001", "W002"], status="aligned")
analysis = dict(sentences=[sentence])
project_id = ui.project_id(scene.ati)
revision = analysis_revision(analysis)
ui.save_ledger(scene, {"sentence/S001/start": dict(category="sentence", source_id="S001", name=marker.name,
                                                frame=68, locked=True, token="fixture",
                                                analysis_revision=revision)})


def preserved():
    assert [(m.name, m.frame, m.select) for m in scene.timeline_markers] == [
        ("She walked.", 70, True), ("Artist note", 12, False)]
    assert ui.ledger(scene)["sentence/S001/start"]["locked"]
    assert list(anim.nla_tracks)[0] == artist_track
    assert anim.nla_tracks.active == artist_track and artist_track.select and artist_strip.select
    assert artist_track.name == "Artist NLA" and artist_strip.action == artist_action
    assert (artist_strip.frame_start, artist_strip.frame_end) == (50, 59)
    assert [tuple(key.co) for _, curve in rctrl.action_channels(artist_action)
            for key in curve.keyframe_points] == [(1.0, 0.0), (10.0, 1.0)]
    assert (scene.frame_current, scene.frame_subframe) == (37, 0.25)
    assert context.object == target


with tempfile.TemporaryDirectory(prefix="rtimeline-mocap-fixture-") as folder:
    root = Path(folder)
    source = root / "Walking.bvh"
    source.write_text(synthetic_bvh(), encoding="ascii")
    source_bytes = source.read_bytes()
    scene.ati.sidecar = str(root / "project.json")
    project = dict(schema_version=1, project_id=project_id, analysis=analysis, corrections={})
    ui.write_json(root / "project.json", project)

    provider_result = dict(disposition="search", action="walk", emotion=None, motion_terms=["walking"])
    envelope = dict(stop_reason="end_turn", content=[dict(type="text", text=json.dumps(provider_result))])
    with (patch.object(animation_intent, "build_opener") as opener,
          patch.dict(os.environ, ANTHROPIC_API_KEY="fixture")):
        opener.return_value.open.return_value = BytesIO(json.dumps(envelope).encode())
        animation_intent.interpret(sentence["text"], animation_intent.DEFAULT_MODEL, root / "motion_intent")

    library = {"walking": dict(name="Walking", kind="BVH", path=str(source), member=str(source))}
    real_retarget = mocap.retarget_record
    ui.preferences(context).claude_api_key = "fixture-preferences-key"
    with (patch.object(ui, "runtime_root", return_value=root),
          patch.object(ui, "worker_python", return_value=Path(os.environ["FIXTURE_PYTHON"])),
          patch.object(ui, "checked_analysis", side_effect=lambda settings: (ui.project_data(settings), analysis)),
          patch.object(mocap, "_library", library),
          patch.object(mocap, "retarget_record", side_effect=lambda *_: make_action("Fixture retarget"))):
        assert bpy.ops.ati.review_motion(character="Mara", rig_name=target.name, use_claude=True) == {"FINISHED"}
        request = ui.read_json(Path(ui.JOB["directory"].name) / "request.json")
        assert "fixture-preferences-key" not in json.dumps(request)
        deadline = time.monotonic() + 15
        while ui.JOB:
            assert time.monotonic() < deadline, scene.ati.status
            ui.poll_job()
            time.sleep(0.05)
        review = ui.MOTION_REVIEWS[scene.as_pointer()]
        candidate = review["candidates"][0]
        assert review["intent"]["action"] == "walk" and review["cue"]["marker"]["frame"] == 70
        assert review["cue"]["original_sentence"] == sentence["text"]
        preserved()

        place = dict(cue=review["cue"], intent=review["intent"], candidate=candidate, target=target)
        for start in (48, 52):
            overlap = dict(place["cue"], marker=dict(place["cue"]["marker"], frame=start))
            try:
                mocap.place_sentence_clip(context, None, **dict(place, cue=overlap))
            except ValueError as error:
                assert "occupies" in str(error) or "overlaps" in str(error), error
            else:
                raise AssertionError("Overlapping clip was allowed")
            assert len(anim.nla_tracks) == 1 and len(target.rctrl_layers) == 0
            preserved()

        original_new_layer = rctrl.new_layer_track

        def fail_after_layer(*args, **kwargs):
            original_new_layer(*args, **kwargs)
            raise RuntimeError("fixture injected placement failure")

        actions = set(bpy.data.actions)
        with patch.object(rctrl, "new_layer_track", side_effect=fail_after_layer):
            try:
                mocap.place_sentence_clip(context, None, **place)
            except RuntimeError as error:
                assert "injected" in str(error), error
            else:
                raise AssertionError("Injected failure did not propagate")
        assert set(bpy.data.actions) == actions and len(anim.nla_tracks) == 1 and len(target.rctrl_layers) == 0
        preserved()

        anim.action = artist_action
        try:
            mocap.place_sentence_clip(context, None, **place)
        except ValueError as error:
            assert "active Action" in str(error), error
        else:
            raise AssertionError("An active artist Action was displaced")
        assert anim.action == artist_action
        anim.action = None

        marker.frame = 71
        try:
            bpy.ops.ati.place_sentence_clip(motion_id=candidate["motion_id"])
        except RuntimeError as error:
            assert "changed" in str(error), error
        else:
            raise AssertionError("A stale reviewed marker was accepted")
        marker.frame = 70
        assert len(anim.nla_tracks) == 1

        with patch.object(mocap, "retarget_record", real_retarget):
            assert bpy.ops.ati.place_sentence_clip(motion_id=candidate["motion_id"]) == {"FINISHED"}
        strip = rctrl.layer_strip(target, target.rctrl_layers[0])
        assert (strip.frame_start, strip.frame_end) == (70, 73)
        assert strip.action.get("rctrl_kimodo_calibrated")
        assert source.read_bytes() == source_bytes
        assert not mocap.place_sentence_clip(context, None, **place)
        assert len(anim.nla_tracks) == 2 and len(target.rctrl_layers) == 1
        preserved()
print("PASS: Claude worker, candidate review, actual NLA placement, overlap guards, rollback, marker and artist preservation")
