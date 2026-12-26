"""Classify retained failed Jobs from a kubectl Job/Pod JSON list on stdin."""

from datetime import datetime
import json
import sys


def controller(metadata, kind):
    refs = [ref for ref in metadata.get('ownerReferences', []) if ref.get('controller') is True]
    if len(refs) == 1 and refs[0]['kind'] == kind and refs[0].get('uid'):
        return metadata['namespace'], refs[0]['name'], refs[0]['uid']
    return None


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.utcoffset() is None:
        raise ValueError('timezone_required')
    return parsed


def classify(data):
    if data['kind'] not in ('List', 'JobList') or data.get('metadata', {}).get('continue'):
        raise ValueError('complete_list_required')
    successes = {}
    failures = []
    pods = {}
    for item in data['items']:
        meta = item['metadata']
        status = item.get('status', {})
        if item['kind'] == 'Pod':
            key = controller(meta, 'Job')
            if key:
                pods.setdefault(key, []).append(status)
            continue
        if item['kind'] != 'Job':
            raise ValueError('unexpected_kind')
        owner = controller(meta, 'CronJob')
        terminal = [c for c in status.get('conditions', [])
                    if c['status'] == 'True' and c['type'] in ('Complete', 'Failed')]
        if len(terminal) > 1:
            raise ValueError('ambiguous_job')
        if not terminal:
            continue
        if terminal[0]['type'] == 'Failed':
            failures.append((meta, owner, terminal[0].get('lastTransitionTime')))
        elif owner:
            created = timestamp(meta['creationTimestamp'])
            successes[owner] = max(created, successes.get(owner, created))

    results = []
    for meta, owner, failed_at in failures:
        key = meta['namespace'], meta['name'], meta['uid']
        recovered = bool(failed_at and owner in successes and successes[owner] > timestamp(failed_at))
        evidence = 'failed'
        if owner and owner[:2] == ('monitoring', 'slo-observation-archive') and len(pods.get(key, [])) == 1:
            pod = pods[key][0]
            containers = pod.get('containerStatuses', [])
            if (pod.get('phase') == 'Failed' and len(containers) == 1 and containers[0]['name'] == 'archive'
                    and containers[0]['state'].get('terminated', {}).get('exitCode') == 2):
                evidence = 'partial'
        results.append({'namespace': meta['namespace'], 'job': meta['name'], 'result': evidence,
                        'state': 'historical' if recovered else 'unresolved'})
    return sorted(results, key=lambda row: (row['namespace'], row['job']))


def main():
    try:
        results = classify(json.load(sys.stdin))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        print('slo_job_status=UNKNOWN', file=sys.stderr)
        return 1
    print(json.dumps({'failed_jobs': results}, sort_keys=True))
    return 2 if any(row['state'] == 'unresolved' for row in results) else 0


if __name__ == '__main__':
    sys.exit(main())
