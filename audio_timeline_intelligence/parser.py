"""Extract the story and storyboard from a production DOCX."""

import re
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.text.paragraph import Paragraph


@dataclass
class StoryboardEntry:
    id: str
    source_order: int
    narration: str
    visual_description: str
    source_paragraphs: list[str]
    pairing_status: str
    mapping_status: str = "pending"
    mapping_confidence: float | None = None
    linked_sentence_ids: list[str] = field(default_factory=list)
    start_time: float | None = None
    end_time: float | None = None
    beat_title: str | None = None


@dataclass
class SourceParagraph:
    location: str
    text: str
    style: str
    links: list[str]
    runs: list[dict]


def run_metadata(run):
    style = run.style
    return dict(text=run.text, style=style.name if style else None, bold=run.bold, italic=run.italic,
                underline=str(run.underline) if run.underline is not None else None,
                image_relationship_ids=run._element.xpath(".//a:blip/@r:embed"))


@dataclass
class ProductionDocument:
    source_sha256: str
    voice: str | None = None
    title: str | None = None
    story: str = ""
    references: list[str] = field(default_factory=list)
    storyboard: list[StoryboardEntry] = field(default_factory=list)
    source: list[SourceParagraph] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    schema_version: int = 1


def source_paragraphs(container, prefix="body"):
    for index, block in enumerate(container.iter_inner_content(), 1):
        location = f"{prefix}/{index}"
        if isinstance(block, Paragraph):
            yield SourceParagraph(
                location, block.text, block.style.name,
                [link.url for link in block.hyperlinks if link.url],
                [run_metadata(run) for item in block.iter_inner_content()
                 for run in (item.runs if hasattr(item, "runs") else (item,))],
            )
        else:
            seen_cells = set()
            for row_index, row in enumerate(block.rows, 1):
                for column_index, cell in enumerate(row.cells, row.grid_cols_before + 1):
                    if cell._tc in seen_cells:
                        continue
                    seen_cells.add(cell._tc)
                    yield from source_paragraphs(cell, f"{location}/r{row_index}c{column_index}")


NARRATION_SECTIONS = {
    "story", "narration", "script", "narration script", "voiceover", "voice over", "voice-over", "transcript", "text",
}
SECTION = re.compile(
    r"(storyboard|story|narration script|narration|script|voice[ -]?over|transcript|text|voice|title|references?|reference links|beat)"
    r"\s*(?:(?::|–|—|-)\s*(.*))?", re.I | re.S,
)
URL = re.compile(r"https?://[^\s<>]+", re.I)
HTML_STORYBOARD = re.compile(r"^\W*HTML Storyboard\s*:\s*(.*)$", re.I)
STORYBOARD_LINK = re.compile(r"^\W*(?:App|Markdown Source)\s*:", re.I)


def parse_storyboard(paragraphs, result, beat_title=None):
    if not paragraphs:
        return
    content = "\n".join(text for _, text in paragraphs)
    spans = []
    offset = 0
    for location, text in paragraphs:
        spans.append((location, offset, offset + len(text)))
        offset += len(text) + 1

    def add_entry(start, end, narration, visual, malformed=False):
        locations = [location for location, left, right in spans if start < right and left < end]
        ambiguous = malformed or not narration or not visual or "\n" in narration or any(
            bracket in narration for bracket in "[]"
        )
        if ambiguous:
            result.warnings.append(f"{locations[0]}: review the narration and visual pairing.")
        order = len(result.storyboard) + 1
        result.storyboard.append(StoryboardEntry(
            f"SC{order:03}", order, narration, visual, locations,
            "needs_review" if ambiguous else "paired",
            beat_title=beat_title if start == 0 else None,
        ))

    start = 0
    depth = 0
    opening = 0
    for index, character in enumerate(content):
        if character == "[":
            if depth == 0:
                opening = index
            depth += 1
        elif character == "]" and depth:
            depth -= 1
            if depth == 0:
                add_entry(start, index + 1, content[start:opening].strip(), content[opening + 1:index].strip())
                start = index + 1
    if depth:
        add_entry(start, len(content), content[start:opening].strip(), content[opening + 1:].strip(), malformed=True)
    elif content[start:].strip():
        add_entry(start, len(content), content[start:].strip(), "")


