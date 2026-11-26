"""Main-thread Blender UI and project integration."""

import json
import math
import os
import subprocess
import sys
import tempfile
from collections import Counter
from importlib import import_module
from pathlib import Path
from textwrap import wrap
from uuid import UUID, uuid4

import bpy
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
                       IntProperty, PointerProperty, StringProperty)

from .timeline import (CATEGORIES, analysis_revision, apply_corrections, frame_at,
                       marker_plan, source_sentence, validate_timing)
from .script_text import script_issues, script_issue_report
from .worker import (ENGINE_VERSION, MODEL_REVISION, document_signature,
                     fingerprint, worker_python, write_json)

WORKER = Path(__file__).with_name("worker.py")
UI_REVISION = 18
JOB = None
MOTION_REVIEWS = {}
DEFAULTS = {
    "scene": ("{id} - {text}", (0.25, 0.55, 1.0)),
    "sentence": ("{text}", (0.25, 0.8, 0.45)),
    "pause": ("PAUSE - {duration:.1f}s", (1.0, 0.65, 0.2)),
    "beat": ("{id} - {text}", (0.7, 0.45, 0.9)),
}


def absolute(path):
    return Path(bpy.path.abspath(path)).resolve()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def runtime_root():
    base = Path(os.environ.get("ATI_DATA_DIR") or Path(os.environ["LOCALAPPDATA"]) / "ATI")
    version = f"py{sys.version_info.major}{sys.version_info.minor}"
    return base / version


def preferences(context):
    return context.preferences.addons[__package__].preferences


def model_root(context):
    folder = preferences(context).models
    return absolute(folder) if folder else runtime_root().parent / "models"


def project_id(settings):
    if not settings.project_id:
        settings.project_id = uuid4().hex
    elif UUID(settings.project_id).hex != settings.project_id:
        raise ValueError("This scene has an invalid ATI project ID.")
    return settings.project_id


def sidecar_target(settings):
    if bpy.data.filepath:
        blend = Path(bpy.data.filepath)
        return blend.with_suffix(".ati") / f"{project_id(settings)}.json"
    return runtime_root() / "projects" / f"{project_id(settings)}.json"


def sidecar_source(settings):
    source = absolute(settings.sidecar)
    adjacent = sidecar_target(settings)
    if adjacent.is_file() and (settings.sidecar.startswith("//") or source.parent.name == "projects"):
        return adjacent
    return source


def store_project(settings, data):
    path = sidecar_target(settings)
    write_json(path, data)
    settings.sidecar = bpy.path.relpath(str(path)) if bpy.data.filepath else str(path)


SAVE_SOURCES = {}


@persistent
def resolve_sidecars_before_save(_):
    SAVE_SOURCES.clear()
    for scene in bpy.data.scenes:
        if scene.ati.sidecar:
            SAVE_SOURCES[scene.name] = sidecar_source(scene.ati)


@persistent
def copy_sidecars_after_save(_):
    for scene in bpy.data.scenes:
        settings = scene.ati
        if not settings.sidecar:
            continue
        try:
            source = SAVE_SOURCES.get(scene.name, absolute(settings.sidecar))
            path = sidecar_target(settings)
            if source == path:
                continue
            store_project(settings, read_json(source))
        except (OSError, ValueError) as error:
            settings.status = f"Could not relocate the ATI analysis: {error}"


def current_document(settings):
    if not settings.document or not settings.docx:
        raise ValueError("Parse the production DOCX first.")
    document = json.loads(settings.document.as_string())
    if fingerprint(absolute(settings.docx)) != document["source_sha256"]:
        raise ValueError("The production DOCX changed. Parse it again before continuing.")
    return document


def project_data(settings):
    if not settings.sidecar:
        raise ValueError("Analyze the narration first.")
    try:
        result = read_json(sidecar_source(settings))
        if (not isinstance(result, dict) or result.get("schema_version") != 1
                or result.get("project_id") != settings.project_id):
            raise ValueError("The analysis file belongs to a different ATI project.")
        return result
    except FileNotFoundError as error:
        raise ValueError("The ATI analysis file is missing. Relink it in Project or analyze the narration again.") from error


def checked_analysis(settings):
    project = project_data(settings)
    result = project["analysis"]
    if result.get("engine_version") != ENGINE_VERSION:
        raise ValueError("Click Analyze Narration to update the script markers for commas and periods.")
    document = current_document(settings)
    if (result["docx_sha256"] != document["source_sha256"]
            or result.get("document_signature") != document_signature(document)
            or not settings.audio or result["audio_sha256"] != fingerprint(absolute(settings.audio))):
        raise ValueError("The input files changed. Analyze the current narration and DOCX again.")
    return project, apply_corrections(result, project["corrections"])


def request_settings(settings):
    thresholds = (settings.pause_minimum, settings.pause_major, settings.pause_long)
    if tuple(sorted(thresholds)) != thresholds:
        raise ValueError("Pause thresholds must increase from minimum to major to long.")
    return dict(zip(("minimum", "major", "long"), thresholds), confidence=settings.confidence,
                auto_excerpt=True)


def start_job(settings, command, kind, request=None):
    global JOB
    if JOB:
        raise ValueError("An ATI task is already running.")
    directory = tempfile.TemporaryDirectory(prefix="ati-")
    folder = Path(directory.name)
    log = folder / "progress.log"
    output = folder / "result.json"
    try:
        if request is not None:
            source = folder / "request.json"
            write_json(source, request)
            command.extend([str(source), str(output)])
        with log.open("wb") as stream:
            flags = subprocess.CREATE_NO_WINDOW
            if request is not None and request.get("mode") == "ARTIST":
                flags |= subprocess.BELOW_NORMAL_PRIORITY_CLASS
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                       creationflags=flags)
    except Exception:
        directory.cleanup()
        raise
    JOB = dict(process=process, directory=directory, log=log, output=output, kind=kind,
               scene=settings.id_data.name, project=project_id(settings), offset=0, cancelled=False)
    settings.status = "Starting ATI task"
    if not bpy.app.timers.is_registered(poll_job):
        bpy.app.timers.register(poll_job, first_interval=0.2)


def record_result(settings, result):
    corrections = {}
    characters = {}
    try:
        previous = project_data(settings)
        previous_result = previous["analysis"]
        if previous.get("character_revision") == analysis_revision(result):
            characters = previous.get("characters", {})
        if (previous_result["docx_sha256"], previous_result["audio_sha256"]) == (
                result["docx_sha256"], result["audio_sha256"]) and previous_result.get("excerpt") == result.get("excerpt"):
            corrections = previous["corrections"]
            if previous_result.get("engine_version") != result["engine_version"]:
                corrections = migrate_script_corrections(previous_result, result, corrections)
    except (OSError, ValueError, KeyError):
        pass
    store_project(settings, dict(schema_version=1, project_id=project_id(settings),
                                 audio=settings.audio, docx=settings.docx,
                                 analysis=result, corrections=corrections,
                                 character_revision=analysis_revision(result), characters=characters))


def migrate_script_corrections(previous, result, corrections):
    # Phrase IDs can refer to different words after a comma split.
    old = {row["id"]: tuple(row["word_ids"]) for row in previous["sentences"]}
    exact = {tuple(row["word_ids"]): row["id"] for row in result["sentences"]}
    by_word = {word: row["id"] for row in result["sentences"] for word in row["word_ids"]}
    migrated = {}
    for key, correction in corrections.items():
        if key in old:
            if old[key] in exact:
                migrated[exact[old[key]]] = correction
            continue
        if "linked_sentence_ids" in correction:
            linked = [by_word[word] for entry in correction["linked_sentence_ids"]
                      for word in old.get(entry, ()) if word in by_word]
            if not linked and "start_time" not in correction:
                continue
            correction = dict(correction, linked_sentence_ids=list(dict.fromkeys(linked)))
        migrated[key] = correction
    return migrated


