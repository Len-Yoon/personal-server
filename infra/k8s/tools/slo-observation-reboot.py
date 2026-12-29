"""Read a single gzip observation capsule on N100 and correlate gaps with WSL boot.

No alerts or original samples are modified. This is a proximity test, not proof
that an outage was planned, or that the reboot caused a particular gap.
"""
from datetime import datetime, timedelta, timezone
import gzip
import io
import json
from pathlib import Path
import runpy
import sys
import zlib

ARCHIVE = runpy.run_path(str(Path(__file__).with_name('slo-observation-archive.py')))
KST = timezone(timedelta(hours=9))


def local_time(epoch):
    return datetime.fromtimestamp(epoch, KST).isoformat()


def context(points, boot):
    near = [point for point in points if abs(point - boot) <= 300]
    return dict(near_boot=len(near), other=len(points) - len(near),
                first_near_kst=local_time(min(near)) if near else None,
                last_near_kst=local_time(max(near)) if near else None)


def diagnose(stream, boot, today):
    limit = ARCHIVE['LIMIT']
    compressed = stream.read(limit + 1)
    if len(compressed) > limit:
        raise ValueError('too_large')
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as src:
        raw = src.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('too_large')
    capsule = json.loads(raw)
    payload = capsule['payload']
    if (type(capsule['schema_version']) is not int or capsule['schema_version'] != 1
            or capsule['payload_sha256'] != ARCHIVE['digest'](ARCHIVE['canonical'](payload))):
        raise ValueError('invalid_capsule')
    day, _, _ = ARCHIVE['checked_payload'](payload, today, stored=True)
    if day.isoformat() != capsule['date']:
        raise ValueError('date_mismatch')
    samples = ARCHIVE['_ANALYZER'].summarize_samples(payload, archive_sources=True, include_episodes=True)
    points = []
    for episode in samples['episodes']:
        if episode['status'] == 'unknown':
            first = datetime.fromisoformat(episode['first_sample_at']).timestamp()
            points.extend(first + i * payload['step_seconds'] for i in range(episode['sample_count']))
    news = None
    if 'news' in payload:
        gaps = []
        ARCHIVE['news_block'](payload['news'], payload['start'], stored=True, gaps=gaps)
        news = context(gaps, boot)
    replicas = context(points, boot)
    return dict(utc_day=day.isoformat(), latest_wsl_boot_kst=local_time(boot),
                replicas=replicas, replica_bad=samples['samples']['bad'], news=news,
                hint=('WSL 재기동 전후 5분 이내 결측 있음 · 인과관계 미확정'
                      if replicas['near_boot'] or (news and news['near_boot'])
                      else '최근 WSL 재기동과 겹치는 결측 근거 없음'))


def main():
    try:
        boot, = [int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines()
                 if line.startswith('btime ')]
        print(json.dumps(diagnose(sys.stdin.buffer, boot, datetime.now(timezone.utc).date()),
                         ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            RecursionError, OverflowError, EOFError, zlib.error):
        print('slo_reboot_context=UNKNOWN', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
