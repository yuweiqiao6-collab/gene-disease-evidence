"""Generate predictions for a frozen annotation set; never calls a model by default.

Usage:
  python scripts/predict_frozen.py --annotations PATH --output DIR            # plan only
  python scripts/predict_frozen.py --annotations PATH --output DIR --dry-run  # offline path check
  python scripts/predict_frozen.py --annotations PATH --output DIR --execute --allow-external
"""
import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from io_utils import write_json, write_jsonl
from llm_client import LLMClient
from validators import ground_result
from baseline import PROFILE as BASELINE_PROFILE, bind_primary_source, assess
from config import get_llm_settings


def read_cases(path):
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
    ids = [r['case_id'] for r in rows]
    if len(ids) != len(set(ids)):
        raise ValueError('Duplicate case_id in annotations')
    for row in rows:
        digest = hashlib.sha256(row['context'].encode()).hexdigest()
        if row.get('context_sha256') != digest:
            raise ValueError('Context hash mismatch: ' + row['case_id'])
    return rows


def plan(cases, max_output_tokens):
    settings = get_llm_settings()
    return {
        'execute': False,
        'case_count': len(cases),
        'provider_host': urlsplit(str(settings['base_url'])).hostname,
        'model': settings['model'],
        'credentials_present': bool(settings['api_key']),
        'task_profile': BASELINE_PROFILE,
        'max_output_tokens': max_output_tokens,
        'automatic_retries': 0,
        'truncated_input': False,
        'note': 'Plan only. Execution needs --execute --allow-external and may incur provider charges.',
    }


def predict(cases, output, *, execute=False, allow_external=False, dry_run=False, max_output_tokens=2048):
    report = plan(cases, max_output_tokens)
    if not execute and not dry_run:
        output.mkdir(parents=True, exist_ok=True)
        write_json(output / 'plan.json', report)
        return report
    if execute and dry_run:
        raise ValueError('Choose either --execute or --dry-run, not both')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output directory is not empty; choose a new directory')
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if dry_run:
        rows = [dict(case_id=c['case_id'], paper_id=c['paper_id'],
                     context_sha256=c['context_sha256'], complete=True,
                     relations=[], retrieved=True, extraction_performed=True,
                     rejected_quotes=0, truncated_input=False) for c in cases]
        write_jsonl(output / 'predictions.jsonl', rows)
        report.update(execute=False, dry_run=True, actual_requests=0,
                      note='Offline path check only; these are empty predictions, not model results.')
        write_json(output / 'report.json', report)
        return report
    if not allow_external:
        raise ValueError('Execution requires --allow-external; frozen abstracts will be sent and billing may apply')
    if not report['credentials_present'] or not report['model']:
        raise ValueError('Configure the model locally first')
    with (output / 'execution.started').open('x') as marker:
        marker.write('Explicitly authorized frozen-set prediction\n')
    client = LLMClient(allow_fallback=False, max_output_tokens=max_output_tokens,
                       task_profile=BASELINE_PROFILE)
    started = time.monotonic()
    predictions = []
    for case in cases:
        chunk = {'chunk_id': case['case_id'], 'paper_id': case['paper_id'],
                 'title': case.get('title', ''), 'source_location': case['paper_id'],
                 'source_type': 'pubmed_abstract', 'context': case['context']}
        before = client.failure_count
        results = client.extract(case['gene'], case['disease'], chunk)
        grounded, rejected = [], 0
        for result in results:
            bound = bind_primary_source(result.to_dict(), chunk)
            row = ground_result(result.to_dict(), bound, case['gene'], case['disease']) if bound else None
            if row is None:
                rejected += 1
                continue
            row['source_context'] = case['context']
            row['task_profile'] = BASELINE_PROFILE
            row['context_segments'] = chunk.get('context_segments', [])
            grounded.append(assess(row))
        predictions.append({
            'case_id': case['case_id'], 'paper_id': case['paper_id'],
            'context_sha256': case['context_sha256'],
            'complete': client.failure_count == before and rejected == 0,
            'relations': grounded, 'retrieved': True, 'extraction_performed': True,
            'rejected_quotes': rejected, 'truncated_input': False,
        })
        write_jsonl(output / 'predictions.jsonl', predictions)
    report.update(execute=True, dry_run=False, elapsed_seconds=round(time.monotonic() - started, 3),
                  actual_requests=client.request_count, failed_requests=client.failure_count,
                  usage=client.usage, response_models=sorted(client.response_models),
                  note='Predictions for a frozen development set; not a medical accuracy result by itself.')
    write_json(output / 'report.json', report)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Frozen-set predictions with explicit external opt-in')
    parser.add_argument('--annotations', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--allow-external', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--max-output-tokens', type=int, default=2048)
    args = parser.parse_args()
    if not 1 <= args.max_output_tokens <= 2048:
        parser.error('max output tokens must be 1..2048')
    report = predict(read_cases(args.annotations), args.output,
                     execute=args.execute, allow_external=args.allow_external,
                     dry_run=args.dry_run, max_output_tokens=args.max_output_tokens)
    print(json.dumps(report, ensure_ascii=False, indent=2))
