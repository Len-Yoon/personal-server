#!/usr/bin/env python3
"""Opt-in release gate for a fresh, complete seven-day Portal Ready sample grid.

This is a sample-budget policy, not an exact duration, external-user SLO, or
30-day audit. Unknown/old evidence never authorizes a release.
"""

import argparse
import hashlib
from http.client import HTTPException
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener


STEP = 60
EXPECTED = 7 * 24 * 60
MAX_AGE = 600
LIMIT = 32 * 1024 * 1024
QUERY_LIMIT = 8 * 1024 * 1024
COLLECTION_SECONDS = 75
METRICS = {
    'available': 'kube_deployment_status_replicas_available',
    'desired': 'kube_deployment_spec_replicas',
}
SELECTOR = '{namespace="personal-server",deployment="portal-web"}'
_SPEC = importlib.util.spec_from_file_location(
    'slo_release_samples', Path(__file__).with_name('slo-sample-summary.py'))
_SAMPLES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_SAMPLES)


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate_key')
        out[key] = value
    return out


def _load_json(raw):
    if len(raw) > LIMIT:
        raise ValueError('input_too_large')
    def reject_constant(_):
        raise ValueError('invalid_number')
    return json.loads(raw, object_pairs_hook=_no_duplicate_keys,
                      parse_constant=reject_constant)


def evaluate(payload, *, now):
    """Return allow/review/hold. Passing requires all 10,080 fresh evaluations."""
    if not isinstance(payload, dict):
        raise ValueError('invalid_payload')
    start, end, step = (payload.get(k) for k in ('start', 'end', 'step_seconds'))
    if (any(type(v) is not int for v in (start, end, step, now))
            or step != STEP or start % STEP or end % STEP
            or end - start != (EXPECTED - 1) * STEP or end > now):
        raise ValueError('invalid_window')

    # Verify the actual metric selectors, not only their position in the JSON.
    queries = payload.get('queries')
    if not isinstance(queries, dict):
        raise ValueError('invalid_queries')
    for name, metric in METRICS.items():
        for key in (name, name + '_timestamp'):
            for row in queries[key]['data']['result']:
                labels = row['metric']
                actual = labels.get('__name__')
                if (key == name and actual != metric) or (key != name and actual not in (None, metric)):
                    raise ValueError('unexpected_metric')

    summary = _SAMPLES.summarize_samples(payload)
    samples = summary['samples']
    if samples['expected'] != EXPECTED:
        raise ValueError('wrong_sample_count')
    result = {
        'schema_version': 1,
        'policy': 'portal-ready-7d-sample-budget-v1',
        'scope': 'k3s_portal_ready_only',
        'period': summary['period'],
        'age_seconds': now - end,
        'samples': samples,
        'slo_percent': 99.5,
        'sample_budget': EXPECTED / 200,
        'budget_consumed_percent': None,
        'decision': 'hold',
        'reason': 'incomplete_grid',
        'semantics': 'evaluation_samples_not_exact_duration_or_external_slo',
    }
    if now - end > MAX_AGE:
        result['reason'] = 'stale_evidence'
        return result
    if samples['unknown'] or samples['observed'] != EXPECTED:
        return result

    # Integer comparisons: consumption% = bad / (expected * 0.005) * 100.
    # Planned-stop candidates remain failures, as in the raw source policy.
    numerator = samples['bad'] * 20_000
    result['budget_consumed_percent'] = round(numerator / EXPECTED, 6)
    if numerator <= 50 * EXPECTED:
        result.update(decision='allow', reason='budget_within_50_percent')
    elif numerator <= 80 * EXPECTED:
        result.update(decision='review', reason='budget_above_50_percent')
    elif numerator <= 100 * EXPECTED:
        result.update(reason='budget_above_80_percent')
    else:
        result.update(reason='budget_exhausted')
    return result


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('redirect_not_allowed')


class _AmbiguousSeries(ValueError):
    """Only report grid counts, never the source labels or sample values."""

    query_key = 'unknown'

    def __init__(self, response, start, end):
        # The archive parser validates at most 64 sources. Its output is only
        # used to explain this failure and never enters the decision path.
        sources = _SAMPLES._matrix(response, start, end, STEP, archive_sources=True)
        seen, overlap = set(), set()
        for points in sources.values():
            overlap.update(seen.intersection(points))
            seen.update(points)
        missing = (end - start) // STEP + 1 - len(seen)
        super().__init__(f'series={len(sources)} missing_minutes={missing} overlap_minutes={len(overlap)}')


