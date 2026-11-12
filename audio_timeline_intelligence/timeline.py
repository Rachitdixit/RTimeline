"""Build and reconcile a marker plan without importing Blender."""

import hashlib
import json
import math
import re
from string import Formatter
from .script_text import SCRIPT_WORD

CATEGORIES = {"scene": "scenes", "sentence": "sentences", "pause": "pauses", "beat": "beats"}
TEMPLATE_FIELDS = {"id", "text", "duration", "boundary"}
MARKER_NAME_BYTES = 63


def analysis_revision(analysis):
    source = [analysis.get(key) for key in (
        "docx_sha256", "audio_sha256", "document_signature", "engine_version", "excerpt",
    )]
    mapping = [(row["id"], row["text"], row.get("word_ids", [])) for row in analysis["sentences"]]
    return hashlib.sha256(json.dumps([source, mapping], ensure_ascii=False).encode()).hexdigest()


def source_sentence(analysis, source_id):
    base, separator, first_word = source_id.partition("/")
    for row in analysis["sentences"]:
        if row["id"] == base and (not separator or first_word in row.get("word_ids", ())):
            return row
    raise ValueError("This marker no longer matches a sentence in the current analysis.")


def frame_at(seconds, frame_start, fps, fps_base, audio_offset, timeline_offset):
    return frame_start + round((seconds + audio_offset + timeline_offset) * fps / fps_base)


def format_caption(row, options, boundary):
    template = options["template"]
    text = row.get("title") or row.get("text") or row.get("narration") or row.get("classification", "")
    duration = row.get("duration", row["end_time"] - row["start_time"])
    character = options.get("characters", {}).get(row["id"].partition("/")[0])
    if character:
        suffix = " (End)" if boundary == "end" else ""
        return f'{character} | {" ".join(text.split())}{suffix}'
    caption = options["prefix"] + template.format(
        id=row["id"], text=" ".join(text.split()), duration=duration, boundary=boundary,
    )
    if boundary == "end" and "{boundary}" not in template:
        caption += " (End)"
    return caption.strip() or row["id"]


def script_part(sentence, words, offsets, first, last):
    start = words[first]["start_time"] if first else sentence["start_time"]
    end = sentence["end_time"]
    if last < len(words):
        end = min(end, words[last - 1]["end_time"])
    return dict(sentence,
                id=f'{sentence["id"]}/{words[first]["id"]}' if first else sentence["id"],
                text=sentence["text"][offsets[first]:offsets[last]].strip(),
                start_time=start, end_time=max(start, end))


def script_marker_rows(analysis, minimum_gap, options, include_uncertain):
    words_by_id = {word["id"]: word for word in analysis.get("words", [])}
    labels = ("start", "end") if options["ends"] else ("start",)
    for sentence in analysis["sentences"]:
        if not include_uncertain and sentence.get("status") == "needs_review":
            continue
        words = [words_by_id.get(key) for key in sentence.get("word_ids", [])]
        matches = list(SCRIPT_WORD.finditer(sentence.get("text", "")))
        if (not words or len(words) != len(matches) or not all(words)
                or sentence["start_time"] is None or sentence["end_time"] is None):
            yield sentence
            continue
        start, end = sentence["start_time"], sentence["end_time"]
        breaks = [index for index, (left, right) in enumerate(zip(words, words[1:]), 1)
                  if right["start_time"] - left["end_time"] + 1e-8 >= minimum_gap
                  and start < right["start_time"] < end]
        offsets = [0]
        word_boundaries = set()
        for index, (left, right) in enumerate(zip(matches, matches[1:]), 1):
            separator = sentence["text"][left.end():right.start()]
            whitespace = list(re.finditer(r"\s+", separator))
            if whitespace:
                word_boundaries.add(index)
                offsets.append(left.end() + whitespace[-1].end())
            else:
                offsets.append(right.start())
        offsets.append(len(sentence["text"]))
        boundaries = [0, *breaks, len(words)]
        for first, stop in zip(boundaries, boundaries[1:]):
            best = None
            for last in range(first + 1, stop + 1):
                if last != stop and (last not in word_boundaries or not start < words[last]["start_time"] < end):
                    continue
                part = script_part(sentence, words, offsets, first, last)
                if any(len(format_caption(part, options, label).encode("utf-8")) > MARKER_NAME_BYTES
                       for label in labels):
                    if best is None:
                        raise ValueError("A script word and its marker formatting exceed 63 bytes. Shorten the marker prefix or template.")
                    yield best
                    first = best_end
                    part = script_part(sentence, words, offsets, first, last)
                    if any(len(format_caption(part, options, label).encode("utf-8")) > MARKER_NAME_BYTES
                           for label in labels):
                        raise ValueError("A script word and its marker formatting exceed 63 bytes. Shorten the marker prefix or template.")
                best, best_end = part, last
            if best is not None:
                yield best


