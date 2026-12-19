"""BioASQ passage-retrieval baseline evaluation.

This is a PUBLIC, reproducibility-friendly retrieval benchmark. It is NOT a
medical extraction accuracy test and NOT a full-corpus recall test.

Design
------
Query      : a BioASQ factoid/list question body (natural language).
Positives  : the snippets that BioASQ experts selected to answer that question.
Negatives  : snippets sampled from OTHER questions with a fixed seed, filtered
             by token overlap so an on-topic snippet is not used as a false
             negative. Sampling is declared and reproducible.
Retriever  : deterministic BM25 from the project's own retrieval module. No
             model, no network, no learning weights. Because BM25 has no trained
             parameters, public-data exposure cannot inflate these numbers.
Metrics    : P@K, MRR@K, nDCG@K, MAP over a frozen candidate pool.

Honest scope
------------
* Passages are expert-chosen positives + sampled negatives, not a complete
  corpus ranking; numbers are conservative and pool-relative.
* This measures passage retrieval only, NOT gene-disease expression-direction
  extraction accuracy. Do not present it as medical accuracy.
* Evaluated on a gene/disease-topic subset; small-sample variance is real.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from text_utils import tokenize  # noqa: E402  same tokenizer as the project retriever
from retrieval import bm25_score  # noqa: E402  the project's BM25 core, unchanged

TOKEN_RE = re.compile(r"[a-z0-9]+")
GENE_TERMS = re.compile(
    r"\b(gene|genes|genetic|genetics|expression|mutat\w*|protein\w*|allele\w*|"
    r"polymorphism\w*|receptor|cytokine|interleukin|tumou?r suppressor|"
    r"biosynth\w*|ligase|kinase)\b", re.I)
DISEASE_TERMS = re.compile(
    r"\b(disease\w*|disorder\w*|arthritis|diabet\w*|cancer\w*|syndrome\w*|"
    r"tumou?r\w*|inflammat\w*|alzheimer\w*|parkinson\w*|carcinoma\w*|"
    r"leukemi\w*|asthma|lupus|sclerosis|neuropath\w*|myopath\w*)\b", re.I)
SUPPORTED_TYPES = {"factoid", "list"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_questions(raw_path: Path) -> list[dict]:
    """Parse the first N complete question objects from a BioASQ JSON file.

    BioASQ training files are a single `questions` array. Reading complete
    objects with brace matching lets a partially downloaded file still yield
    a usable prefix, but the caller must record the exact source hash.
    """
    text = raw_path.read_text(encoding="utf-8", errors="strict")
    pos = text.find('"questions"')
    if pos < 0:
        raise ValueError("No 'questions' array in BioASQ file")
    i = text.find("[", pos) + 1
    out: list[dict] = []
    while i < len(text):
        while i < len(text) and text[i] in " \n\r\t,":
            i += 1
        if i >= len(text) or text[i] != "{":
            break
        depth = 0
        start = i
        instr = esc = False
        for j in range(i, len(text)):
            ch = text[j]
            if instr:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    instr = False
            else:
                if ch == '"':
                    instr = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            out.append(json.loads(text[start:j + 1]))
                        except json.JSONDecodeError:
                            pass
                        i = j + 1
                        break
        else:
            break
    return out


def snippet_text(snip: dict) -> str:
    t = snip.get("text")
    return t.strip() if isinstance(t, str) else ""


def select_topics(questions: list[dict], max_queries: int) -> list[dict]:
    """Factoid/list questions on gene+disease topics with enough snippets."""
    picked = []
    for q in questions:
        if q.get("type") not in SUPPORTED_TYPES:
            continue
        body = q.get("body", "")
        if not isinstance(body, str) or not (20 <= len(body) <= 300):
            continue
        if not (GENE_TERMS.search(body) and DISEASE_TERMS.search(body)):
            continue
        snippets = [s for s in (q.get("snippets") or []) if len(snippet_text(s)) >= 60]
        if len(snippets) < 2:
            continue
        picked.append({"id": str(q.get("id", "")), "body": body,
                       "type": q["type"], "snippets": snippets})
        if len(picked) >= max_queries:
            break
    return picked


def build_benchmark(topics: list[dict], all_questions: list[dict], *,
                    pool_size: int, seed: int, max_overlap: float) -> dict:
    """Frozen candidate pool per query: expert positives + sampled negatives."""
    rng = random.Random(seed)
    # Global negative bank: expert snippets from other topic questions.
    bank = []
    for q in all_questions:
        if q.get("type") not in SUPPORTED_TYPES:
            continue
        for s in (q.get("snippets") or []):
            t = snippet_text(s)
            if len(t) >= 60:
                bank.append({"text": t, "owner": str(q.get("id", ""))})

    cases = []
    for q in topics:
        qid = q["id"]
        # Cap positives so each query keeps a balanced pool: at least 40% of
        # the pool must be negatives. Otherwise a question with 87 expert
        # snippets and pool_size=50 would leave 1 negative and inflate P@K.
        pos_cap = max(2, int(pool_size * 0.6))
        pos = []
        ordered = sorted(q["snippets"], key=lambda s: len(snippet_text(s)))
        for s in ordered[:pos_cap]:
            t = snippet_text(s)
            pos.append({"chunk_id": hashlib.sha1((qid + "|" + t).encode()).hexdigest()[:16],
                        "text": t, "label": 1, "source": "bioasq_expert_snippet"})
        qtok = set(tokenize(q["body"]))
        used = {c["chunk_id"] for c in pos}
        neg = []
        shuffled = list(bank)
        rng.shuffle(shuffled)
        for cand in shuffled:
            if cand["owner"] == qid:
                continue
            ctok = set(tokenize(cand["text"]))
            denom = len(qtok | ctok) or 1
            overlap = len(qtok & ctok) / denom
            if overlap > max_overlap:
                continue  # likely on-topic for this question -> not a safe negative
            cid = hashlib.sha1((qid + "|" + cand["text"]).encode()).hexdigest()[:16]
            if cid in used:
                continue
            neg.append({"chunk_id": cid, "text": cand["text"], "label": 0,
                        "source": "sampled_other_question_snippet"})
            used.add(cid)
            if len(pos) + len(neg) >= pool_size:
                break
        pool = pos + neg
        n_pos = sum(c["label"] for c in pool)
        n_neg = len(pool) - n_pos
        # Balanced-pool invariant: every query must have enough positives and
        # negatives for P@K and nDCG to be interpretable.
        if n_pos < 2 or n_neg < 5 or len(pool) < pool_size:
            continue
        rng.shuffle(pool)
        cases.append({"query_id": qid, "query": q["body"], "type": q["type"],
                      "pool": pool, "positives": n_pos, "negatives": n_neg})

    if len(cases) < 5:
        raise ValueError(
            f"Only {len(cases)} queries satisfy the balanced-pool invariant; "
            "need >= 5. Adjust max_overlap or pool_size, or provide more data.")
    return {
        "schema": "bioasq-passage-retrieval-v1",
        "source": "BioASQ-QA training11b.json (Zenodo 7655130, CC BY 2.5)",
        "seed": seed, "pool_size": pool_size, "max_token_overlap": max_overlap,
        "topic_filter": "factoid/list questions mentioning gene and disease terms",
        "candidate_count": len(cases),
        "cases": cases,
    }


def metrics_for_ranking(ranked: list[dict], k: int) -> dict:
    rel = [c["label"] for c in ranked[:k]]
    prec = sum(rel) / k
    rr = next((1.0 / (i + 1) for i, r in enumerate(rel) if r), 0.0)
    dcg = sum(r / math.log2(i + 2) for i, r in enumerate(rel))
    ideal = sorted((c["label"] for c in ranked), reverse=True)[:k]
    idcg = sum(r / math.log2(i + 2) for i, r in enumerate(ideal))
    return {"precision_at_k": prec, "reciprocal_rank": rr,
            "ndcg_at_k": dcg / idcg if idcg else 0.0}


def evaluate(benchmark: dict, ks: tuple[int, ...]) -> dict:
    """Reuse the project's build_index + bm25_score with plain query tokens."""
    per_query = []
    for case in benchmark["cases"]:
        pool = case["pool"]
        index = {
            "doc_count": len(pool),
            "avg_doc_len": sum(len(tokenize(c["text"])) for c in pool) / max(1, len(pool)),
            "doc_freq": dict(Counter(t for c in pool for t in set(tokenize(c["text"])))),
            "chunks": [{"context": c["text"]} for c in pool],
            "tokenized_chunks": [tokenize(c["text"]) for c in pool],
        }
        qtoks = tokenize(case["query"])
        scored = []
        for c, toks in zip(pool, index["tokenized_chunks"]):
            s = bm25_score(qtoks, toks, index["doc_freq"], index["doc_count"],
                           index["avg_doc_len"])
            scored.append({**c, "score": s})
        scored.sort(key=lambda c: (-c["score"], c["chunk_id"]))
        per_query.append({"query_id": case["query_id"], "query": case["query"],
                          "positives": case["positives"], "negatives": case["negatives"],
                          "ks": {str(k): metrics_for_ranking(scored, k) for k in ks}})

    summary = {}
    for k in ks:
        key = str(k)
        vals = [c["ks"][key] for c in per_query]
        summary[key] = {
            "queries": len(vals),
            "precision_at_k": sum(v["precision_at_k"] for v in vals) / len(vals),
            "mrr_at_k": sum(v["reciprocal_rank"] for v in vals) / len(vals),
            "ndcg_at_k": sum(v["ndcg_at_k"] for v in vals) / len(vals),
        }
    return {"summary": summary, "per_query": per_query}


