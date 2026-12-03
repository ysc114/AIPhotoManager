import numpy as np
import pytest

from tools.evaluate_visual_search import evaluate


class Encoder:
    def encode_batch(self, paths, progress_cb=None):
        return [np.array([1, 0]), np.array([0, 1])]

    def encode_text(self, texts):
        return np.array([[0.1, 0.7], [0.9, 0.4]])


def test_evaluation_compares_same_image_vectors_and_metrics():
    report = evaluate(Encoder(), ["cat", "dog"], [("猫", ["cat"])], k=1)
    assert report["summary"]["original"] == {"recall": 0.0, "ndcg": 0.0}
    assert report["summary"]["expanded"] == {"recall": 1.0, "ndcg": 1.0}


def test_evaluation_rejects_missing_relevance():
    with pytest.raises(ValueError, match="invalid relevant image"):
        evaluate(Encoder(), ["cat", "dog"], [("猫", ["outside"])])
