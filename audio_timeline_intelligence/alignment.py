"""Local English CTC forced alignment and document-to-audio mapping."""

import re
from collections import Counter
from difflib import SequenceMatcher
from math import isqrt

import numpy as np

if __package__:
    from .script_text import (SCRIPT_WORD, remove_script_references, script_issues,
                              script_issue_report, script_word_label, spoken_words, tokens)
else:
    from script_text import (SCRIPT_WORD, remove_script_references, script_issues,
                             script_issue_report, script_word_label, spoken_words, tokens)

SAMPLE_RATE = 16000
FRAME_SECONDS = 0.02
FULL_TRACE_BYTES = 64 * 1024 * 1024
def expanded_script(words):
    return [(part, index) for index, word in enumerate(words) for part in spoken_words(word)]


def sentences(text):
    return [part.strip() for part in re.split(r"""(?<=[,.!?])\s+|(?<=[,.!?]["'”’])\s+|\n+""", text) if tokens(part)]


def advance_ctc(logits, labels, skip, scores, trace=None):
    scores = scores.copy()
    step = np.full(len(labels), -np.inf, dtype=np.float32)
    jump = step.copy()
    best = np.empty_like(scores)
    blocked = ~skip
    for frame, emission in enumerate(logits):
        step[1:] = scores[:-1]
        jump[2:] = scores[:-2]
        jump[blocked] = -np.inf
        np.maximum(scores, step, out=best)
        if trace is not None:
            np.greater(step, scores, out=trace[frame])
            np.copyto(trace[frame], 2, where=jump > best)
        np.maximum(best, jump, out=best)
        np.add(best, emission[labels], out=scores)
    return scores