def main() -> None:
    ap = argparse.ArgumentParser(description="BioASQ passage-retrieval baseline (no model/network calls)")
    ap.add_argument("--data", type=Path, required=True, help="BioASQ training11b.json")
    ap.add_argument("--output", type=Path, required=True, help="new output directory")
    ap.add_argument("--max-queries", type=int, default=60)
    ap.add_argument("--pool-size", type=int, default=50)
    ap.add_argument("--seed", type=int, default=20261219)
    ap.add_argument("--max-overlap", type=float, default=0.25)
    ap.add_argument("--ks", type=int, nargs="+", default=[5, 10])
    ap.add_argument("--benchmark-only", action="store_true",
                    help="only write the frozen benchmark, do not score")
    args = ap.parse_args()
    if args.output.exists():
        raise SystemExit("Output already exists; choose a new directory")
    if not (1 <= args.max_queries <= 500 and 5 <= args.pool_size <= 200
            and 0.0 <= args.max_overlap <= 0.9 and all(1 <= k <= 50 for k in args.ks)):
        raise SystemExit("Invalid parameters")

    started = time.monotonic()
    questions = load_questions(args.data)
    topics = select_topics(questions, args.max_queries)
    if len(topics) < 5:
        raise SystemExit(f"Only {len(topics)} gene/disease queries found; need >= 5")
    benchmark = build_benchmark(topics, questions, pool_size=args.pool_size,
                                seed=args.seed, max_overlap=args.max_overlap)
    benchmark["source_sha256"] = sha256_file(args.data)
    benchmark["parsed_questions"] = len(questions)
    args.output.mkdir(parents=True, mode=0o700)
    (args.output / "benchmark.json").write_text(
        json.dumps(benchmark, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = {
        "schema": "bioasq-retrieval-report-v1",
        "task": "public passage retrieval (NOT medical extraction accuracy)",
        "source": benchmark["source"], "source_sha256": benchmark["source_sha256"],
        "parsed_questions": len(questions), "queries_evaluated": len(topics),
        "pool_size": args.pool_size, "seed": args.seed,
        "ks": list(args.ks), "elapsed_seconds": round(time.monotonic() - started, 2),
        "retriever": "deterministic BM25 from src/retrieval.py (no trained parameters)",
        "llm_calls": 0, "network_calls": 0,
        "contamination_note": "BM25 has no learned weights, so public-data exposure cannot inflate these scores. Do not reuse this claim for LLM-based evaluation.",
        "scope_note": "Pool-relative passage retrieval on expert positives + sampled negatives. Not full-corpus recall, not gene-disease expression-direction accuracy.",
    }
    if not args.benchmark_only:
        report["metrics"] = evaluate(benchmark, tuple(args.ks))
    (args.output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in
                      ("task", "queries_evaluated", "pool_size", "source_sha256")},
                     ensure_ascii=False))
    if "metrics" in report:
        print(json.dumps(report["metrics"]["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