def poll_job():
    global JOB
    if not JOB:
        return None
    job = JOB
    scene = bpy.data.scenes.get(job["scene"])
    settings = scene.ati if scene and hasattr(scene, "ati") and scene.ati.project_id == job["project"] else None
    exit_code = job["process"].poll()
    try:
        with job["log"].open("rb") as file:
            file.seek(job["offset"])
            lines = file.readlines()
            job["offset"] = file.tell()
        if lines and settings:
            messages = [line.decode("utf-8", errors="replace").strip() for line in lines]
            settings.diagnostics = (settings.diagnostics + "\n" + "\n".join(messages))[-12000:]
            if not job["cancelled"]:
                settings.status = next((line for line in reversed(messages) if line), settings.status)
        if exit_code is None:
            return 0.25
        if settings:
            if job["cancelled"]:
                settings.status = "ATI task cancelled"
            elif exit_code:
                if not settings.status.startswith("Error:"):
                    settings.status = "ATI task failed. Open Diagnostics for details."
            elif job["kind"] == "analyze":
                result = read_json(job["output"])
                document = current_document(settings)
                if (not settings.audio or fingerprint(absolute(settings.audio)) != result["audio_sha256"]
                        or document["source_sha256"] != result["docx_sha256"]
                        or document_signature(document) != result.get("document_signature")):
                    raise ValueError("The input files changed during analysis. Run analysis again.")
                record_result(settings, result)
                settings.status = f'Analysis ready. {len(result["warnings"])} warnings to review.'
            else:
                settings.status = "Audio analysis is ready"
    except (OSError, ValueError, KeyError, ImportError) as error:
        if settings:
            settings.status = f"ATI could not finish the task: {error}"
    job["directory"].cleanup()
    JOB = None
    return None


