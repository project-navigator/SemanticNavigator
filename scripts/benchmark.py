"""Evaluate RU -> C# retrieval on two independent, pinned corpus slices."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
import zipfile

from evaluate import Engine, ROOT, metrics, percentile

HUMANIZER = '4574b93883bf48e3f0f3bca73297054537317ab2'
DATASET = ROOT / 'evaluation/benchmark-ru.json'


def prepare_medium(repo, dest):
    archive = subprocess.check_output(['git', '-C', str(repo), 'archive', '--format=zip', HUMANIZER + ':src/Humanizer'])
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        for name in files.namelist():
            path = Path(name)
            if path.suffix == '.cs' and str(path.parent) in {'.', 'Bytes', 'Inflections', 'Truncation', 'Transformer'}:
                target = dest / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files.read(name))


def ranked_ids(matches, labels):
    ranked = []
    for m in matches:
        prefix = m['relativePath'].replace(os.sep, '/') + '#' + m['symbolName'] + '@'
        identifier = next((label for label in labels if label.startswith(prefix)
                           and m['startLine'] <= int(label[len(prefix):]) <= m['endLine']), None)
        ranked.append(identifier or f"{prefix}{m['startLine']}-{m['endLine']}")
    return ranked


def audit_boundaries(storage, workspace, rows):
    ranges = json.loads((ROOT / 'evaluation/method-ranges.json').read_text())
    labels = sorted({label for row in rows for label in row['relevant']})
    misses = []
    with sqlite3.connect(storage / 'semantic_index.db') as db:
        for label in labels:
            path, target = label.split('#')
            symbol = target.rsplit('@', 1)[0]
            exact = db.execute('SELECT 1 FROM chunks WHERE file_path=? AND symbol_name=? '
                               'AND start_line=? AND end_line=?',
                               (str(workspace / path), symbol, *ranges[label])).fetchone()
            if not exact:
                misses.append(label)
    return {'methods': len(labels), 'exactRanges': len(labels) - len(misses), 'misses': misses}


def summary(rows):
    times = [r['latencyMs'] for r in rows]
    return {'queries': len(rows), **metrics(rows), 'p50Ms': percentile(times, .50), 'p95Ms': percentile(times, .95)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--humanizer', type=Path, required=True)
    parser.add_argument('--engine', type=Path, default=ROOT / 'engine/bin/semantic-engine')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--provider-url', default='http://127.0.0.1:8137/v1')
    parser.add_argument('--model', default='intfloat/multilingual-e5-small')
    parser.add_argument('--allow-code-upload', action='store_true')
    parser.add_argument('--reranker', type=Path)
    parser.add_argument('--translator', type=Path)
    args = parser.parse_args()
    if args.provider_url not in {'http://127.0.0.1:8137/v1', 'http://127.0.0.1:8138/v1'} and not args.allow_code_upload:
        parser.error('explicit --allow-code-upload required for another endpoint')
    if args.reranker and args.translator:
        parser.error('select one experiment per run')
    experiment = None
    if args.reranker or args.translator:
        from search_experiment import SearchExperiment
        experiment = SearchExperiment(args.reranker, args.translator)
    rows = json.loads(DATASET.read_text())
    if len(rows) != len({r['id'] for r in rows}) or {r['corpus'] for r in rows} != {'small', 'medium'}:
        parser.error('invalid corpus labels or duplicate query IDs')
    report = {'humanizerCommit': HUMANIZER, 'datasetSHA256': hashlib.sha256(DATASET.read_bytes()).hexdigest(),
              'engineSHA256': hashlib.sha256(args.engine.read_bytes()).hexdigest(), 'model': args.model,
              'experiment': experiment.name if experiment else 'RRF', 'corpora': {}, 'results': []}
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        medium = base / 'medium'
        prepare_medium(args.humanizer, medium)
        small = base / 'small'
        small.mkdir()
        (small / 'ShopService.cs').write_bytes((ROOT / 'demo/CodeBY.Shop/ShopService.cs').read_bytes())
        for corpus, workspace in [('small', small), ('medium', medium)]:
            selected = [r for r in rows if r['corpus'] == corpus]
            digest = hashlib.sha256()
            for path in sorted(workspace.rglob('*.cs')):
                digest.update(path.relative_to(workspace).as_posix().encode() + b'\0' + hashlib.sha256(path.read_bytes()).digest())
            for row in selected:
                for label in row['relevant']:
                    path, target = label.split('#')
                    symbol, line = target.split('@')
                    declaration = (workspace / path).read_text(encoding='utf-8-sig').splitlines()[int(line)-1]
                    if not re.search(r'\b' + re.escape(symbol) + r'(?:<[^>]+>)?\s*\(', declaration):
                        raise ValueError(f'Invalid declaration label: {label}')
            engine = Engine(args.engine.resolve())
            try:
                storage = base / ('index-' + corpus)
                engine.call('initialize', {'workspacePath': str(workspace), 'storagePath': str(storage),
                            'provider': {'type': 'openai-compatible', 'baseUrl': args.provider_url, 'model': args.model,
                                         'apiKey': os.getenv('SEMANTIC_API_KEY', '') if args.allow_code_upload else ''}})
                index_ms = engine.index()
                status = engine.call('status', {})
                results = []
                for row in selected:
                    start = time.perf_counter()
                    query = row['query']
                    search_query = experiment.expand(query) if args.translator else query
                    response = engine.call('search', {'query': search_query, 'topK': 50 if args.reranker else 10})
                    matches = response.get('matches') or []
                    if args.reranker:
                        matches = experiment.rerank(query, matches)
                    elapsed = (time.perf_counter() - start) * 1000
                    results.append({**row, 'ranked': ranked_ids(matches[:10], row['relevant']), 'latencyMs': elapsed})
                report['results'].extend(results)
                report['corpora'][corpus] = {**summary(results), 'files': status['indexedFiles'],
                    'boundaries': audit_boundaries(storage, workspace, selected), 'chunks': status['indexedChunks'], 'indexMs': index_ms, 'sourceSHA256': digest.hexdigest(),
                    'indexBytes': sum(p.stat().st_size for p in storage.iterdir() if p.is_file())}
            finally:
                engine.close()
    report['overall'] = summary(report['results'])
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(report['overall'], indent=2))


if __name__ == '__main__':
    main()
