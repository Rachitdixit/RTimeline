import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from .alignment import (analyze, detect_pauses, forced_path, map_scenes, match_script_excerpt,
                        remove_script_references, sentences, spoken_words)
from .timeline import apply_corrections, frame_at, marker_plan, validate_timing
from .script_text import script_issues
from .worker import cached_logits


class AlignmentTests(unittest.TestCase):
    def test_script_check_collects_all_unsupported_words_without_model(self):
        story = "Café and 6 are valid. AB12 and текст.\nAB12 id1576588253 https://example.com/xyz. testЖ."
        self.assertEqual(script_issues(story), {"AB12": [1, 2], "текст": [1], "testЖ": [2]})
        with self.assertRaisesRegex(ValueError, r"(?s)AB12.*текст.*testЖ"):
            analyze({"story": story}, np.ones(16000, dtype=np.float32), {}, .35, 1.2, 2.5, .3,
                    lambda _: None, lambda: self.fail("Model ran before the script check"))

    def test_cardinal_numbers_match_trimmed_audio_and_keep_written_digits(self):
        self.assertEqual(spoken_words("6"), ["SIX"])
        self.assertEqual(spoken_words("326"), ["THREE", "HUNDRED", "TWENTY", "SIX"])
        text, excerpt = match_script_excerpt(
            "Six came early. I counted 6 chairs and 23 windows. Everyone left.",
            "I COUNTED SIX CHAIRS AND TWENTY THREE WINDOWS".split(),
        )
        self.assertEqual(text, "I counted 6 chairs and 23 windows.")
        self.assertEqual((excerpt["first_word"], excerpt["last_word"]), (4, 10))

    def test_asset_reference_cleanup_preserves_spoken_words_and_punctuation(self):
        story = "I walked in (id1576588253), then I left https://example.com/sound/id1576588253."
        cleaned, removed = remove_script_references(story)
        self.assertEqual(cleaned, "I walked in, then I left.")
        self.assertEqual(removed, 2)
        self.assertEqual(remove_script_references("911 and ID cards."), ("911 and ID cards.", 0))
    def test_trimmed_audio_finds_unique_subsection_with_one_recognition_error(self):
        story = "Before the clip. We walked through the cold desert, past the river. After the clip."
        text, excerpt = match_script_excerpt(story, "WALKED THROUGH THE COLD DESSERT PAST THE RIVER".split())
        self.assertEqual(text, "walked through the cold desert, past the river.")
        self.assertEqual((excerpt["first_word"], excerpt["last_word"]), (5, 12))

    def test_trimmed_audio_rejects_repeated_and_unrelated_passages(self):
        phrase = "We walked through the cold desert."
        with self.assertRaisesRegex(ValueError, "more than one passage"):
            match_script_excerpt(f"{phrase} In between. {phrase}", "WE WALKED THROUGH THE COLD DESERT".split())
        with self.assertRaisesRegex(ValueError, "could not confidently"):
            match_script_excerpt(phrase, "AN UNRELATED AUDIO RECORDING".split())

    def test_emergency_number_keeps_display_text_and_aligns_spoken_digits(self):
        vocabulary = {"<pad>": 0, **{char: index for index, char in enumerate("NIEO|", 1)}}
        labels = [0, 0, *(vocabulary[char] for char in "NINE|ONE|ONE"), 0, 0]
        logits = np.full((len(labels), len(vocabulary)), -10, dtype=np.float32)
        logits[np.arange(len(labels)), labels] = 10
        result = analyze({"story": "911.", "warnings": [], "storyboard": []},
                         np.ones(len(labels) * 320, dtype=np.float32), vocabulary,
                         0.35, 1.2, 2.5, 0.3, lambda _: None, lambda: logits)
        self.assertEqual(result["words"][0]["text"], "911")
        self.assertEqual(result["mismatches"], [])

    def test_acoustic_cache_reuses_results_and_invalidates_changed_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audio-cache.npz"
            logits = np.zeros((3, 2), dtype=np.float32)
            first, hit = cached_logits(path, "original", 3, 2, lambda: logits)
            self.assertFalse(hit)
            second, hit = cached_logits(path, "original", 3, 2, lambda: self.fail("Model ran on cache hit"))
            self.assertTrue(hit)
            np.testing.assert_array_equal(first, second)
            replacement, hit = cached_logits(path, "changed", 3, 2, lambda: logits + 1)
            self.assertFalse(hit)
            np.testing.assert_array_equal(replacement, logits + 1)
            path.write_bytes(b"invalid")
            _, hit = cached_logits(path, "changed", 3, 2, lambda: logits)
            self.assertFalse(hit)
    def test_blockwise_ctc_matches_full_trace_with_ties_and_repeated_labels(self):
        rng = np.random.default_rng(42)
        logits = rng.integers(-2, 3, size=(135, 4)).astype(np.float32)
        target = [1, 1, 2, 3, 3, 2] * 7
        expected, probabilities = forced_path(logits, target, 0)
        with patch(f"{forced_path.__module__}.FULL_TRACE_BYTES", 1):
            actual, actual_probabilities = forced_path(logits, target, 0)
        np.testing.assert_array_equal(actual, expected)
        np.testing.assert_array_equal(actual_probabilities, probabilities)

    def test_script_phrases_split_after_commas_and_periods(self):
        self.assertEqual(sentences("I walked in, he turned. “Wait,” she said. Then we left."),
                         ["I walked in,", "he turned.", "“Wait,”", "she said.", "Then we left."])

    def test_word_and_sentence_timing_from_ctc_frames(self):
        vocabulary = {"<pad>": 0, "H": 1, "I": 2, "|": 3, "A": 4}
        labels = [0, 0, 1, 1, 2, 0, 3, 0, 4, 4, 0, 0, 0]
        logits = np.full((len(labels), len(vocabulary)), -10, dtype=np.float32)
        logits[np.arange(len(labels)), labels] = 10
        session = SimpleNamespace(get_inputs=lambda: [SimpleNamespace(name="audio")],
                                  run=lambda _outputs, _audio: [logits[None, :]])
        result = analyze({"story": "Hi. A.", "warnings": [], "storyboard": []},
                         np.ones(13 * 320, dtype=np.float32), vocabulary,
                         0.35, 1.2, 2.5, 0.3, lambda _message: None,
                         lambda: session.run(None, None)[0][0])
        self.assertEqual([word["text"] for word in result["words"]], ["Hi", "A"])
        self.assertAlmostEqual(result["words"][0]["start_time"], 0.04)
        self.assertAlmostEqual(result["sentences"][1]["end_time"], 0.20)
        self.assertEqual(result["mismatches"], [])

    def test_analyze_detects_trimmed_audio_without_a_setting(self):
        story = "Before dawn we packed. We crossed the cold river. After sunset we rested."
        excerpt = "WE CROSSED THE COLD RIVER"
        vocabulary = {label: index for index, label in enumerate(
            ["<pad>", "|", *"ABCDEFGHIJKLMNOPQRSTUVWXYZ"])}
        document = {"story": story, "warnings": [], "storyboard": []}
        for spoken, expected, silence in (
            (excerpt, (5, 9), 0),
            (excerpt, (5, 9), 80),
            ("DAWN WE PACKED WE CROSSED THE COLD RIVER AFTER SUNSET WE RESTED", (2, 13), 0),
            ("BEFORE DAWN WE PACKED WE CROSSED THE COLD RIVER AFTER SUNSET WE RESTED", None, 0),
        ):
            with self.subTest(spoken=spoken, silence=silence):
                labels = [label for char in spoken.replace(" ", "|") for label in (vocabulary[char], 0)]
                labels.extend([0] * silence)
                logits = np.full((len(labels), len(vocabulary)), -10, dtype=np.float32)
                logits[np.arange(len(labels)), labels] = 10
                load_logits = Mock(return_value=logits)
                result = analyze(document, np.ones(len(labels) * 320, dtype=np.float32),
                                 vocabulary, 0.35, 1.2, 2.5, 0.3, lambda _: None, load_logits)
                load_logits.assert_called_once()
                self.assertEqual([word["normalized"] for word in result["words"]], spoken.split())
                if expected:
                    self.assertEqual((result["excerpt"]["first_word"], result["excerpt"]["last_word"]), expected)
                else:
                    self.assertIsNone(result["excerpt"])

    def test_ctc_repeated_characters_require_blank(self):
        logits = np.array([[0, 5], [5, 0], [0, 5]], dtype=np.float32)
        path, confidence = forced_path(logits, [1, 1], 0)
        np.testing.assert_array_equal(path, [1, 2, 3])
        self.assertTrue((confidence.max(axis=1) > 0.99).all())
        with self.assertRaisesRegex(ValueError, "too short"):
            forced_path(logits[:2], [1, 1], 0)

    def test_pause_duration_and_classification(self):
        audio = np.concatenate((np.ones(16000), np.zeros(24000), np.ones(16000)))
        pauses = detect_pauses(audio, 0.35, 1.2, 2.5)
        self.assertEqual(len(pauses), 1)
        self.assertAlmostEqual(pauses[0]["start_time"], 1)
        self.assertAlmostEqual(pauses[0]["end_time"], 2.5)
        self.assertEqual(pauses[0]["classification"], "major")
        self.assertEqual(detect_pauses(audio, 1.6, 2, 2.5), [])

    def test_explicit_beat_and_ambiguous_repeat(self):
        entry = dict(id="SC001", source_order=1, narration="Hello.", pairing_status="paired",
                     beat_title="Greeting", start_time=None, end_time=None)
        words = [{"normalized": "HELLO", "sentence_id": "S001"}]
        sentences = [dict(id="S001", start_time=0.25, end_time=0.5, status="aligned")]
        warnings = []
        scenes, beats = map_scenes({"storyboard": [entry]}, words, sentences, warnings)
        self.assertEqual(scenes[0]["start_time"], 0.25)
        self.assertEqual(beats[0]["id"], "B001")
        self.assertEqual(words[0]["beat_id"], "B001")
        self.assertEqual(warnings, [])
        scenes, _ = map_scenes({"storyboard": [entry]}, words * 2, sentences, warnings)
        self.assertIsNone(scenes[0]["start_time"])
        self.assertEqual(scenes[0]["mapping_status"], "needs_review")


