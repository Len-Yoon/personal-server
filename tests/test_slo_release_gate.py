"""Release decision tests using synthetic, explicit minute grids; no cluster."""

import importlib.util
import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from io import BytesIO


SCRIPT = Path(__file__).resolve().parents[1] / 'infra/k8s/tools/slo-release-gate.py'
SPEC = importlib.util.spec_from_file_location('slo_release_gate', SCRIPT)
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)
END = 1_800_000_000


def grid(*, bad=0, desired_zero=0, missing=None, stale=None):
    start = END - (GATE.EXPECTED - 1) * GATE.STEP
    points = list(range(start, END + 1, GATE.STEP))
    queries = {}
    for name, metric in GATE.METRICS.items():
        for timestamp in (False, True):
            key = name + ('_timestamp' if timestamp else '')
            labels = {'namespace': 'personal-server', 'deployment': 'portal-web', 'source': 'fixture'}
            if not timestamp:
                labels['__name__'] = metric
            values = []
            for i, at in enumerate(points):
                if (key, i) == missing:
                    continue
                if timestamp:
                    value = at - 61 if (key, i) == stale else at
                else:
                    value = int(i >= (bad if name == 'available' else desired_zero))
                values.append([at, str(value)])
            queries[key] = {'status': 'success', 'data': {'resultType': 'matrix',
                        'result': [{'metric': labels, 'values': values}]}}
    return {'schema_version': 1, 'start': start, 'end': END, 'step_seconds': 60, 'queries': queries}


class ReleaseGateTests(unittest.TestCase):
    def test_budget_thresholds_and_exact_sample_scope(self):
        for failures, decision, reason in (
            (0, 'allow', 'budget_within_50_percent'),
            (25, 'allow', 'budget_within_50_percent'),
            (26, 'review', 'budget_above_50_percent'),
            (40, 'review', 'budget_above_50_percent'),
            (41, 'hold', 'budget_above_80_percent'),
            (50, 'hold', 'budget_above_80_percent'),
            (51, 'hold', 'budget_exhausted'),
        ):
            with self.subTest(failures=failures):
                result = GATE.evaluate(grid(bad=failures), now=END + 60)
                self.assertEqual((result['decision'], result['reason']), (decision, reason))
                self.assertEqual(result['samples']['expected'], 10080)
                self.assertAlmostEqual(result['budget_consumed_percent'], failures / 50.4 * 100, places=5)

    def test_unknown_and_stale_do_not_allow(self):
        for payload in (grid(missing=('available', 3)), grid(stale=('desired_timestamp', 3))):
            result = GATE.evaluate(payload, now=END + 60)
            self.assertEqual(result['reason'], 'incomplete_grid')
            self.assertEqual(result['samples']['unknown'], 1)
            self.assertIsNone(result['budget_consumed_percent'])
        result = GATE.evaluate(grid(), now=END + GATE.MAX_AGE + 1)
        self.assertEqual(result['reason'], 'stale_evidence')
        self.assertIsNone(result['budget_consumed_percent'])

    def test_planned_stop_is_not_exempt(self):
        result = GATE.evaluate(grid(bad=51, desired_zero=51), now=END + 60)
        self.assertEqual(result['decision'], 'hold')
        self.assertEqual(result['samples']['desired_zero_unavailable_candidates'], 51)
        self.assertEqual(result['samples']['bad'], 51)

    def test_invalid_period_metric_and_origin_are_rejected(self):
        payload = grid()
        with self.assertRaises(ValueError):
            GATE.evaluate(payload, now=END - 1)
        payload['start'] += 60
        with self.assertRaises(ValueError):
            GATE.evaluate(payload, now=END + 60)
        payload = grid()
        payload['queries']['available']['data']['result'][0]['metric']['__name__'] = 'other'
        with self.assertRaises(ValueError):
            GATE.evaluate(payload, now=END + 60)
        payload = grid()
        payload['queries']['available_timestamp']['data']['result'][0]['metric']['source'] = 'different'
        with self.assertRaises(ValueError):
            GATE.evaluate(payload, now=END + 60)

    def test_duplicate_json_and_non_finite_literals_rejected(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}'):
            with self.assertRaises(ValueError):
                GATE._load_json(raw)

    def test_collection_sanitizes_origin_and_rejects_redirect(self):
        metric = GATE.METRICS['available']
        fixture = {'status': 'success', 'data': {'resultType': 'matrix', 'result': [
            {'metric': {'__name__': metric, 'namespace': 'personal-server', 'deployment': 'portal-web',
                        'instance': 'PRIVATE_ORIGIN'}, 'values': [[END, '1']]}
        ]}}
        opener = Mock()
        opener.open.return_value = BytesIO(json.dumps(fixture).encode())
        result = GATE._query_matrix(opener, 9090, metric + GATE.SELECTOR, END, END)
        self.assertNotIn('PRIVATE_ORIGIN', json.dumps(result))
        labels = result['data']['result'][0]['metric']
        self.assertEqual(labels['__name__'], metric)
        self.assertEqual(len(labels['origin_sha256']), 64)
        self.assertTrue(opener.open.call_args.args[0].startswith('http://127.0.0.1:9090/api/v1/query_range?'))
        with self.assertRaises(ValueError):
            GATE._NoRedirect().redirect_request(None, None, 302, '', {}, 'http://example.invalid')

    def test_collection_uses_fixed_queries_and_window(self):
        expected = grid()
        query_names = {}
        for name, metric in GATE.METRICS.items():
            selector = metric + GATE.SELECTOR
            query_names[selector] = name
            query_names[f'timestamp({selector})'] = name + '_timestamp'

        def fake_query(_opener, port, query, start, end, *, deadline):
            self.assertEqual((port, start, end), (9090, expected['start'], END))
            self.assertGreater(deadline, 0)
            return expected['queries'][query_names[query]]

        with patch.object(GATE, '_query_matrix', side_effect=fake_query) as query:
            result = GATE.collect(9090, now=END + 60)
        self.assertEqual(query.call_count, 4)
        self.assertEqual(result, expected)
        self.assertEqual(GATE.evaluate(result, now=END + 60)['decision'], 'allow')

    def test_deadline_before_query_fails(self):
        opener = Mock()
        with patch.object(GATE.time, 'monotonic', return_value=10):
            with self.assertRaises(ValueError):
                GATE._query_matrix(opener, 9090, 'unused', END, END, deadline=9)
        opener.open.assert_not_called()

    def test_output_is_create_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'grid.json'
            GATE._write_evidence(path, {'fixture': True})
            with self.assertRaises(FileExistsError):
                GATE._write_evidence(path, {'fixture': False})
            self.assertEqual(json.loads(path.read_text()), {'fixture': True})

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'grid.json'
            for payload, code in ((grid(), 0), (grid(bad=26), 3), ({}, 1)):
                path.write_text(json.dumps(payload), encoding='utf-8')
                with patch.object(GATE.time, 'time', return_value=END + 60), \
                        redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(GATE.main(['--input', str(path)]), code)


if __name__ == '__main__':
    unittest.main()