def _query_matrix(opener, port, query, start, end, *, deadline=None):
    deadline = time.monotonic() + COLLECTION_SECONDS if deadline is None else deadline
    if time.monotonic() >= deadline:
        raise ValueError('collection_deadline')
    query_string = urlencode({'query': query, 'start': start, 'end': end, 'step': STEP})
    with opener.open(f'http://127.0.0.1:{port}/api/v1/query_range?{query_string}', timeout=15) as response:
        chunks = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise ValueError('collection_deadline')
            chunk = response.read1(min(65536, QUERY_LIMIT + 1 - len(chunks)))
            if time.monotonic() >= deadline:
                raise ValueError('collection_deadline')
            if not chunk:
                break
            chunks.extend(chunk)
            if len(chunks) > QUERY_LIMIT:
                raise ValueError('response_too_large')
        result = _load_json(chunks)
    # Keep diagnostic classifications/values, but hash scrape origins so raw
    # target labels and addresses are never written into the evidence file.
    if (not isinstance(result, dict) or result.get('status') != 'success'
            or result.get('warnings') or result.get('infos')):
        raise ValueError('invalid_response')
    data = result['data']
    if data['resultType'] != 'matrix' or not isinstance(data['result'], list):
        raise ValueError('invalid_matrix')
    if len(data['result']) > 1:
        raise _AmbiguousSeries(result, start, end)
    rows = []
    for row in data['result']:
        labels = row['metric']
        if (not isinstance(labels, dict) or labels.get('namespace') != 'personal-server'
                or labels.get('deployment') != 'portal-web'
                or any(not isinstance(k, str) or not isinstance(v, str) for k, v in labels.items())):
            raise ValueError('invalid_labels')
        identity = {k: v for k, v in labels.items() if k != '__name__'}
        origin = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        clean = {'namespace': 'personal-server', 'deployment': 'portal-web', 'origin_sha256': origin}
        if '__name__' in labels:
            clean['__name__'] = labels['__name__']
        rows.append({'metric': clean, 'values': row['values']})
    return {'status': 'success', 'data': {'resultType': 'matrix', 'result': rows}}


def collect(port, *, now):
    """Read fixed metrics from an operator-opened loopback Prometheus port."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('invalid_port')
    end = (now // STEP - 1) * STEP  # last fully elapsed minute
    start = end - (EXPECTED - 1) * STEP
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    queries = {}
    deadline = time.monotonic() + COLLECTION_SECONDS
    for name, metric in METRICS.items():
        selector = metric + SELECTOR
        for key, query in ((name, selector), (name + '_timestamp', f'timestamp({selector})')):
            try:
                queries[key] = _query_matrix(opener, port, query, start, end, deadline=deadline)
            except _AmbiguousSeries as exc:
                exc.query_key = key
                raise
    return {'schema_version': 1, 'start': start, 'end': end, 'step_seconds': STEP, 'queries': queries}


def _write_evidence(path, payload):
    # Explicit new private file only. Never overwrite even on an interrupted run.
    data = (json.dumps(payload, sort_keys=True, allow_nan=False) + '\n').encode()
    if len(data) > LIMIT:
        raise ValueError('output_too_large')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--input', type=Path)
    source.add_argument('--collect-port', type=int, help='operator-opened loopback Prometheus port')
    parser.add_argument('--output', type=Path, help='new private evidence file; required with collection')
    args = parser.parse_args(argv)
    if (args.collect_port is not None) != (args.output is not None):
        parser.error('--output is required for collection only')
    try:
        if args.input is not None:
            with args.input.open('rb') as stream:
                payload = _load_json(stream.read(LIMIT + 1))
        else:
            payload = collect(args.collect_port, now=int(time.time()))
        result = evaluate(payload, now=int(time.time()))
        if args.output is not None:
            _write_evidence(args.output, payload)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0 if result['decision'] == 'allow' else 3
    except _AmbiguousSeries as exc:
        print(f'slo_release_gate=FAIL reason=ambiguous_series query={exc.query_key} {exc}', file=sys.stderr)
        return 1
    except (OSError, URLError, HTTPException, ValueError, KeyError, TypeError,
            AttributeError, OverflowError, RecursionError, IndexError):
        print('slo_release_gate=FAIL reason=invalid_or_unavailable_evidence', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
