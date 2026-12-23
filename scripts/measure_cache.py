"""Shows why similarity alone cannot decide a cache hit: uv run python -m scripts.measure_cache"""

from fastembed import TextEmbedding

from gateway.cache import EMBEDDING_MODEL, meaningful_words
from scripts.cache_pairs import DIFFERENT, SAME

model = TextEmbedding(EMBEDDING_MODEL)


def similarity(first: str, second: str) -> float:
    first_vector, second_vector = model.embed([first, second])
    return float(first_vector @ second_vector)


def count_hits(pairs: list[tuple[str, str]], threshold: float, check_words: bool) -> int:
    hits = 0
    for first, second in pairs:
        same_words = meaningful_words(first) == meaningful_words(second)
        if similarity(first, second) >= threshold and (same_words or not check_words):
            hits += 1
    return hits


print("threshold | check      | correct hits | wrong answers")
for threshold in (0.90, 0.95, 0.98):
    for check_words in (False, True):
        correct = count_hits(SAME, threshold, check_words)
        wrong = count_hits(DIFFERENT, threshold, check_words)
        check = "with words" if check_words else "similarity"
        print(
            f"{threshold:9.2f} | {check} | {correct:4d} of {len(SAME):2d}   | {wrong:4d} of {len(DIFFERENT)}"
        )
