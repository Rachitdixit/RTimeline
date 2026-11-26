"""RTimeline Blender extension."""

try:
    import bpy
except ModuleNotFoundError as error:
    if error.name != "bpy":
        raise
    bpy = None

if bpy is not None:
    import json
    from dataclasses import asdict
    from importlib import reload
    from pathlib import Path
    from zipfile import BadZipFile

    from bpy_extras.io_utils import ImportHelper
    from . import blender_ui, timeline, worker

    if (worker.ENGINE_VERSION < 2 or not hasattr(timeline, "MARKER_NAME_BYTES")
            or getattr(blender_ui, "UI_REVISION", 0) < 17):
        reload(worker)
        reload(timeline)
        reload(blender_ui)

    class ATI_OT_parse_document(bpy.types.Operator, ImportHelper):
        bl_idname = "ati.parse_document"
        bl_label = "Parse Production DOCX"
        bl_description = "Read the production document and open a review in Blender's Text Editor"
        filename_ext = ".docx"
        filter_glob: bpy.props.StringProperty(default="*.docx", options={"HIDDEN"})
        narration_only: bpy.props.BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

        def execute(self, context):
            from docx.opc.exceptions import PackageNotFoundError
            from lxml.etree import XMLSyntaxError

            from . import parser

            # Blender can retain the previous parser during an in-session upgrade.
            if not hasattr(parser, "HTML_STORYBOARD"):
                reload(parser)

            path = Path(self.filepath)
            try:
                result = parser.parse_docx(path, narration_only=self.narration_only)
            except (OSError, ValueError, BadZipFile, KeyError, PackageNotFoundError, XMLSyntaxError) as error:
                self.report({"ERROR"}, f"Could not read production document: {error}")
                return {"CANCELLED"}

            review = bpy.data.texts.new(f"ATI - {path.stem[:45]}.json")
            review.write(json.dumps(asdict(result), indent=2, ensure_ascii=False))
            review.use_fake_user = True
            settings = context.scene.ati
            if not settings.document and not any(
                    getattr(settings, category).is_property_set("enabled") for category in blender_ui.DEFAULTS):
                bpy.ops.ati.marker_categories(sentences_only=True)
            settings.docx = str(path.resolve())
            settings.document = review
            settings.has_beats = any(entry.beat_title for entry in result.storyboard)
            for category, (_, color) in blender_ui.DEFAULTS.items():
                style = getattr(settings, category)
                if not style.is_property_set("color"):
                    style.color = color
            for area in context.screen.areas if context.screen else ():
                if area.type == "TEXT_EDITOR":
                    area.spaces.active.text = review
            status = f"{len(result.storyboard)} storyboard entries. {len(result.warnings)} review warnings."
            if self.narration_only:
                status = "Narration imported. Ready to analyze audio."
            self.report({"WARNING"} if result.warnings else {"INFO"}, status)
            return {"FINISHED"}

    def register():
        bpy.utils.register_class(ATI_OT_parse_document)
        blender_ui.register()

    def unregister():
        blender_ui.unregister()
        bpy.utils.unregister_class(ATI_OT_parse_document)