def parse_docx(path: Path, *, narration_only=False) -> ProductionDocument:
    path = Path(path)
    if path.suffix.lower() != ".docx":
        raise ValueError("Choose a DOCX production document.")
    data = path.read_bytes()
    result = ProductionDocument(sha256(data).hexdigest())
    result.source = list(source_paragraphs(Document(BytesIO(data))))
    unlabeled_story = None
    html_header = next((index for index, paragraph in enumerate(result.source)
                        if HTML_STORYBOARD.fullmatch(paragraph.text.strip())), None)
    if html_header is not None:
        before = [paragraph for paragraph in result.source[:html_header]
                  if paragraph.text.strip() and not STORYBOARD_LINK.match(paragraph.text.strip())]
        # This export places one unlabeled narration block after the voice field.
        if len(before) >= 2:
            voice = SECTION.fullmatch(before[-2].text.strip())
            if voice and voice[1].lower() == "voice" and voice[2] and not SECTION.fullmatch(before[-1].text.strip()):
                unlabeled_story = before[-1].location
    section = ""
    story = []
    storyboard = []
    beat_title = None
    for paragraph in result.source:
        value = paragraph.text.strip()
        if not value:
            continue
        if html_header is not None and (link_heading := STORYBOARD_LINK.match(value)):
            if not narration_only:
                for link in [*paragraph.links, *URL.findall(value[link_heading.end():])]:
                    if link not in result.references:
                        result.references.append(link)
                continue
        if html_match := HTML_STORYBOARD.fullmatch(value):
            if narration_only:
                raise ValueError("This DOCX includes an HTML storyboard. Use Import Production DOCX.")
            parse_storyboard(storyboard, result, beat_title)
            storyboard.clear()
            beat_title = None
            section = "storyboard"
            if not result.title:
                result.title = html_match[1] or None
            continue
        if not narration_only and paragraph.location == unlabeled_story:
            story.append(value)
            section = "story"
            continue
        if story and value.rstrip(":").strip().casefold() == "sfx notes":
            if narration_only:
                raise ValueError("This DOCX includes SFX notes. Use Parse Production DOCX to extract its narration section.")
            break
        heading = SECTION.fullmatch(value)
        if narration_only:
            label = heading[1].lower() if heading else ""
            if label == "storyboard":
                raise ValueError("This DOCX includes a storyboard. Use Parse Production DOCX with a separate Story or Narration section.")
            if label in NARRATION_SECTIONS:
                value = (heading[2] or "").strip()
            if value and paragraph.style.casefold() != "title":
                story.append(value)
            continue
        if heading and heading[1].lower() == "beat":
            if section == "storyboard" and heading[2]:
                parse_storyboard(storyboard, result, beat_title)
                storyboard.clear()
                beat_title = heading[2].strip()
                continue
            heading = None
        if heading:
            section = heading[1].lower()
            if section in NARRATION_SECTIONS:
                section = "story"
            value = (heading[2] or "").strip()
        elif paragraph.style == "Title":
            section = "title"
        elif section == "storyboard" and URL.fullmatch(value):
            section = "references"
        elif section == "storyboard" and paragraph.style.startswith("Heading"):
            result.warnings.append(f"{paragraph.location}: review the unexpected storyboard heading.")
            parse_storyboard(storyboard, result, beat_title)
            storyboard.clear()
            beat_title = None
            continue

        if section != "storyboard" and storyboard:
            parse_storyboard(storyboard, result, beat_title)
            storyboard.clear()
            beat_title = None
        if section == "voice" and value:
            result.voice = value
            section = ""
        elif section == "title" and value:
            result.title = value
            section = "references"
        elif section == "story" and value:
            story.append(value)
        elif section == "storyboard" and value:
            storyboard.append((paragraph.location, value))
        elif section.startswith("reference"):
            for link in [*paragraph.links, *URL.findall(value)]:
                if link not in result.references:
                    result.references.append(link)

    parse_storyboard(storyboard, result, beat_title)
    result.story = "\n".join(story)
    if not result.story:
        raise ValueError("The DOCX has no narration under a Story, Narration, Script, or Text heading. If it contains only spoken text, use Import Narration-Only DOCX.")
    if not result.storyboard and not narration_only:
        result.warnings.append("No storyboard entries were found.")
    return result
