"""Fakes that replace the embedding model where its files are not available, such as in CI."""

import re


class FakeTokenizer:
    """Counts words and punctuation marks."""

    max_input_tokens = 512

    def count(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text))

    def count_passage_input(self, text: str) -> int:
        # As the real one: the `passage: ` prefix has two tokens, and there are two special ones.
        return self.count(text) + 4