def cancel_job():
    if JOB and JOB["process"].poll() is None:
        JOB["cancelled"] = True
        subprocess.Popen(["taskkill.exe", "/PID", str(JOB["process"].pid), "/T", "/F"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=subprocess.CREATE_NO_WINDOW)


@persistent
def cancel_before_load(_):
    cancel_job()
    MOTION_REVIEWS.clear()


class ATI_Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    python: StringProperty(name="Python executable", subtype="FILE_PATH")
    models: StringProperty(name="Model folder", subtype="DIR_PATH")
    wheelhouse: StringProperty(name="Offline wheel folder", subtype="DIR_PATH")

    def draw(self, _context):
        self.layout.label(text="Made by rachit.blend")
        self.layout.operator("ati.report_problem", icon="HELP")
        self.layout.separator()
        self.layout.prop(self, "python")
        self.layout.prop(self, "models")
        self.layout.prop(self, "wheelhouse")


class ATI_MarkerStyle(bpy.types.PropertyGroup):
    enabled: BoolProperty(name="Enabled", default=True)
    prefix: StringProperty(name="Prefix")
    template: StringProperty(name="Naming template")
    ends: BoolProperty(name="End markers")
    color: FloatVectorProperty(name="Preview color", size=3, subtype="COLOR", min=0, max=1)


class ATI_Project(bpy.types.PropertyGroup):
    analysis_mode: EnumProperty(
        name="Analysis mode",
        items=[
            ("ARTIST", "Artist", "Use up to two inference threads and lower worker priority while you work"),
            ("FASTER", "Faster", "Use up to eight inference threads at normal priority"),
        ],
        default="ARTIST",
    )
    project_id: StringProperty()
    document: PointerProperty(type=bpy.types.Text)
    script_check_report: PointerProperty(type=bpy.types.Text)
    has_beats: BoolProperty()
    pair_index: IntProperty(name="Storyboard entry", min=1, default=1)
    docx: StringProperty(name="Production DOCX", subtype="FILE_PATH", options={"PATH_SUPPORTS_BLEND_RELATIVE"})
    audio: StringProperty(name="Narration audio", subtype="FILE_PATH", options={"PATH_SUPPORTS_BLEND_RELATIVE"})
    use_sequence_audio: BoolProperty(name="Use Sequencer placement")
    sequence_audio_name: StringProperty()
    sidecar: StringProperty(name="Analysis file", subtype="FILE_PATH", options={"PATH_SUPPORTS_BLEND_RELATIVE"})
    audio_offset: FloatProperty(name="Audio offset (s)", precision=3)
    timeline_offset: FloatProperty(name="Timeline offset (s)", precision=3)
    pause_minimum: FloatProperty(name="Minimum pause (s)", min=0.02, default=0.35)
    pause_major: FloatProperty(name="Major pause (s)", min=0.02, default=1.2)
    pause_long: FloatProperty(name="Long pause (s)", min=0.02, default=2.5)
    marker_pause: FloatProperty(name="Marker minimum pause (s)", min=0.02, default=0.35)
    script_pause: FloatProperty(name="Split script at pauses (s)", min=0.05, default=0.20, precision=2)
    confidence: FloatProperty(name="Alignment confidence threshold", min=0, max=1, default=0.3)
    include_uncertain: BoolProperty(name="Include timings needing review", default=True)
    update_existing: BoolProperty(name="Update previously generated markers", default=True)
    recreate_missing: BoolProperty(
        name="Recreate missing markers",
        description="Create replacements for missing ATI markers. Renamed markers may still be on the timeline",
    )
    status: StringProperty(options={"SKIP_SAVE"})
    diagnostics: StringProperty(options={"SKIP_SAVE"})
    show_styles: BoolProperty(name="Marker styling")
    scene: PointerProperty(type=ATI_MarkerStyle)
    sentence: PointerProperty(type=ATI_MarkerStyle)
    pause: PointerProperty(type=ATI_MarkerStyle)
    beat: PointerProperty(type=ATI_MarkerStyle)
    review_group: EnumProperty(name="Review", items=[
        ("sentences", "Sentences", ""), ("scenes", "Scenes", ""),
        ("pauses", "Pauses", ""), ("beats", "Beats", ""),
    ])
    review_index: IntProperty(name="Entry", min=1, default=1)


class ATI_OT_setup_audio(bpy.types.Operator):
    bl_idname = "ati.setup_audio"
    bl_label = "Set Up / Repair Audio"

    def invoke(self, context, _event):
        return context.window_manager.invoke_confirm(
            self, _event, title="Set up local audio analysis?",
            message="Setup installs the audio runtime and downloads a 95 MB speech model. Offline setup uses the configured local files.",
        )

    def execute(self, context):
        try:
            prefs = preferences(context)
            python = absolute(prefs.python) if prefs.python else Path(sys.prefix) / "bin" / "python.exe"
            if not python.is_file():
                raise ValueError("Blender's Python executable is unavailable. Select a Windows Python executable in ATI preferences.")
            if not prefs.wheelhouse and not bpy.app.online_access:
                raise ValueError("Enable Blender's online access for setup, or choose an offline wheel folder in ATI preferences.")
            command = [str(python), "-u", str(WORKER), "setup", str(runtime_root()), str(model_root(context))]
            if prefs.wheelhouse:
                command.extend(["--wheelhouse", str(absolute(prefs.wheelhouse))])
            start_job(context.scene.ati, command, "setup")
        except (OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_analyze_audio(bpy.types.Operator):
    bl_idname = "ati.analyze_audio"
    bl_label = "Analyze Narration"

    force: BoolProperty(name="Reanalyze", options={"SKIP_SAVE"})
    pauses_only: BoolProperty(name="Refresh pauses", options={"SKIP_SAVE"})

    def execute(self, context):
        settings = context.scene.ati
        try:
            document = current_document(settings)
            if not self.pauses_only:
                issues = script_issues(document["story"])
                if issues:
                    message = show_script_check(context, issues)
                    raise ValueError(message)
            root = runtime_root()
            python = worker_python(root)
            models = model_root(context)
            if not settings.audio:
                raise ValueError("Choose a narration file.")
            if not python.is_file() or not (root / "ready.json").is_file():
                raise ValueError("Run Set Up / Repair Audio first.")
            audio = absolute(settings.audio)
            params = request_settings(settings)
            request = dict(audio=str(audio), models=str(models), document=document, settings=params,
                           mode=settings.analysis_mode, audio_cache=str(root / "audio-cache.npz"))
            if self.pauses_only:
                previous = project_data(settings)["analysis"]
                if previous["engine_version"] != ENGINE_VERSION or previous["model_revision"] != MODEL_REVISION:
                    raise ValueError("Run full narration analysis to update results from an earlier engine version.")
                request["pause_refresh"] = previous
            elif not self.force and settings.sidecar:
                try:
                    previous = project_data(settings)["analysis"]
                    if (previous["engine_version"], previous["model_revision"], previous["docx_sha256"],
                            previous.get("document_signature"), previous["settings"],
                            previous["audio_sha256"]) == (
                            ENGINE_VERSION, MODEL_REVISION, document["source_sha256"],
                            document_signature(document), params, fingerprint(audio)):
                        settings.status = "Using the saved analysis for these inputs"
                        return {"FINISHED"}
                except (OSError, ValueError, KeyError):
                    pass
            start_job(settings, [str(python), "-u", str(WORKER), "analyze"], "analyze",
                      request)
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


def sequence_audio_path(strip):
    if strip.type != "SOUND" or not strip.sound:
        raise ValueError("Select a sound strip in the Video Sequencer.")
    if len(strip.retiming_keys):
        raise ValueError("Use a sound strip at its original speed, or render its audio to a new file.")
    return Path(bpy.path.abspath(strip.sound.filepath, library=strip.sound.library)).resolve()


def bind_sequence_audio(settings, strip, path):
    settings.audio = str(path)
    settings.sequence_audio_name = strip.name
    settings.use_sequence_audio = True


class ATI_OT_use_sequence_audio(bpy.types.Operator):
    bl_idname = "ati.use_sequence_audio"
    bl_label = "Use Selected Sequencer Audio"

    def execute(self, context):
        editor = context.scene.sequence_editor
        strip = editor.active_strip if editor else None
        try:
            if not strip or not strip.select or editor.strips.get(strip.name) != strip:
                raise ValueError("Select a sound strip on the main Video Sequencer timeline.")
            path = sequence_audio_path(strip)
            if not path.is_file():
                raise ValueError("The strip's source file is unavailable. Relink it or render it to a file.")
        except (OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        settings = context.scene.ati
        bind_sequence_audio(settings, strip, path)
        settings.status = f"Using Sequencer audio: {strip.name}"
        return {"FINISHED"}


def detect_sound_strip(scene):
    editor = scene.sequence_editor
    if not editor:
        return None
    strips = [strip for strip in editor.strips if strip.type == "SOUND"]
    active = editor.active_strip
    if active in strips and active.select:
        return active
    selected = [strip for strip in strips if strip.select]
    if len(selected) == 1:
        return selected[0]
    if not selected and scene.ati.use_sequence_audio:
        bound = editor.strips.get(scene.ati.sequence_audio_name)
        if bound in strips:
            return bound
    if len(strips) == 1:
        return strips[0]
    if strips:
        raise ValueError("Select the narration sound strip so ATI knows which audio to use.")
    return None


class ATI_OT_detect_audio_range(bpy.types.Operator):
    bl_idname = "ati.detect_audio_range"
    bl_label = "Detect Audio & Set Frame Range"
    bl_description = "Set the scene range from the narration sound strip or audio file"
    bl_options = {"UNDO"}

    def execute(self, context):
        import aud

        scene = context.scene
        settings = scene.ati
        try:
            strip = detect_sound_strip(scene)
            if strip is not None:
                path = sequence_audio_path(strip)
                if not path.is_file():
                    raise ValueError("Relink the narration sound strip to its audio file.")
                left = strip.left_handle if hasattr(strip, "left_handle") else strip.frame_final_start
                right = strip.right_handle if hasattr(strip, "right_handle") else strip.frame_final_end
                start, end = math.floor(left), math.ceil(right) - 1
            else:
                if not settings.audio or not absolute(settings.audio).is_file():
                    raise ValueError("Add a narration sound strip or select an audio file in ATI.")
                try:
                    sound = aud.Sound.file(str(absolute(settings.audio)))
                    sample_rate = sound.specs[0]
                    duration = sound.length / sample_rate if sample_rate > 0 else 0
                except Exception as error:
                    raise ValueError("Blender could not read the audio duration.") from error
                if not math.isfinite(duration) or duration <= 0:
                    raise ValueError("Blender could not read the audio duration.")
                start = scene.frame_start
                end = start + math.ceil(duration * scene.render.fps / scene.render.fps_base) - 1
            if not 0 <= start <= end <= 1048574:
                raise ValueError("The audio range falls outside Blender's supported scene frames.")
        except (OSError, ValueError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}

        if start > scene.frame_end:
            scene.frame_end = end
        scene.frame_start = start
        scene.frame_end = end
        if strip is not None:
            bind_sequence_audio(settings, strip, path)
        else:
            settings.use_sequence_audio = False
        settings.status = f"Audio range set to frames {start}–{end}"
        self.report({"INFO"}, settings.status)
        return {"FINISHED"}


class ATI_OT_cancel(bpy.types.Operator):
    bl_idname = "ati.cancel"
    bl_label = "Cancel ATI Task"

    def execute(self, context):
        cancel_job()
        context.scene.ati.status = "Cancelling ATI task"
        return {"FINISHED"}


def review_text(context, label, value, *, show_existing=True):
    text = bpy.data.texts.new(label)
    text.write(value)
    text.use_fake_user = True
    if show_existing:
        for area in context.screen.areas if context.screen else ():
            if area.type == "TEXT_EDITOR":
                area.spaces.active.text = text
    return text


def open_text_window(context, text):
    wm = context.window_manager
    if not context.area or not bpy.ops.screen.area_dupli.poll():
        return False
    existing = {window.as_pointer() for window in wm.windows}
    if bpy.ops.screen.area_dupli("INVOKE_DEFAULT") != {"FINISHED"}:
        return False
    window = next((window for window in wm.windows if window.as_pointer() not in existing), None)
    if window is None:
        return False
    area = window.screen.areas[0]
    area.type = "TEXT_EDITOR"
    area.spaces.active.text = text
    area.spaces.active.show_word_wrap = True
    return True


def show_script_check(context, issues):
    settings = context.scene.ati
    label = "ATI Script Check"
    if issues:
        count = len(issues)
        heading = f"{count} unsupported word{'s' if count != 1 else ''}"
        details = ("Spell out each word as spoken in the source DOCX, then import it again.\n"
                   "Line numbers refer to the extracted narration shown in Open Parsed Document.\n\n"
                   + script_issue_report(issues))
    else:
        heading = "No unsupported words found"
        details = "The narration passed ATI's script word check."
    contents = f"{label}\n{heading}\n\n{details}"
    text = settings.script_check_report
    if text is None:
        text = review_text(context, label, contents, show_existing=False)
        settings.script_check_report = text
    else:
        text.from_string(contents)
    if issues and not open_text_window(context, text):
        heading += f'. Open "{text.name}" in the Text Editor.'
    settings.status = heading
    return heading


class ATI_OT_check_script(bpy.types.Operator):
    bl_idname = "ati.check_script"
    bl_label = "Check Script"
    bl_description = "Check the full narration for unsupported words before analyzing audio"

    def execute(self, context):
        try:
            document = current_document(context.scene.ati)
            issues = script_issues(document["story"])
            self.report({"WARNING"} if issues else {"INFO"}, show_script_check(context, issues))
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_view_analysis(bpy.types.Operator):
    bl_idname = "ati.view_analysis"
    bl_label = "Create Timing Review Text"

    def execute(self, context):
        try:
            _, result = checked_analysis(context.scene.ati)
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        lines = ["ATI Timing Review",
                 f'{result["duration"]:.2f}s narration · {len(result["words"])} aligned words · {len(result["pauses"])} detected pauses',
                 ""]
        lines.extend(result["warnings"])
        if excerpt := result.get("excerpt"):
            lines.append(f'Matched full-script words {excerpt["first_word"]}–{excerpt["last_word"]} '
                         f'({excerpt["match_score"]:.0%} match to the speech estimate).')
        for label in ("scenes", "sentences", "pauses", "beats"):
            lines.extend(["", label.title()])
            for row in result[label]:
                timing = ("Unmatched" if row["start_time"] is None else
                          f'{row["start_time"]:.2f}s to {row["end_time"]:.2f}s')
                status = row.get("status", row.get("mapping_status", row.get("classification", "")))
                confidence = row.get("confidence", row.get("mapping_confidence"))
                score = f"  Confidence {confidence:.0%}" if confidence is not None else ""
                lines.append(f'{row["id"]}  {timing}  {status}{score}  {row.get("text", row.get("narration", ""))}')
        lines.extend(["", "Possible script and narration differences"])
        for mismatch in result["mismatches"]:
            lines.append(f'{mismatch["kind"]}: {", ".join(mismatch["script_word_ids"])} | {mismatch["estimated_speech"]}')
        text = review_text(context, "ATI Timing Review", "\n".join(lines))
        self.report({"INFO"}, f'Open "{text.name}" in the Text Editor.')
        return {"FINISHED"}


class ATI_OT_view_document(bpy.types.Operator):
    bl_idname = "ati.view_document"
    bl_label = "Open Parsed Document"
    bl_description = "Open the parsed document in a separate Blender window"

    def execute(self, context):
        try:
            document = current_document(context.scene.ati)
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        lines = [document["title"] or "Production document", ""]
        if document["voice"]:
            lines.append(f'Voice: {document["voice"]}')
        lines.extend(["", "Story", document["story"], "", "Storyboard"])
        for row in document["storyboard"]:
            status = "Needs review" if row["pairing_status"] != "paired" else "Paired"
            lines.extend(["", f'{row["id"]} · {status} · {", ".join(row["source_paragraphs"])}',
                          f'Narration: {row["narration"]}', f'Visual: {row["visual_description"]}'])
        lines.extend(["", "Review warnings", *document["warnings"], "", "References", *document["references"]])
        text = review_text(context, "ATI Document Review", "\n".join(lines), show_existing=False)
        if not open_text_window(context, text):
            self.report({"ERROR"}, f'Blender could not open a separate window. Open "{text.name}" in the Text Editor.')
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_correct_pair(bpy.types.Operator):
    bl_idname = "ati.correct_pair"
    bl_label = "Correct Storyboard Pair"

    entry: StringProperty()
    narration: StringProperty(name="Narration")
    visual: StringProperty(name="Visual description")

    def invoke(self, context, _event):
        settings = context.scene.ati
        try:
            row = current_document(settings)["storyboard"][settings.pair_index - 1]
        except (OSError, ValueError, KeyError, IndexError) as error:
            self.report({"ERROR"}, f"Choose a valid storyboard entry. {error}")
            return {"CANCELLED"}
        self.entry = row["id"]
        self.narration = row["narration"]
        self.visual = row["visual_description"]
        return context.window_manager.invoke_props_dialog(self, width=650)

    def draw(self, _context):
        self.layout.label(text=self.entry)
        self.layout.prop(self, "narration")
        self.layout.prop(self, "visual")

    def execute(self, context):
        settings = context.scene.ati
        try:
            document = current_document(settings)
            row = next((item for item in document["storyboard"] if item["id"] == self.entry), None)
            narration, visual = self.narration.strip(), self.visual.strip()
            if row is None or not narration or not visual:
                raise ValueError("Choose an entry and provide both narration and a visual description.")
            row.update(narration=narration, visual_description=visual, pairing_status="paired",
                       pairing_manually_confirmed=True)
            location = row["source_paragraphs"][0]
            remaining = any(item["source_paragraphs"][0] == location and item["pairing_status"] != "paired"
                            for item in document["storyboard"])
            if not remaining:
                warning = f"{location}: review the narration and visual pairing."
                document["warnings"] = [item for item in document["warnings"] if item != warning]
            settings.document.from_string(json.dumps(document, indent=2, ensure_ascii=False))
            settings.status = "Storyboard pair corrected. Analyze the narration to update the mapping."
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_correct_timing(bpy.types.Operator):
    bl_idname = "ati.correct_timing"
    bl_label = "Correct Selected Entry"

    entry: StringProperty(name="Entry ID")
    start: FloatProperty(name="Start (s)", precision=3)
    end: FloatProperty(name="End (s)", precision=3)
    sentence_ids: StringProperty(name="Linked sentence IDs")
    override: BoolProperty(name="Set timing manually", default=True)
    reset: BoolProperty(name="Reset to analyzed values")

    def invoke(self, context, _event):
        settings = context.scene.ati
        try:
            _, result = checked_analysis(settings)
            row = result[settings.review_group][settings.review_index - 1]
            self.entry = row["id"]
            self.start = row["start_time"] or 0
            self.end = row["end_time"] or self.start
            self.sentence_ids = ", ".join(row.get("linked_sentence_ids") or row.get("suggested_sentence_ids", []))
            self.override = settings.review_group not in {"scenes", "beats"}
            self.reset = False
        except (OSError, ValueError, IndexError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.label(text=self.entry)
        layout.prop(self, "reset")
        if not self.reset:
            if context.scene.ati.review_group in {"scenes", "beats"}:
                layout.prop(self, "sentence_ids")
                layout.prop(self, "override")
            if self.override:
                layout.prop(self, "start")
                layout.prop(self, "end")

    def execute(self, context):
        settings = context.scene.ati
        try:
            project, result = checked_analysis(settings)
            if not any(row["id"] == self.entry for row in result[settings.review_group]):
                raise ValueError("Select a valid analysis entry.")
            corrections = project["corrections"]
            if self.reset:
                corrections.pop(self.entry, None)
            else:
                correction = {}
                if settings.review_group in {"scenes", "beats"}:
                    ids = list(dict.fromkeys(part.strip().upper() for part in self.sentence_ids.split(",") if part.strip()))
                    valid = {row["id"] for row in result["sentences"]}
                    if (not ids and not self.override) or any(key not in valid for key in ids):
                        raise ValueError("Enter valid comma-separated sentence IDs, or set timing manually.")
                    correction.update(linked_sentence_ids=ids, mapping_status="manually_corrected")
                if self.override or settings.review_group in {"sentences", "pauses"}:
                    validate_timing(self.start, self.end, result["duration"])
                    correction.update(start_time=self.start, end_time=self.end)
                corrections[self.entry] = correction
            # Keep the original analyzed records so resetting a correction restores them.
            project_data_before_correction = project_data(settings)
            project_data_before_correction["corrections"] = corrections
            store_project(settings, project_data_before_correction)
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


def style_options(settings):
    options = {}
    for category, (template, color) in DEFAULTS.items():
        style = getattr(settings, category)
        options[category] = dict(enabled=style.enabled, template=style.template or template,
                                 color=tuple(style.color) if style.is_property_set("color") else color,
                                 prefix=style.prefix, ends=style.ends)
    return options


def ledger(scene):
    return json.loads(scene.get("ati_markers", "{}"))


def save_ledger(scene, value):
    scene["ati_markers"] = json.dumps(value, ensure_ascii=False)


def marker_matches(scene, record):
    suffix = f' [ATI:{record["token"]}]'
    if record["name"].endswith(suffix):
        return [marker for marker in scene.timeline_markers if marker.name.endswith(suffix)]
    same_name = [marker for marker in scene.timeline_markers if marker.name == record["name"]]
    exact = [marker for marker in same_name if marker.frame == record["frame"]]
    return exact or same_name


def marker_edited(marker, record):
    return marker.name != record["name"] or marker.frame != record["frame"] or marker.camera is not None


def current_plan(scene):
    settings = scene.ati
    project, result = checked_analysis(settings)
    revision = analysis_revision(project["analysis"])
    options = style_options(settings)
    characters = project.get("characters", {}) if project.get("character_revision") == revision else {}
    options["sentence"]["characters"] = {key: value["name"] for key, value in characters.items()}
    if not any(option["enabled"] for option in options.values()):
        raise ValueError("Select at least one marker category.")

    origin = scene.frame_start
    offset = settings.audio_offset
    strip = None
    if settings.use_sequence_audio:
        editor = scene.sequence_editor
        strip = editor.strips.get(settings.sequence_audio_name) if editor else None
        if strip is None or sequence_audio_path(strip) != absolute(settings.audio):
            raise ValueError("Select the narration strip again, or turn off Sequencer placement.")
        origin = round(strip.frame_start) - strip.animation_offset_start
        offset += strip.sound_offset

    def to_frame(time):
        return frame_at(time, origin, scene.render.fps, scene.render.fps_base, offset, settings.timeline_offset)

    plan = marker_plan(result, options, project_id(settings), to_frame, settings.marker_pause,
                       settings.include_uncertain, settings.script_pause, revision)
    if strip is not None:
        plan = [row for row in plan if strip.frame_final_start <= row["frame"] < strip.frame_final_end]
    if not plan:
        raise ValueError("No reviewed timings match these marker settings.")
    records = ledger(scene)
    planned_keys = {row["id"] for row in plan}
    protected = set()
    for key, record in records.items():
        if record.get("category") != "sentence":
            continue
        base = record["source_id"].partition("/")[0]
        if base not in characters:
            continue
        matches = marker_matches(scene, record)
        if (key not in planned_keys or not settings.update_existing or record.get("locked") or len(matches) != 1
                or sum(marker.name == record["name"] for marker in scene.timeline_markers) > 1
                or marker_edited(matches[0], record)):
            protected.add(base)
    counts = Counter((row["name"], row["frame"]) for row in plan)
    occupied = {(marker.name, marker.frame) for marker in scene.timeline_markers}
    actions = []
    for row in plan:
        previous = records.get(row["id"])
        markers = marker_matches(scene, previous) if previous else []
        marker = markers[0] if len(markers) == 1 else None
        action = "Create"
        if previous is not None:
            if len(markers) > 1:
                action = "Ambiguous match"
            elif marker is None:
                if previous.get("locked"):
                    action = "Missing (locked)"
                else:
                    action = "Create" if settings.recreate_missing else "Missing (recreation off)"
            elif previous.get("locked"):
                action = "Locked"
            elif marker_edited(marker, previous):
                action = "Manually adjusted"
            elif not settings.update_existing:
                action = "Retain"
            else:
                action = "Update"
        target = (row["name"], row["frame"])
        if action in {"Create", "Update"} and (counts[target] > 1 or
                target in occupied and (marker is None or target != (marker.name, marker.frame))):
            action = "Conflict"
        if action in {"Create", "Update"} and row.get("sentence_id") in protected:
            action = "Protected sentence layout"
        actions.append((row, action, marker))
    return actions


def preview_snapshot(actions):
    return json.dumps([
        dict(row=row, action=action, current=[marker.name, marker.frame] if marker else None)
        for row, action, marker in actions
    ], ensure_ascii=False)


def selected_sentence_cue(scene):
    selected = [marker for marker in scene.timeline_markers if marker.select]
    if len(selected) != 1:
        raise ValueError("Select exactly one generated sentence start marker.")
    marker = selected[0]
    records = []
    for key, record in ledger(scene).items():
        if record.get("category") != "sentence":
            continue
        if key != f'sentence/{record["source_id"]}/start' or "/" in record["source_id"]:
            continue
        matches = marker_matches(scene, record)
        if marker in matches:
            if len(matches) != 1 or sum(item.name == marker.name for item in scene.timeline_markers) != 1:
                raise ValueError("This marker has an ambiguous ledger match.")
            records.append((key, record))
    if len(records) != 1:
        raise ValueError("Select a uniquely matched primary sentence start marker.")
    key, record = records[0]
    project, analysis = checked_analysis(scene.ati)
    revision = analysis_revision(project["analysis"])
    if record.get("analysis_revision") != revision:
        raise ValueError("Preview and regenerate this marker against the current analysis before using it.")
    sentence = source_sentence(analysis, record["source_id"])
    start, end = sentence["start_time"], sentence["end_time"]
    if (sentence.get("status") == "needs_review" or start is None or end is None
            or not math.isfinite(start) or not math.isfinite(end) or end < start):
        raise ValueError("Review the sentence timing before looking up motions.")
    characters = project.get("characters", {}) if project.get("character_revision") == revision else {}
    character = characters.get(sentence["id"], {})
    return project, dict(schema_version=1, project_id=project["project_id"], analysis_revision=revision,
                         sentence_id=sentence["id"], character_id=character.get("id"),
                         original_sentence=sentence["text"], start_seconds=start, end_seconds=end,
                         marker=dict(id=key, token=record["token"], boundary="start", frame=marker.frame,
                                     generated_frame=record["frame"], ownership="ledger_match",
                                     locked=bool(record.get("locked"))))


def motion_bridge(context):
    package = next((addon.module for addon in context.preferences.addons
                    if addon.module.rsplit(".", 1)[-1] == "rctrl"), None)
    module = import_module(f"{package}.mocap") if package else None
    if module is None or not hasattr(module, "place_sentence_clip"):
        raise ValueError("Enable the matching RCTRL integration branch and load its motion library.")
    return module


def review_target(scene, rig):
    if rig is None:
        return None
    name, pointer = rig
    target = scene.objects.get(name)
    if target is None or target.as_pointer() != pointer:
        raise ValueError("The reviewed rig changed. Review candidates again.")
    return target


def publish_motion_review(context, cue, intent, target):
    scene = context.scene
    result = motion_bridge(context).rank_motion_candidates(context, cue=cue, intent=intent, target=target)
    rig = (target.name, target.as_pointer()) if target else None
    MOTION_REVIEWS[scene.as_pointer()] = dict(cue=cue, intent=intent, rig=rig, candidates=result["candidates"])
    if result["candidates"]:
        scene.ati.status = f'{len(result["candidates"])} motion candidates ready for review.'
    else:
        scene.ati.status = f'Motion review: {result["status"].replace("_", " ")}.'
    if context.screen:
        for area in context.screen.areas:
            area.tag_redraw()


class ATI_OT_review_motion(bpy.types.Operator):
    bl_idname = "ati.review_motion"
    bl_label = "Review Sentence Motions"
    bl_description = "Assign a character or search the loaded RCTRL library for the selected sentence"

    character: StringProperty(name="Character", maxlen=32, options={"SKIP_SAVE"})
    terms: StringProperty(name="Motion Terms", description="Separate search terms with commas",
                          maxlen=240, options={"SKIP_SAVE"})
    emotion: StringProperty(name="Emotion", maxlen=40, options={"SKIP_SAVE"})
    rig_name: StringProperty(name="Rig", options={"SKIP_SAVE"})
    assign_only: BoolProperty(name="Save Character Only", default=False, options={"SKIP_SAVE"})

    def invoke(self, context, event):
        try:
            project, cue = selected_sentence_cue(context.scene)
            self.character = project.get("characters", {}).get(cue["sentence_id"], {}).get("name", "")
        except (ValueError, OSError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "character")
        layout.prop(self, "assign_only")
        if not self.assign_only:
            layout.prop(self, "terms")
            layout.prop(self, "emotion")
            layout.prop_search(self, "rig_name", context.scene, "objects")

    def execute(self, context):
        try:
            project, cue = selected_sentence_cue(context.scene)
            character = self.character.strip()
            if (not character or "|" in character or any(not ch.isprintable() for ch in character)
                    or len(character.encode("utf-8")) > 32):
                raise ValueError("Use a character name of up to 32 UTF-8 bytes without a pipe.")
            revision = cue["analysis_revision"]
            characters = project.get("characters", {}) if project.get("character_revision") == revision else {}
            known = next((row for row in characters.values() if row["name"].casefold() == character.casefold()), None)
            assignment = known or dict(id=uuid4().hex, name=character)
            cue["character_id"] = assignment["id"]
            scene = context.scene
            target = None
            if not self.assign_only:
                terms = [term.strip() for term in self.terms.split(",") if term.strip()]
                if not terms:
                    raise ValueError("Enter motion terms or choose Save Character Only.")
                motion_bridge(context)
                target = scene.objects.get(self.rig_name) if self.rig_name else None
                if self.rig_name and (target is None or target.type != "ARMATURE"):
                    raise ValueError("Choose an armature in this scene.")
                intent = dict(schema_version=1, disposition="search", action=None, motion_terms=terms,
                              emotion=self.emotion.strip().casefold() or None)
            project.update(character_revision=revision, characters={**characters, cue["sentence_id"]: assignment})
            store_project(scene.ati, project)
            MOTION_REVIEWS.pop(scene.as_pointer(), None)
            if self.assign_only:
                self.report({"INFO"}, "Character saved. Preview markers to review the label.")
            else:
                publish_motion_review(context, cue, intent, target)
        except (ValueError, OSError, KeyError, ImportError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_place_sentence_clip(bpy.types.Operator):
    bl_idname = "ati.place_sentence_clip"
    bl_label = "Place Reviewed Motion"
    bl_options = {"UNDO"}

    motion_id: StringProperty(options={"SKIP_SAVE"})

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        try:
            scene = context.scene
            review = MOTION_REVIEWS.get(scene.as_pointer())
            if not review:
                raise ValueError("Review motion candidates for the selected sentence first.")
            _, cue = selected_sentence_cue(scene)
            if cue != review["cue"]:
                raise ValueError("The selected sentence or marker changed. Review candidates again.")
            target = review_target(scene, review["rig"])
            candidate = next((row for row in review["candidates"] if row["motion_id"] == self.motion_id), None)
            if not target or not candidate:
                raise ValueError("Review the motion with a target rig before placing it.")
            placed = motion_bridge(context).place_sentence_clip(
                context, self, cue=cue, intent=review["intent"], candidate=candidate, target=target)
            self.report({"INFO"}, f'Motion placed at frame {cue["marker"]["frame"]}.' if placed
                        else "This motion is already placed at the selected sentence.")
            return {"FINISHED"} if placed else {"CANCELLED"}
        except (ValueError, OSError, RuntimeError, KeyError, ImportError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}


class ATI_OT_marker_categories(bpy.types.Operator):
    bl_idname = "ati.marker_categories"
    bl_label = "Set Marker Categories"

    enabled: BoolProperty()
    sentences_only: BoolProperty()

    def execute(self, context):
        for category in CATEGORIES:
            getattr(context.scene.ati, category).enabled = category == "sentence" if self.sentences_only else self.enabled
        if self.sentences_only:
            context.scene.ati.include_uncertain = True
            context.scene.ati.sentence.ends = False
        return {"FINISHED"}


class ATI_OT_preview_markers(bpy.types.Operator):
    bl_idname = "ati.preview_markers"
    bl_label = "Preview Markers"

    def execute(self, context):
        try:
            actions = current_plan(context.scene)
            context.scene["ati_preview"] = preview_snapshot(actions)
            lines = ["Action | Category | Frame | Marker name", ""]
            for row, action, marker in actions:
                retained = marker is not None and action not in {"Create", "Update"}
                frame = marker.frame if retained else row["frame"]
                name = marker.name if retained else row["name"]
                lines.append(f'{action} | {row["category"]} | {frame} | {name}')
                if not retained and name != row["caption"]:
                    lines.append(f'    Full caption: {row["caption"]}')
            text = review_text(context, "ATI Marker Preview", "\n".join(lines))
            context.scene.ati.status = f'Preview ready. Open "{text.name}" in the Text Editor.'
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class ATI_OT_generate_markers(bpy.types.Operator):
    bl_idname = "ati.generate_markers"
    bl_label = "Generate Previewed Markers"
    bl_options = {"UNDO"}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Apply the ATI marker preview?",
            message="Create or update previewed ATI markers. Adjusted and locked markers are preserved.",
        )

    def execute(self, context):
        scene = context.scene
        try:
            actions = current_plan(scene)
            if scene.get("ati_preview") != preview_snapshot(actions):
                raise ValueError("The marker plan changed. Preview it again before generating.")
            records = ledger(scene)
        except (OSError, ValueError, KeyError) as error:
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}
        created, updated = 0, 0
        for row, action, marker in actions:
            if action == "Create":
                marker = scene.timeline_markers.new(row["name"], frame=row["frame"])
                created += 1
            elif action == "Update":
                marker.name = row["name"]
                marker.frame = row["frame"]
                updated += 1
            else:
                if action == "Manually adjusted":
                    records[row["id"]]["status"] = "manually_adjusted"
                continue
            records[row["id"]] = dict(row, name=marker.name, frame=marker.frame, status="generated")
        save_ledger(scene, records)
        del scene["ati_preview"]
        self.report({"INFO"}, f"Created {created} ATI markers and updated {updated}.")
        return {"FINISHED"}


class ATI_OT_remove_markers(bpy.types.Operator):
    bl_idname = "ati.remove_markers"
    bl_label = "Remove Generated ATI Markers"
    bl_options = {"UNDO"}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Remove generated ATI markers?",
            message="Adjusted, locked, and unrelated markers are preserved.",
        )

    def execute(self, context):
        scene = context.scene
        records = ledger(scene)
        removed = 0
        for key, record in list(records.items()):
            markers = marker_matches(scene, record)
            if len(markers) == 1 and not record.get("locked") and not marker_edited(markers[0], record):
                scene.timeline_markers.remove(markers[0])
                del records[key]
                removed += 1
        save_ledger(scene, records)
        self.report({"INFO"}, f"Removed {removed} ATI markers.")
        return {"FINISHED"}


class ATI_OT_remove_duplicate_markers(bpy.types.Operator):
    bl_idname = "ati.remove_duplicate_markers"
    bl_label = "Remove Duplicate Markers"
    bl_description = "Keep one marker for each matching name, frame, and camera assignment in this scene"
    bl_options = {"UNDO"}

    def execute(self, context):
        scene = context.scene
        markers = scene.timeline_markers
        kept = {}
        removed = 0
        for marker in list(markers):
            key = (marker.name, marker.frame, marker.camera)
            original = kept.get(key)
            if original is None:
                kept[key] = marker
                continue
            original.select = original.select or marker.select
            markers.remove(marker)
            removed += 1
        if removed and "ati_preview" in scene:
            del scene["ati_preview"]
        self.report({"INFO"}, f"Removed {removed} duplicate marker(s).")
        return {"FINISHED"} if removed else {"CANCELLED"}


class ATI_OT_remove_all_markers(bpy.types.Operator):
    bl_idname = "ati.remove_all_markers"
    bl_label = "Remove All Timeline Markers"
    bl_description = "Clear every marker and ATI marker record in the current scene"
    bl_options = {"UNDO"}

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(
            self, event, title="Remove all timeline markers in this scene?",
            message="This clears every marker, including adjusted, locked, and hand-placed markers.",
            confirm_text="Remove All",
        )

    def execute(self, context):
        scene = context.scene
        count = len(scene.timeline_markers)
        scene.timeline_markers.clear()
        for key in ("ati_markers", "ati_preview"):
            if key in scene:
                del scene[key]
        self.report({"INFO"}, f"Removed {count} timeline markers from {scene.name}.")
        return {"FINISHED"}


class ATI_OT_lock_markers(bpy.types.Operator):
    bl_idname = "ati.lock_markers"
    bl_label = "Lock or Unlock Selected ATI Markers"
    bl_options = {"UNDO"}

    locked: BoolProperty(default=True)

    def execute(self, context):
        scene = context.scene
        records = ledger(scene)
        changed = 0
        for record in records.values():
            markers = marker_matches(scene, record)
            if len(markers) == 1 and markers[0].select:
                record["locked"] = self.locked
                record["status"] = ("manually_locked" if self.locked else
                                    "manually_adjusted" if marker_edited(markers[0], record) else "generated")
                changed += 1
        save_ledger(scene, records)
        self.report({"INFO"}, f"Updated lock state for {changed} ATI markers.")
        return {"FINISHED"}


def workflow_steps(context):
    settings = context.scene.ati
    return (
        ("Add Audio", bool(settings.audio)),
        ("Add Script", bool(settings.document)),
        ("Analyze", bool(settings.sidecar)),
        ("Create Markers", context.scene.get("ati_markers", "{}") not in ("", "{}")),
    )


def step_header(panel, context, number):
    name, done = workflow_steps(context)[number - 1]
    panel.layout.label(text=f"{number}. {name}", icon="CHECKMARK" if done else "RADIOBUT_OFF")


class ATI_PT_document(bpy.types.Panel):
    bl_label = "RTimeline"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "RTimeline"

    def draw(self, context):
        settings = context.scene.ati
        layout = self.layout
        steps = workflow_steps(context)
        pending = next((index for index, (_, done) in enumerate(steps) if not done), None)
        box = layout.box()
        if JOB:
            box.label(text="Working... please wait", icon="SORTTIME")
        elif pending is None:
            box.label(text="All done! Markers are on the timeline.", icon="CHECKMARK")
        else:
            box.label(text=f"Next: Step {pending + 1} - {steps[pending][0]}", icon="FORWARD")
        if settings.status:
            width = max(18, int(context.region.width / (8 * context.preferences.system.ui_scale)))
            icon = "ERROR" if settings.status.startswith(("Error", "ATI task failed")) else "INFO"
            for index, line in enumerate(wrap(settings.status, width=width)):
                box.label(text=line, icon=icon if index == 0 else "BLANK1")


class ATI_WorkflowPanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "RTimeline"
    bl_parent_id = "ATI_PT_document"


class ATI_PT_inputs(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = ""
    bl_order = 0

    def draw_header(self, context):
        step_header(self, context, 1)

    def draw(self, context):
        scene = context.scene
        settings = scene.ati
        layout = self.layout
        layout.use_property_split = False
        layout.label(text="Pick the narration audio file:")
        layout.prop(settings, "audio", text="")
        row = layout.row()
        row.scale_y = 1.25
        row.operator("ati.detect_audio_range", text="Detect Audio & Set Range", icon="SOUND")
        if settings.use_sequence_audio and settings.sequence_audio_name:
            layout.label(text=settings.sequence_audio_name, icon="SEQUENCE")

        header, body = layout.panel("ATI_input_settings", default_closed=True)
        header.label(text="More Options")
        if body is not None:
            body.operator("ati.use_sequence_audio", text="Use Selected Sound Strip")
            if settings.sequence_audio_name:
                body.prop(settings, "use_sequence_audio")
            row = body.row(align=True)
            row.prop(scene, "frame_start", text="Start")
            row.prop(scene, "frame_end", text="End")
            body.prop(settings, "audio_offset")
            body.prop(settings, "timeline_offset")
            body.prop(settings, "sidecar")


class ATI_PT_script(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = ""
    bl_order = 1

    def draw_header(self, context):
        step_header(self, context, 2)

    def draw(self, context):
        settings = context.scene.ati
        layout = self.layout
        layout.label(text="Import your script (.docx):")
        row = layout.row()
        row.scale_y = 1.25
        row.operator("ati.parse_document", text="Import Production DOCX", icon="IMPORT").filepath = (
            bpy.path.abspath(settings.docx) if settings.docx else ""
        )
        layout.operator("ati.parse_document", text="Narration-Only DOCX").narration_only = True
        if settings.document:
            row = layout.row(align=True)
            row.operator("ati.view_document", text="View", icon="TEXT")
            row.operator("ati.check_script", text="Check", icon="CHECKMARK")

        header, body = layout.panel("ATI_script_settings", default_closed=True)
        header.label(text="More Options")
        if body is not None:
            body.prop(settings, "docx")


class ATI_PT_analysis(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = ""
    bl_order = 2

    def draw_header(self, context):
        step_header(self, context, 3)

    def draw(self, context):
        settings = context.scene.ati
        layout = self.layout
        if JOB:
            layout.operator("ati.cancel", icon="CANCEL")
        else:
            ready = (runtime_root() / "ready.json").is_file()
            if ready:
                action = layout.row()
                action.enabled = bool(settings.audio and settings.document)
                action.scale_y = 1.5
                action.operator("ati.analyze_audio", text="Analyze Narration", icon="PLAY")
                if not action.enabled:
                    layout.label(text="Finish Step 1 and Step 2 first.", icon="INFO")
            else:
                layout.label(text="One-time setup (downloads speech model):", icon="INFO")
                row = layout.row()
                row.scale_y = 1.5
                row.operator("ati.setup_audio", text="Set Up Audio Analysis", icon="PREFERENCES")

        header, body = layout.panel("ATI_analysis_settings", default_closed=True)
        header.label(text="More Options")
        if body is not None:
            options = body.column()
            options.enabled = JOB is None
            options.row(align=True).prop(settings, "analysis_mode", expand=True)
            options.operator("ati.setup_audio")
            if settings.sidecar:
                options.operator("ati.analyze_audio", text="Reanalyze").force = True
                options.operator("ati.analyze_audio", text="Refresh Pauses").pauses_only = True
            for prop in ("pause_minimum", "pause_major", "pause_long", "confidence"):
                options.prop(settings, prop)
            if settings.diagnostics:
                body.label(text="Diagnostics:")
                for line in settings.diagnostics.splitlines()[-8:]:
                    body.label(text=line[:100])


class ATI_PT_markers(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = ""
    bl_order = 3

    def draw_header(self, context):
        step_header(self, context, 4)

    def draw(self, context):
        scene = context.scene
        settings = scene.ati
        layout = self.layout
        layout.label(text="Choose which markers to add:")
        categories = layout.grid_flow(columns=2, align=True)
        for category in CATEGORIES:
            row = categories.row()
            row.enabled = category != "beat" or settings.has_beats
            row.prop(getattr(settings, category), "enabled", text=category.title())
        row = layout.row(align=True)
        row.operator("ati.marker_categories", text="All").enabled = True
        row.operator("ati.marker_categories", text="None").enabled = False
        row.operator("ati.marker_categories", text="Sentences Only").sentences_only = True

        actions = layout.column(align=True)
        actions.enabled = bool(settings.sidecar) and JOB is None and any(
            getattr(settings, key).enabled for key in CATEGORIES if key != "beat" or settings.has_beats
        )
        actions.operator("ati.preview_markers", text="Preview", icon="PREVIEW_RANGE")
        generate = actions.row()
        generate.enabled = bool(scene.get("ati_preview"))
        generate.scale_y = 1.5
        generate.operator("ati.generate_markers", text="Add Markers to Timeline", icon="MARKER_HLT")
        if not settings.sidecar:
            layout.label(text="Finish Step 3 first.", icon="INFO")

        header, body = layout.panel("ATI_motion_review", default_closed=True)
        header.label(text="Character Motion (optional)")
        if body is not None:
            body.operator("ati.review_motion")
            review = MOTION_REVIEWS.get(scene.as_pointer())
            if review and review["candidates"]:
                candidates = body.box()
                cue = review["cue"]
                candidates.label(text=f'{cue["sentence_id"]} · Frame {cue["marker"]["frame"]}')
                candidates.label(text=cue["original_sentence"][:90])
                if review["rig"]:
                    candidates.label(text=review["rig"][0], icon="ARMATURE_DATA")
                for candidate in review["candidates"]:
                    row = candidates.row()
                    row.label(text=candidate["name"])
                    action = row.row()
                    action.enabled = candidate["rig_compatibility"]["status"] == "conditional"
                    action.operator("ati.place_sentence_clip", text="Place").motion_id = candidate["motion_id"]

        header, body = layout.panel("ATI_marker_settings", default_closed=True)
        header.label(text="More Options")
        if body is not None:
            if settings.pause.enabled:
                body.prop(settings, "marker_pause")
            if settings.sentence.enabled:
                body.prop(settings, "script_pause")
            for prop in ("include_uncertain", "update_existing", "recreate_missing"):
                body.prop(settings, prop)
            body.prop(settings, "show_styles")
            if settings.show_styles:
                for category, (template, _) in DEFAULTS.items():
                    style = getattr(settings, category)
                    box = body.box()
                    box.label(text=category.title())
                    box.prop(style, "prefix")
                    box.prop(style, "template", placeholder=template)
                    box.prop(style, "color")
                    if category in {"scene", "sentence"}:
                        box.prop(style, "ends")

        header, body = layout.panel("ATI_marker_management", default_closed=True)
        header.label(text="Edit / Remove Markers")
        if body is not None:
            row = body.row(align=True)
            row.operator("ati.lock_markers", text="Lock Selected").locked = True
            row.operator("ati.lock_markers", text="Unlock Selected").locked = False
            body.operator("ati.remove_markers")
            body.operator("ati.remove_duplicate_markers")
            body.operator("ati.remove_all_markers", icon="TRASH")


class ATI_PT_review(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = "Optional: Fix Timing"
    bl_order = 4
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        settings = context.scene.ati
        layout = self.layout
        layout.label(text="Use if a marker lands in the wrong place.")
        timing = layout.column()
        timing.enabled = bool(settings.sidecar) and JOB is None
        timing.operator("ati.view_analysis", text="Create Timing Review", icon="TEXT")
        row = timing.row(align=True)
        row.prop(settings, "review_group", text="")
        row.prop(settings, "review_index")
        timing.operator("ati.correct_timing")
        if settings.document:
            layout.separator()
            layout.prop(settings, "pair_index")
            layout.operator("ati.correct_pair")


REPORT_EMAIL = "devrachitdixit7@gmail.com"


def addon_version():
    try:
        import tomllib
        with open(Path(__file__).with_name("blender_manifest.toml"), "rb") as file:
            return tomllib.load(file).get("version", "")
    except (OSError, ValueError):
        return ""


class ATI_OT_report_problem(bpy.types.Operator):
    bl_idname = "ati.report_problem"
    bl_label = "Report a Problem"
    bl_description = "Open Gmail with a ready message to rachit.blend"

    def execute(self, context):
        from urllib.parse import urlencode
        status = context.scene.ati.status or "-"
        body = (f"Hi Rachit,\n\nWhat went wrong:\n\n\nSteps to reproduce:\n\n\n"
                f"---\nRTimeline {addon_version()} | Blender {bpy.app.version_string} | "
                f"{sys.platform}\nLast status: {status}\n")
        query = urlencode(dict(view="cm", fs="1", to=REPORT_EMAIL,
                               su=f"RTimeline {addon_version()} - Problem report", body=body))
        bpy.ops.wm.url_open(url=f"https://mail.google.com/mail/?{query}")
        return {"FINISHED"}


class ATI_PT_credits(ATI_WorkflowPanel, bpy.types.Panel):
    bl_label = ""
    bl_order = 99
    bl_options = {"HIDE_HEADER"}

    def draw(self, _context):
        col = self.layout.column(align=True)
        col.operator("ati.report_problem", icon="HELP")
        row = col.row()
        row.alignment = "CENTER"
        row.enabled = False
        row.label(text="Made by rachit.blend")


CLASSES = (
    ATI_Preferences, ATI_MarkerStyle, ATI_Project, ATI_OT_setup_audio, ATI_OT_analyze_audio,
    ATI_OT_use_sequence_audio, ATI_OT_detect_audio_range,
    ATI_OT_cancel, ATI_OT_check_script, ATI_OT_view_analysis, ATI_OT_view_document, ATI_OT_correct_pair,
    ATI_OT_correct_timing, ATI_OT_marker_categories,
    ATI_OT_preview_markers, ATI_OT_generate_markers, ATI_OT_remove_markers,
    ATI_OT_remove_duplicate_markers, ATI_OT_remove_all_markers,
    ATI_OT_lock_markers, ATI_OT_review_motion, ATI_OT_place_sentence_clip,
    ATI_PT_document, ATI_PT_inputs, ATI_PT_script, ATI_PT_analysis, ATI_PT_markers,
    ATI_PT_review, ATI_OT_report_problem, ATI_PT_credits,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.ati = PointerProperty(type=ATI_Project)
    bpy.app.handlers.save_pre.append(resolve_sidecars_before_save)
    bpy.app.handlers.save_post.append(copy_sidecars_after_save)
    bpy.app.handlers.load_pre.append(cancel_before_load)


def unregister():
    cancel_job()
    MOTION_REVIEWS.clear()
    bpy.app.handlers.load_pre.remove(cancel_before_load)
    bpy.app.handlers.save_post.remove(copy_sidecars_after_save)
    bpy.app.handlers.save_pre.remove(resolve_sidecars_before_save)
    del bpy.types.Scene.ati
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
