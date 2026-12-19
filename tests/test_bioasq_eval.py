"""Tests for the public BioASQ passage-retrieval baseline."""
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import bioasq_retrieval_eval as mod  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "bioasq_mini.json"


def test_metrics_math():
    ranked = [{"label": 1}, {"label": 0}, {"label": 1}, {"label": 0}, {"label": 0}]
    m = mod.metrics_for_ranking(ranked, 5)
    assert m["precision_at_k"] == pytest.approx(2 / 5)
    assert m["reciprocal_rank"] == 1.0
    dcg = 1 / math.log2(2) + 1 / math.log2(4)
    idcg = 1 / math.log2(2) + 1 / math.log2(3)
    assert m["ndcg_at_k"] == pytest.approx(dcg / idcg)


def test_load_questions_from_prefix(tmp_path):
    # A truncated BioASQ-style array still yields the complete objects.
    data = ('{"questions": ['
            '{"id":"a","type":"factoid","body":"What gene causes X disease?",'
            '"snippets":[{"text":"' + "A" * 80 + '"}]},'
            '{"id":"b","type":"list","body":"truncated')
    p = tmp_path / "partial.json"
    p.write_text(data, encoding="utf-8")
    qs = mod.load_questions(p)
    assert len(qs) == 1
    assert qs[0]["id"] == "a"


def _real_benchmark():
    qs = mod.load_questions(FIXTURE)
    topics = mod.select_topics(qs, 8)
    return mod.build_benchmark(topics, qs, pool_size=30, seed=7, max_overlap=0.25)


def test_benchmark_balanced_pool_and_reproducible():
    b1 = _real_benchmark()
    b2 = _real_benchmark()
    assert b1 == b2  # fixed seed reproducible
    assert len(b1["cases"]) >= 5
    for case in b1["cases"]:
        assert case["positives"] >= 2
        assert case["negatives"] >= 5
        assert len(case["pool"]) == 30
        assert all(c["label"] in (0, 1) for c in case["pool"])
        assert all(c["source"] == "bioasq_expert_snippet" for c in case["pool"] if c["label"] == 1)
        assert all(c["source"] == "sampled_other_question_snippet" for c in case["pool"] if c["label"] == 0)


def test_evaluate_runs_and_bounds():
    b = _real_benchmark()
    report = mod.evaluate(b, (5, 10))
    for k in (5, 10):
        s = report["summary"][str(k)]
        assert s["queries"] == len(b["cases"])
        for metric in ("precision_at_k", "mrr_at_k", "ndcg_at_k"):
            assert 0.0 <= s[metric] <= 1.0


def test_build_rejects_too_few_queries():
    qs = [{"id": "only1", "type": "factoid", "body": "Which gene causes this disease?",
           "snippets": [{"text": "x" * 80}]}]
    with pytest.raises(ValueError):
        mod.build_benchmark(qs, qs, pool_size=20, seed=1, max_overlap=0.25)