class TimelineTests(unittest.TestCase):
    def test_character_caption_fragments_keep_sentence_provenance(self):
        from .timeline import analysis_revision, source_sentence

        text = "The café was completely empty until a friendly visitor walked through the front door."
        words = [dict(id=f"W{i}", start_time=i / 10, end_time=(i + 1) / 10)
                 for i, _ in enumerate(text.split())]
        sentence = dict(id="S001", text=text, start_time=0, end_time=words[-1]["end_time"],
                        word_ids=[word["id"] for word in words])
        data = dict(words=words, sentences=[sentence], audio_sha256="audio")
        revision = analysis_revision(data)
        options = dict(enabled=True, template="{text}", prefix="", ends=False, color=[1, 0, 0],
                       characters={"S001": "Éléonore"})
        plan = marker_plan(data, {"sentence": options}, "project", lambda time: round(time * 100),
                           0.35, True, revision=revision)
        self.assertGreater(len(plan), 1)
        self.assertEqual(" ".join(row["name"].split(" | ", 1)[1] for row in plan), text)
        for row in plan:
            self.assertTrue(row["name"].startswith("Éléonore | "))
            self.assertLessEqual(len(row["name"].encode("utf-8")), 63)
            self.assertEqual(row["analysis_revision"], revision)
            self.assertIs(source_sentence(data, row["source_id"]), sentence)
            self.assertEqual(row["frame"], round(row["start_seconds"] * 100))
        self.assertNotEqual(analysis_revision(dict(data, audio_sha256="new")), revision)
        with self.assertRaises(ValueError):
            source_sentence(data, "S001/W999")

    def test_long_script_caption_splits_at_aligned_whole_words(self):
        text = "The café was completely empty until a friendly visitor walked through the front door."
        parts = text.split()
        words = [dict(id=f"W{i}", start_time=i / 10, end_time=(i + 1) / 10)
                 for i in range(len(parts))]
        data = dict(words=words, sentences=[
            dict(id="S001", text=text, start_time=0, end_time=len(parts) / 10,
                 word_ids=[word["id"] for word in words]),
        ])
        options = dict(enabled=True, template="{text}", prefix="", ends=False, color=[1, 0, 0])
        plan = marker_plan(data, {"sentence": options}, "project", lambda time: round(time * 100), 0.35, True)
        self.assertEqual(" ".join(row["name"] for row in plan), text)
        self.assertGreater(len(plan), 1)
        consumed = 0
        for row in plan:
            self.assertLessEqual(len(row["name"].encode()), 63)
            self.assertEqual(row["frame"], consumed * 10)
            consumed += len(row["name"].split())

    def test_script_marker_at_first_word_after_pause_without_punctuation(self):
        data = dict(sentences=[
            dict(id="S001", text="Wait for me.", start_time=0, end_time=1, word_ids=["W1", "W2", "W3"]),
        ], words=[
            dict(id="W1", start_time=0, end_time=0.25),
            dict(id="W2", start_time=0.5, end_time=0.62),
            dict(id="W3", start_time=0.64, end_time=1),
        ])
        options = dict(enabled=True, template="{text}", prefix="", ends=False, color=[1, 0, 0])
        plan = marker_plan(data, {"sentence": options}, "project", lambda time: round(time * 24), 0.35, True)
        self.assertEqual([(row["name"], row["frame"]) for row in plan], [("Wait", 0), ("for me.", 12)])
        plan = marker_plan(data, {"sentence": options}, "project", int, 0.35, True, script_pause=0.3)
        self.assertEqual([row["name"] for row in plan], ["Wait for me."])

    def test_marker_categories_each_produce_only_their_own_records(self):
        categories = {"scene": "scenes", "sentence": "sentences", "pause": "pauses", "beat": "beats"}
        record = dict(id="entry", start_time=1, end_time=2, duration=1)
        data = {group: [record] for group in categories.values()}
        for selected in categories:
            with self.subTest(category=selected):
                options = {key: dict(enabled=key == selected, template="{id}", prefix="",
                                     ends=False, color=[0.5, 0.5, 0.5]) for key in categories}
                plan = marker_plan(data, options, "project", int, 0.35, False)
                self.assertEqual([row["category"] for row in plan], [selected])

    def test_category_controls_fps_and_stable_names(self):
        options = dict(enabled=True, template="{id} {text}", prefix="", ends=False, color=[1, 0, 0])
        categories = {"scene": dict(options, enabled=False), "pause": options}
        result = {"scenes": [dict(id="SC001", start_time=0, end_time=4)],
                  "pauses": [dict(id="P001", start_time=1, end_time=2.5, duration=1.5)]}

        def to_frame(seconds):
            return frame_at(seconds, 10, 30, 1.001, 0.5, 0)

        plan = marker_plan(result, categories, "project", to_frame, 0.35, False)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["id"], "pause/P001/start")
        self.assertEqual(plan[0]["frame"], 55)
        self.assertEqual(plan, marker_plan(result, categories, "project", to_frame, 0.35, False))
        self.assertEqual(marker_plan(result, categories, "project", to_frame, 1.6, False), [])

    def test_clean_caption_uses_full_native_limit(self):
        options = dict(enabled=True, template="{text}", prefix="", ends=False, color=[1, 0, 0])
        caption = "é" * 40
        data = dict(scenes=[dict(id="SC001", narration=caption, start_time=0, end_time=3)],
                    pauses=[dict(id="P001", start_time=1, end_time=2, duration=1)])
        storyboard = marker_plan(data, {"scene": options}, "project", int, 0.35, False)[0]
        self.assertEqual(storyboard["caption"], caption)
        self.assertEqual(len(storyboard["name"].encode()), 62)
        self.assertNotIn("ATI:", storyboard["name"])

    def test_corrections_update_scene_bounds(self):
        result = dict(sentences=[dict(id="S001", start_time=0, end_time=1)],
                      scenes=[dict(id="SC001", linked_sentence_ids=["S001"])], beats=[], pauses=[])
        corrected = apply_corrections(deepcopy(result), {"S001": {"start_time": 0.2, "end_time": 0.9}})
        self.assertEqual(corrected["scenes"][0]["start_time"], 0.2)
        self.assertEqual(corrected["scenes"][0]["end_time"], 0.9)
        with self.assertRaises(ValueError):
            validate_timing(1, 0, 2)