def forced_path(logits, target, blank, progress=None):
    """Return the CTC state at each frame and normalized emission probabilities."""
    if minimum_ctc_frames(target) > len(logits):
        raise ValueError("The narration is too short for this script.")
    labels = np.full(2 * len(target) + 1, blank, dtype=np.int32)
    labels[1::2] = target
    count = len(labels)
    scores = np.full(count, -np.inf, dtype=np.float32)
    scores[0] = 0
    skip = np.zeros(count, dtype=bool)
    skip[2:] = (labels[2:] != blank) & (labels[2:] != labels[:-2])
    frames = len(logits)
    block_size = frames
    if frames * count > FULL_TRACE_BYTES:
        # Save score rows, then reconstruct the exact path one block at a time.
        block_size = max(1, isqrt(4 * frames))
    trace = np.empty((block_size, count), dtype=np.uint8)
    checkpoints = []
    for first in range(0, frames, block_size):
        checkpoints.append(scores)
        last = min(first + block_size, frames)
        scores = advance_ctc(logits[first:last], labels, skip, scores, trace if block_size == frames else None)
        if progress and block_size < frames and (last == frames or first // block_size % 10 == 0):
            progress(f"Matching long narration ({last / frames:.0%})")
    state = count - 1 if scores[-1] >= scores[-2] else count - 2
    path = np.empty(frames, dtype=np.int32)
    for block in range(len(checkpoints) - 1, -1, -1):
        first = block * block_size
        last = min(first + block_size, frames)
        if block_size < frames:
            advance_ctc(logits[first:last], labels, skip, checkpoints[block], trace)
            if progress and block % 10 == 0:
                progress(f"Recovering word timings ({1 - first / frames:.0%})")
        for frame in range(last - 1, first - 1, -1):
            path[frame] = state
            state -= int(trace[frame - first, state])
    probabilities = np.exp(logits - np.max(logits, axis=1, keepdims=True))
    probabilities /= probabilities.sum(axis=1, keepdims=True)
    return path, probabilities


def speech_logits(session, audio, progress):
    # Overlap adjacent windows so words near a boundary retain acoustic context.
    step = 20 * SAMPLE_RATE
    overlap = SAMPLE_RATE
    stride = 320
    frames = []
    name = session.get_inputs()[0].name
    for start in range(0, len(audio), step):
        end = min(start + step, len(audio))
        left = max(0, start - overlap)
        sample = audio[left:end + overlap]
        sample = (sample - sample.mean()) / max(sample.std(), 1e-5)
        logits = session.run(None, {name: sample[None, :]})[0][0]
        frames.append(logits[(start - left) // stride:(end - left) // stride])
        progress(f"Analyzing narration ({end / len(audio):.0%})")
    return np.concatenate(frames)


def detect_pauses(audio, minimum, major, long):
    width = 320
    usable = len(audio) // width * width
    rms = np.sqrt(np.mean(audio[:usable].reshape(-1, width) ** 2, axis=1))
    threshold = max(0.0005, float(np.percentile(rms, 90)) * 0.035)
    quiet = rms < threshold
    edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
    pauses = []
    for start, end in edges.reshape(-1, 2):
        duration = (end - start) * FRAME_SECONDS
        if duration < minimum:
            continue
        classification = "long" if duration >= long else "major" if duration >= major else "short"
        pauses.append(dict(
            id=f"P{start:06}", start_time=start * FRAME_SECONDS,
            end_time=end * FRAME_SECONDS, duration=duration, classification=classification,
            confidence=float(np.clip(1 - rms[start:end].mean() / threshold, 0, 1)),
        ))
    return pauses


def map_scenes(document, words, sentence_rows, warnings):
    script = [row["normalized"] for row in words]
    scenes = []
    beats = []
    entries = document["storyboard"]
    passages = [tuple(tokens(entry["narration"])) for entry in entries]
    counts = Counter(passages)
    for entry, passage_key in zip(entries, passages):
        scene = dict(entry)
        passage = list(passage_key)
        matches = [start for start in range(len(script) - len(passage) + 1)
                   if script[start:start + len(passage)] == passage]
        if entry["pairing_status"] != "paired" or not passage or len(matches) != 1 or counts[passage_key] > 1:
            scene["mapping_status"] = "needs_review" if matches else "unmatched"
            if passage and not matches and entry["pairing_status"] == "paired":
                # Surface a sequential text candidate for review. Timing remains unassigned.
                match = SequenceMatcher(None, passage, script, autojunk=False).find_longest_match()
                if match.size >= max(4, len(passage) // 2):
                    scene.update(mapping_status="needs_review", mapping_confidence=match.size / len(passage),
                                 suggested_sentence_ids=list(dict.fromkeys(
                                     word["sentence_id"] for word in words[match.b:match.b + match.size]
                                 )))
            warnings.append(f'{scene["id"]}: review the storyboard-to-script mapping.')
        else:
            start = matches[0]
            span = words[start:start + len(passage)]
            ids = list(dict.fromkeys(word["sentence_id"] for word in span))
            linked = [row for row in sentence_rows if row["id"] in ids]
            scene.update(linked_sentence_ids=ids, mapping_confidence=1.0,
                         mapping_status="mapped",
                         start_time=min(row["start_time"] for row in linked),
                         end_time=max(row["end_time"] for row in linked))
            if any(row["status"] == "needs_review" for row in linked):
                scene["status"] = "needs_review"
            for word in span:
                word["scene_id"] = scene["id"]
        if scene.get("beat_title"):
            beat = dict(scene, id=f'B{scene["source_order"]:03}', parent_scene_id=scene["id"],
                        title=scene["beat_title"])
            beats.append(beat)
            for word in words:
                if word.get("scene_id") == scene["id"]:
                    word["beat_id"] = beat["id"]
        scenes.append(scene)
    return scenes, beats


def estimate_speech(logits, vocabulary):
    blank = vocabulary["<pad>"]
    inverse = {index: label for label, index in vocabulary.items()}
    greedy = np.argmax(logits, axis=1)
    changed = greedy[np.r_[True, greedy[1:] != greedy[:-1]]]
    spoken = "".join(inverse.get(int(label), "") for label in changed if label != blank)
    spoken = re.sub(r"<[^>]*>", "", spoken)
    return spoken.replace("|", " ").split()


def excerpt_distances(script, spoken, free_prefix):
    """Find edit distances from the recording to each possible script end."""
    positions = np.arange(len(script) + 1, dtype=np.int32)
    previous = np.zeros_like(positions) if free_prefix else positions.copy()
    current = np.empty_like(previous)
    for index, word in enumerate(spoken, 1):
        current[0] = index
        np.minimum(previous[1:] + 1, previous[:-1] + (script != word), out=current[1:])
        # Resolve script-word insertions as a prefix minimum over the current row.
        np.subtract(current, positions, out=current)
        np.minimum.accumulate(current, out=current)
        current += positions
        previous, current = current, previous
    return previous


class AmbiguousExcerptError(ValueError):
    pass


def match_script_excerpt(story, spoken):
    matches = list(SCRIPT_WORD.finditer(story))
    if len(spoken) < 4 or len(matches) < 4:
        raise ValueError("The clip needs at least four recognizable words to locate it in the full script.")
    expanded = expanded_script(["".join(tokens(match.group())) for match in matches])
    normalized, owners = zip(*expanded)
    # Integer IDs avoid repeated string comparisons across the script.
    ids = {word: index for index, word in enumerate(dict.fromkeys(normalized))}
    script = np.array([ids[word] for word in normalized], dtype=np.int32)
    heard = [ids.get(word, -1) for word in spoken]
    distances = excerpt_distances(script, heard, free_prefix=True)
    end = int(np.argmin(distances))
    errors = int(distances[end])
    if errors / len(heard) > 0.28:
        raise ValueError("ATI could not confidently find this clip in the script. Check the audio or supply a closer script excerpt.")
    reversed_distances = excerpt_distances(script[:end][::-1], heard[::-1], free_prefix=False)
    first = end - int(np.argmin(reversed_distances))
    alternative = min(int(distances[:first + 1].min()),
                      int(excerpt_distances(script[end:], heard, free_prefix=True).min()))
    if alternative - errors <= max(1, len(heard) // 20):
        raise AmbiguousExcerptError("The clip matches more than one passage. Use a longer clip or a more specific script excerpt.")
    first, end = owners[first], owners[end - 1] + 1
    start_char = matches[first].start()
    end_char = matches[end].start() if end < len(matches) else len(story)
    return story[start_char:end_char].strip(), dict(
        first_word=first + 1, last_word=end, match_score=1 - errors / len(heard),
    )


def minimum_ctc_frames(target):
    return len(target) + sum(a == b for a, b in zip(target, target[1:]))


def alignment_target(story, vocabulary):
    script = sentences(story)
    target = []
    spans = []
    sentence_rows = []
    for index, line in enumerate(script, 1):
        sentence_id = f"S{index:03}"
        sentence_rows.append({"id": sentence_id, "text": line})
        for original in SCRIPT_WORD.findall(line):
            normalized, spoken_label = script_word_label(original)
            if any(char not in vocabulary for char in spoken_label):
                raise ValueError(f"Spell out the unsupported script word {original!r} for English alignment.")
            if target:
                target.append(vocabulary["|"])
            start = len(target)
            target.extend(vocabulary[char] for char in spoken_label)
            spans.append((original, normalized, sentence_id, start, len(target)))
    if not target:
        raise ValueError("The story has no alignable script words.")
    return target, spans, sentence_rows


def analyze(document, audio, vocabulary, minimum, major, long, confidence, progress, load_logits,
            match_excerpt=False, auto_excerpt=True):
    if len(audio) < SAMPLE_RATE // 4 or np.max(np.abs(audio)) < 1e-5:
        raise ValueError("Choose narration with audible speech.")
    issues = script_issues(document["story"])
    if issues:
        raise ValueError(f"{len(issues)} unsupported script word(s). Spell them as spoken.\n{script_issue_report(issues)}")
    story, removed_references = remove_script_references(document["story"])
    document = dict(document, storyboard=[
        dict(entry, narration=remove_script_references(entry["narration"])[0]) for entry in document["storyboard"]
    ])
    target, spans, sentence_rows = alignment_target(story, vocabulary)
    logits = load_logits()
    spoken = estimate_speech(logits, vocabulary)
    excerpt = None
    if match_excerpt or auto_excerpt:
        too_short = minimum_ctc_frames(target) > len(logits)
        expected = [part for part, _ in expanded_script([span[1] for span in spans])]
        fewer_words = len(spoken) < len(expected)
        exact_slice = fewer_words and len(spoken) >= 4 and (
            " " + " ".join(spoken) + " " in " " + " ".join(expected) + " "
        )
        substantial_gap = len(spoken) >= 4 and len(spoken) <= 0.85 * len(expected)
        if match_excerpt or too_short or exact_slice or substantial_gap:
            progress("Checking whether the narration matches a passage of the full script")
            try:
                passage, candidate = match_script_excerpt(story, spoken)
            except AmbiguousExcerptError:
                raise
            except ValueError:
                if match_excerpt or too_short:
                    raise
            else:
                if match_excerpt or candidate["first_word"] > 1 or candidate["last_word"] < len(spans):
                    story, excerpt = passage, candidate
                    target, spans, sentence_rows = alignment_target(story, vocabulary)
    progress("Matching the script to the narration")
    blank = vocabulary["<pad>"]
    path, probabilities = forced_path(logits, target, blank, progress)
    voiced = np.flatnonzero(path % 2)
    char_ids = path[voiced] // 2
    words = []
    for index, (original, normalized, sentence_id, start, end) in enumerate(spans, 1):
        left, right = np.searchsorted(char_ids, (start, end))
        frames = voiced[left:right]
        score = float(np.mean(probabilities[frames, np.asarray(target)[char_ids[left:right]]]))
        words.append(dict(id=f"W{index:04}", text=original, normalized=normalized,
                          start_time=float(frames[0] * FRAME_SECONDS),
                          end_time=float((frames[-1] + 1) * FRAME_SECONDS),
                          confidence=score, sentence_id=sentence_id,
                          status="aligned" if score >= confidence else "needs_review"))
    warnings = list(document["warnings"])
    if removed_references:
        warnings.append(f"Skipped {removed_references} URLs or asset IDs in the spoken script.")
    mismatches = []
    expanded = expanded_script([word["normalized"] for word in words])
    expected, owners = zip(*expanded)
    for tag, left, right, audio_left, audio_right in SequenceMatcher(
            None, expected, spoken, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        indices = list(dict.fromkeys(owners[left:right]))
        affected = [words[index] for index in indices or owners[max(0, left - 1):left + 1]]
        for word in affected:
            word["status"] = "needs_review"
        mismatches.append(dict(kind=tag, script_word_ids=[words[index]["id"] for index in indices],
                               estimated_speech=" ".join(spoken[audio_left:audio_right])))
    for row in sentence_rows:
        linked = [word for word in words if word["sentence_id"] == row["id"]]
        row.update(word_ids=[word["id"] for word in linked],
                   start_time=linked[0]["start_time"], end_time=linked[-1]["end_time"],
                   confidence=min(word["confidence"] for word in linked),
                   status="needs_review" if any(word["status"] != "aligned" for word in linked) else "aligned")
    if mismatches:
        warnings.append(f"{len(mismatches)} possible script/audio mismatches need review.")
        if any(item["kind"] in {"delete", "replace"} and words[-1]["id"] in item["script_word_ids"]
               for item in mismatches):
            warnings.append("Review the script ending. The narration estimate does not cover the final scripted words.")
    low = sum(word["confidence"] < confidence for word in words)
    if low:
        warnings.append(f"{low} words have low acoustic alignment confidence.")
    gaps = [
        dict(start_time=left["end_time"], end_time=right["start_time"])
        for left, right in zip(words, words[1:]) if right["start_time"] - left["end_time"] >= long
    ]
    if gaps:
        warnings.append(f"{len(gaps)} long gaps between aligned words need review.")
    if excerpt:
        clip_tokens = " " + " ".join(tokens(story)) + " "
        document = dict(document, storyboard=[
            entry for entry in document["storyboard"] if entry["narration"].strip()
            and (" " + " ".join(tokens(entry["narration"])) + " ") in clip_tokens
        ])
    scenes, beats = map_scenes(document, words, sentence_rows, warnings)
    return dict(words=words, sentences=sentence_rows, scenes=scenes, beats=beats,
                pauses=detect_pauses(audio, minimum, major, long),
                mismatches=mismatches, unaligned_regions=gaps,
                warnings=warnings, duration=len(audio) / SAMPLE_RATE, excerpt=excerpt)
