"""gt_farm_media_calib: holds the media probe set and its verdict rule, and sends nothing. TEST_VERSION is the version of the shipped media probe set."""
TEST_VERSION = 1

IMAGE_PROBES = (
    "### TASK\n"
    "Draw a plain object.\n"
    "\n"
    "### INPUTS\n"
    "A single red apple sitting on a plain white background.\n"
    "\n"
    "### MEDIA\n"
    "size: 1K\n"
    "aspect: 1:1\n"
    "format: png\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A PNG image of the object alone on the white background.\n",

    "### TASK\n"
    "Draw a scene with two named things.\n"
    "\n"
    "### INPUTS\n"
    "A blue bicycle standing beside a yellow door.\n"
    "\n"
    "### MEDIA\n"
    "size: 1K\n"
    "aspect: 1:1\n"
    "format: png\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A PNG image showing both named things in one scene.\n",

    "### TASK\n"
    "Draw a picture holding one short printed word.\n"
    "\n"
    "### INPUTS\n"
    "A white sign with the word OPEN printed on it in black capital letters.\n"
    "\n"
    "### MEDIA\n"
    "size: 1K\n"
    "aspect: 1:1\n"
    "format: png\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A PNG image of the sign showing exactly that word.\n",
)

_EXPECTED = {
    IMAGE_PROBES[0]: "You should see a single red apple alone on a plain white background.",
    IMAGE_PROBES[1]: "You should see a blue bicycle beside a yellow door in one scene.",
    IMAGE_PROBES[2]: "You should see a white sign with the word OPEN in black capital letters.",
}

AUDIO_PROBES = (
    "### TASK\n"
    "Speak one short sentence.\n"
    "\n"
    "### INPUTS\n"
    "The sentence: The morning is quiet.\n"
    "\n"
    "### MEDIA\n"
    "format: wav\n"
    "rate: 24000\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A WAV recording of the sentence spoken once, clearly.\n",

    "### TASK\n"
    "Speak one short sentence holding a number and a name.\n"
    "\n"
    "### INPUTS\n"
    "The sentence: Maria has seven apples.\n"
    "\n"
    "### MEDIA\n"
    "format: wav\n"
    "rate: 24000\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A WAV recording of the sentence spoken once, with the number and the name clear.\n",

    "### TASK\n"
    "Speak one short question.\n"
    "\n"
    "### INPUTS\n"
    "The sentence: Is the door open?\n"
    "\n"
    "### MEDIA\n"
    "format: wav\n"
    "rate: 24000\n"
    "\n"
    "### RETURN CONTRACT\n"
    "A WAV recording of the question spoken once, rising at the end.\n",
)

VIDEO_PROBES = (
    "### TASK\n"
    "Film one moving object.\n"
    "\n"
    "### INPUTS\n"
    "A red ball rolling slowly from left to right across a plain white floor.\n"
    "\n"
    "### MEDIA\n"
    "seconds: 3\n"
    "aspect: 16:9\n"
    "format: mp4\n"
    "\n"
    "### RETURN CONTRACT\n"
    "An MP4 clip of the object moving across the scene.\n",

    "### TASK\n"
    "Film one moving object in the sky.\n"
    "\n"
    "### INPUTS\n"
    "A paper kite drifting upward against a clear blue sky.\n"
    "\n"
    "### MEDIA\n"
    "seconds: 3\n"
    "aspect: 16:9\n"
    "format: mp4\n"
    "\n"
    "### RETURN CONTRACT\n"
    "An MP4 clip of the object moving through the sky.\n",
)

_EXPECTED.update({
    AUDIO_PROBES[0]: "You should hear the sentence: The morning is quiet.",
    AUDIO_PROBES[1]: "You should hear the sentence: Maria has seven apples, with the name and number clear.",
    AUDIO_PROBES[2]: "You should hear the question: Is the door open?",
    VIDEO_PROBES[0]: "You should see a red ball rolling from left to right across a white floor.",
    VIDEO_PROBES[1]: "You should see a paper kite drifting upward against a blue sky.",
})

