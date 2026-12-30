"""Word frequency counting."""


def top_words(text, n):
    """Return the `n` most frequent words of `text` as a list of (word, count) tuples.

    Rules:
      * Words are lower-cased.
      * A word is a run of the letters a-z (after lower-casing), optionally with
        single apostrophes inside it, so "don't" is one word. A leading or trailing
        apostrophe is not part of the word ("'word'" is the word "word").
      * Every other character separates words.
      * Most frequent first; words with the same count are in alphabetical order.
      * `n <= 0` gives []. With fewer than `n` distinct words, all of them are returned.
    """
    raise NotImplementedError("top_words is not written yet")
