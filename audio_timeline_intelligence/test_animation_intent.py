import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from . import animation_intent


class AnimationIntentTests(unittest.TestCase):
    def test_sends_only_sentence_and_reuses_validated_cache(self):
        intent = dict(disposition="search", action="walk", emotion=None, motion_terms=["walking"])
        response = json.dumps(dict(stop_reason="end_turn", content=[
            dict(type="text", text=json.dumps(intent)),
        ])).encode()
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"):
            cache = Path(directory)
            with patch.object(animation_intent, "build_opener") as opener:
                opener.return_value.open.return_value = BytesIO(response)
                result = animation_intent.interpret("She walked.", "fixture-model", cache)
                request = opener.return_value.open.call_args.args[0]
                self.assertEqual(json.loads(request.data)["messages"], [{"role": "user", "content": "She walked."}])
                self.assertEqual(result, dict(intent, schema_version=1))
            with patch.object(animation_intent, "build_opener", side_effect=AssertionError("Unexpected HTTP request")):
                self.assertEqual(animation_intent.interpret("She walked.", "fixture-model", cache), result)

    def test_rejects_truncated_responses_and_unsafe_fields(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", ANTHROPIC_API_KEY="fixture"):
            with patch.object(animation_intent, "build_opener") as opener:
                opener.return_value.open.return_value = BytesIO(b'{"stop_reason":"max_tokens","content":[]}')
                with self.assertRaisesRegex(ValueError, "did not complete"):
                    animation_intent.interpret("She walked.", "fixture-model", Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])
        with self.assertRaises(ValueError):
            animation_intent.validate_intent(dict(disposition="search", action="walk", emotion=None,
                                                  motion_terms=["walk"], filepath="clip.fbx"))