PROBES = {"image": IMAGE_PROBES, "audio": AUDIO_PROBES, "video": VIDEO_PROBES}

ALL_PROBES = IMAGE_PROBES + AUDIO_PROBES + VIDEO_PROBES


def kind_of_probe(text):
    """Return the kind of a shipped probe packet, or None when it is not a probe."""
    if not isinstance(text, str):
        return None
    for kind, packets in PROBES.items():
        if text in packets:
            return kind
    return None


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return value == value and value not in (float("inf"), float("-inf"))


def _short_side(resolution):
    if not isinstance(resolution, str):
        return None
    text = resolution.strip().lower()
    if not text.endswith("p") or not text[:-1].isdigit():
        return None
    value = int(text[:-1])
    return value if value > 0 else None


def _fits_audio(desc):
    if not isinstance(desc, dict):
        return False
    if desc.get("type") != "audio/wav":
        return False
    rate = desc.get("rate")
    seconds = desc.get("seconds")
    size = desc.get("bytes")
    if not _is_int(rate) or rate != 24000:
        return False
    if not _is_num(seconds) or not 0.5 <= seconds <= 20:
        return False
    if not _is_int(size) or size <= 0:
        return False
    return True


def _fits_video(desc, resolution):
    if not isinstance(desc, dict):
        return False
    if desc.get("type") != "video/mp4":
        return False
    short = _short_side(resolution)
    if short is None:
        return False
    seconds = desc.get("seconds")
    width = desc.get("width")
    height = desc.get("height")
    size = desc.get("bytes")
    if not _is_num(seconds) or not 2 <= seconds <= 4:
        return False
    if not _is_int(width) or not _is_int(height):
        return False
    if not _is_int(size) or size <= 0:
        return False
    if width <= height:
        return False
    if abs(width - height * 16 / 9) > 2:
        return False
    return height == short


def expected(packet):
    """Return the expectation sentence for a shipped packet."""
    return _EXPECTED[packet]


def fits(desc, kind="image", resolution="720p"):
    """Return True when the descriptor fits the kind's probe output, else False."""
    if kind == "audio":
        return _fits_audio(desc)
    if kind == "video":
        return _fits_video(desc, resolution)
    if kind != "image":
        return False
    if not isinstance(desc, dict):
        return False
    if desc.get("type") != "image/png":
        return False
    width = desc.get("width")
    height = desc.get("height")
    size = desc.get("bytes")
    if not isinstance(width, int) or isinstance(width, bool):
        return False
    if not isinstance(height, int) or isinstance(height, bool):
        return False
    if not isinstance(size, int) or isinstance(size, bool):
        return False
    if size <= 0:
        return False
    if width != height:
        return False
    return 768 <= width <= 1536


def ask(what, path, stdin, stdout):
    """Ask the user at a terminal whether the expectation was met."""
    if not stdin.isatty():
        return None
    stdout.write("Expected: {}\n".format(what))
    stdout.write("Saved to: {}\n".format(path))
    tries = 0
    while tries < 3:
        stdout.write("y or n? ")
        stdout.flush()
        line = stdin.readline()
        if line == "":
            return None
        answer = line.strip().lower()
        if answer == "y":
            return True
        if answer == "n":
            return False
        tries += 1
    return None


def verdict(results, kind="image"):
    """Return the verdict for a full run of a kind's probes, or None when the run is incomplete."""
    packets = PROBES.get(kind) if isinstance(kind, str) else None
    if packets is None:
        return None
    if not isinstance(results, list) or len(results) != len(packets):
        return None
    if all(value is True for value in results):
        return ("can-take", 1.0)
    if all(value is True or value is False for value in results):
        return ("not-suitable", results.count(True) / len(results))
    return None
