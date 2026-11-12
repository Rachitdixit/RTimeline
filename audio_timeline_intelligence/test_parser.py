import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document

from .parser import parse_docx


class ParserTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "production.docx"

    def test_production_layout(self):
        document = Document()
        document.add_paragraph("Voice: Male")
        document.add_paragraph("sToRy — The door opened. I stepped inside.")
        document.add_paragraph("The hallway was empty.")
        document.add_paragraph("STORYBOARD:")
        document.add_paragraph("")
        document.add_paragraph("The door opened. I stepped inside. [Wide shot]")
        cells = document.add_table(rows=1, cols=2).rows[0].cells
        cells[0].text = "The hallway was empty."
        cells[1].text = "[Close up]"
        for number in range(3, 16):
            document.add_paragraph(f"Passage {number}.")
            document.add_paragraph(f"[Visual {number}]")
        document.add_heading("Example production", level=0)
        document.add_paragraph("Board: https://example.com/board")
        document.add_paragraph("Word document: https://example.com/reference")
        document.save(self.path)

        result = parse_docx(self.path)
        self.assertEqual(result.voice, "Male")
        self.assertEqual(result.story, "The door opened. I stepped inside.\nThe hallway was empty.")
        self.assertEqual(result.title, "Example production")
        self.assertEqual(result.references, ["https://example.com/board", "https://example.com/reference"])
        self.assertEqual([entry.id for entry in result.storyboard], [f"SC{i:03}" for i in range(1, 16)])
        self.assertEqual(result.storyboard[0].narration, "The door opened. I stepped inside.")
        self.assertEqual(result.storyboard[0].visual_description, "Wide shot")
        self.assertEqual(result.storyboard[1].source_paragraphs, ["body/7/r1c1/1", "body/7/r1c2/1"])
        self.assertEqual(result.warnings, [])
        output = subprocess.check_output([sys.executable, "-m", "audio_timeline_intelligence", str(self.path)])
        self.assertEqual(json.loads(output)["storyboard"][14]["id"], "SC015")

    def test_ambiguous_entries_and_missing_voice(self):
        document = Document()
        for text in ("Story:", "Repeated line.", "Storyboard", "[Orphan visual]",
                     "Unexpected note", "Repeated line.", "[Wide]",
                     "Repeated line. [Tight]", "Trailing narration."):
            document.add_paragraph(text)
        document.save(self.path)

        result = parse_docx(self.path)
        self.assertIsNone(result.voice)
        self.assertEqual([entry.pairing_status for entry in result.storyboard],
                         ["needs_review", "needs_review", "paired", "needs_review"])
        self.assertEqual(len(result.warnings), 3)

    def test_document_without_story_is_rejected(self):
        Document().save(self.path)
        with self.assertRaisesRegex(ValueError, "no narration"):
            parse_docx(self.path)

    def test_long_form_text_label_excludes_sfx_notes(self):
        document = Document()
        document.add_heading("Tab 1", level=0)
        document.add_paragraph("Voice: Male")
        document.add_paragraph("Text: The car turned.\nWe saw the desert.")
        document.add_heading("SFX Notes", level=0)
        document.add_paragraph("Car engine and wind")
        document.add_paragraph("Voice: Foley artist")
        document.add_paragraph("Text: Wind across the desert.")
        document.save(self.path)
        result = parse_docx(self.path)
        self.assertEqual(result.story, "The car turned.\nWe saw the desert.")
        self.assertEqual(result.voice, "Male")

    def test_narration_only_import_is_explicit(self):
        document = Document()
        document.add_heading("Project title", level=0)
        document.add_paragraph("A plain transcript.")
        document.save(self.path)
        with self.assertRaisesRegex(ValueError, "Import Narration-Only DOCX"):
            parse_docx(self.path)
        self.assertEqual(parse_docx(self.path, narration_only=True).story, "A plain transcript.")
        document.add_paragraph("Storyboard:")
        document.add_paragraph("A plain transcript. [Visual notes]")
        document.save(self.path)
        with self.assertRaisesRegex(ValueError, "includes a storyboard"):
            parse_docx(self.path, narration_only=True)

    def test_html_storyboard_export_extracts_unlabeled_narration_after_voice(self):
        document = Document()
        for text in ("App: https://example.com/id1576588253", "Voice: female",
                     "I arrived. I left.", "🎬 HTML Storyboard: Example",
                     "📝 Markdown Source: https://example.com/storyboard",
                     "I arrived.", "[Wide shot]", "I left.", "[Close shot]"):
            document.add_paragraph(text)
        document.save(self.path)
        result = parse_docx(self.path)
        self.assertEqual(result.story, "I arrived. I left.")
        self.assertEqual(result.voice, "female")
        self.assertEqual([entry.narration for entry in result.storyboard], ["I arrived.", "I left."])
        self.assertEqual(result.references, ["https://example.com/id1576588253", "https://example.com/storyboard"])
        with self.assertRaisesRegex(ValueError, "includes an HTML storyboard"):
            parse_docx(self.path, narration_only=True)

    def test_visual_with_nested_brackets_and_explicit_beat(self):
        document = Document()
        for text in ("Story: One. Two.", "Storyboard", "Beat: Arrival",
                     "One. [A sign marked [EXIT]]", "Two. [Incomplete visual"):
            document.add_paragraph(text)
        document.save(self.path)
        result = parse_docx(self.path)
        self.assertEqual(result.storyboard[0].visual_description, "A sign marked [EXIT]")
        self.assertEqual(result.storyboard[0].beat_title, "Arrival")
        self.assertEqual(result.storyboard[1].narration, "Two.")
        self.assertEqual(result.storyboard[1].pairing_status, "needs_review")
