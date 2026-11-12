"""Shared script normalization for Blender preflight and the audio worker."""

import re
import unicodedata

SMALL_NUMBERS = "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN FOURTEEN FIFTEEN SIXTEEN SEVENTEEN EIGHTEEN NINETEEN".split()
TENS = "TWENTY THIRTY FORTY FIFTY SIXTY SEVENTY EIGHTY NINETY".split()
NUMBER_SCALES = ((10**9, "BILLION"), (10**6, "MILLION"), (1000, "THOUSAND"), (100, "HUNDRED"))
SCRIPT_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
SCRIPT_REFERENCE = re.compile(r'https?://[^\s<>"“”\[\]]+|\bid[0-9]{6,}\b', re.I)


def remove_script_references(text):
    def punctuation(match):
        # A link may be followed by punctuation belonging to the sentence.
        return re.search(r"[.,!?;:)]*$", match[0])[0]

    cleaned, removed = SCRIPT_REFERENCE.subn(punctuation, text)
    if removed:
        cleaned = re.sub(r"\(\s*\)|\[\s*\]", "", cleaned)
        cleaned = re.sub(r"[^\S\n]+([,.!?;:])", r"\1", cleaned)
    return cleaned, removed


def normalize_word(text):
    text = unicodedata.normalize("NFKD", text.replace("’", "'"))
    return "".join(character for character in text if not unicodedata.combining(character)).upper()


def tokens(text):
    return re.findall(r"[A-Z]+(?:'[A-Z]+)*|\d+", normalize_word(text), re.ASCII)


def cardinal_words(number):
    for scale, label in NUMBER_SCALES:
        if number >= scale:
            count, remainder = divmod(number, scale)
            tail = cardinal_words(remainder) if remainder else []
            return [*cardinal_words(count), label, *tail]
    if number < 20:
        return [SMALL_NUMBERS[number]]
    tens, units = divmod(number, 10)
    return [TENS[tens - 2], *([SMALL_NUMBERS[units]] if units else [])]


def spoken_words(token):
    if not token.isascii() or not token.isdecimal():
        return [token]
    if token == "911" or len(token) > 12 or len(token) > 1 and token.startswith("0"):
        return [SMALL_NUMBERS[int(digit)] for digit in token]
    return cardinal_words(int(token))


def script_word_label(word):
    normalized = normalize_word(word)
    if not re.fullmatch(r"[A-Z]+(?:'[A-Z]+)*|[0-9]+", normalized):
        return None
    return normalized, "|".join(spoken_words(normalized))


def script_issues(story):
    issues = {}
    for line_number, line in enumerate(story.splitlines(), 1):
        cleaned, _ = remove_script_references(line)
        for word in SCRIPT_WORD.findall(cleaned):
            if script_word_label(word) is None:
                issues.setdefault(word, []).append(line_number)
    return issues


def script_issue_report(issues):
    return "\n".join(
        f"{word}  |  {len(lines)} occurrence(s)  |  narration line(s) {', '.join(map(str, dict.fromkeys(lines)))}"
        for word, lines in issues.items()
    )