def marker_plan(analysis, categories, project_id, to_frame, minimum_pause, include_uncertain,
                script_pause=0.2, revision=None):
    plan = []
    for category, options in categories.items():
        if not options["enabled"]:
            continue
        template = options["template"]
        for _, field, spec, conversion in Formatter().parse(template):
            if field is not None and (field not in TEMPLATE_FIELDS or conversion
                                      or spec and (field != "duration" or not re.fullmatch(r"\.[0-6]f", spec))):
                raise ValueError("Use only {id}, {text}, {duration}, or {boundary} in marker names.")
        rows = (script_marker_rows(analysis, script_pause, options, include_uncertain)
                if category == "sentence" else analysis[CATEGORIES[category]])
        for row in rows:
            start, end = row["start_time"], row["end_time"]
            if start is None or end is None:
                continue
            if not include_uncertain and row.get("status") == "needs_review":
                continue
            if category == "pause" and row["duration"] < minimum_pause:
                continue
            boundaries = [("start", start)]
            if options["ends"]:
                boundaries.append(("end", end))
            for boundary, time in boundaries:
                key = f'{category}/{row["id"]}/{boundary}'
                token = hashlib.blake2s(f"{project_id}/{key}".encode(), digest_size=6).hexdigest()
                caption = format_caption(row, options, boundary)
                if category == "sentence" and len(caption.encode("utf-8")) > MARKER_NAME_BYTES:
                    raise ValueError("The script caption exceeds 63 bytes. Check the word timings or shorten the marker template.")
                name = caption.encode("utf-8")[:MARKER_NAME_BYTES].decode("utf-8", errors="ignore")
                frame = to_frame(time)
                if not -1048574 <= frame <= 1048574:
                    raise ValueError("An ATI marker falls outside Blender's supported frame range.")
                plan.append(dict(id=key, category=category, source_id=row["id"], token=token,
                                 name=name, caption=caption, frame=frame, end_frame=to_frame(end),
                                 color=list(options["color"])))
                if category == "sentence":
                    plan[-1].update(sentence_id=row["id"].partition("/")[0], boundary=boundary,
                                    start_seconds=start, end_seconds=end, analysis_revision=revision)
    return sorted(plan, key=lambda row: (row["frame"], row["id"]))


def apply_corrections(analysis, corrections):
    for group in ("sentences", "scenes", "beats", "pauses"):
        for row in analysis[group]:
            correction = corrections.get(row["id"])
            if correction:
                row.update(correction, status="manually_corrected")
                if group == "pauses":
                    row["duration"] = row["end_time"] - row["start_time"]
    by_id = {row["id"]: row for row in analysis["sentences"]}
    for row in analysis["scenes"] + analysis["beats"]:
        linked = [by_id[key] for key in row["linked_sentence_ids"] if key in by_id]
        correction = corrections.get(row["id"], {})
        if linked and "start_time" not in correction:
            row.update(start_time=min(item["start_time"] for item in linked),
                       end_time=max(item["end_time"] for item in linked))
    return analysis


def validate_timing(start, end, duration):
    if not all(math.isfinite(value) for value in (start, end, duration)) or not 0 <= start <= end <= duration:
        raise ValueError("Enter start and end times within the narration duration, in order.")
