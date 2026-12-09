"""Retain a failed native invocation, never manufacture a review receipt.

Hashes bind retained bytes, not authenticity against an equally privileged
writer. The caller must capture exports from the pinned owned native host.
This module deliberately cannot release occupancy or accept a technical review.
"""
import hashlib
import json
import os
from pathlib import Path
import re

from native_background_lifecycle import bind
import staged_receipt

LIMIT = 128 * 1024 * 1024
REASONS = {'owner_deadline', 'no_new_verified_read_evidence',
           'native_child_failed', 'native_child_cancelled'}
FILES = ('manifest.json', 'parent.json', 'child.json')


def read(path):
    with staged_receipt.ordinary(Path(path)).open('rb') as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Failure evidence too large; do not truncate')
    return raw


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def derive(raws, expected_manifest_sha256, owner, invocation, reason):
    if (not isinstance(expected_manifest_sha256, str) or
        not re.fullmatch(r'[0-9a-f]{64}', expected_manifest_sha256) or
        digest(raws[0]) != expected_manifest_sha256):
        raise ValueError('Original manifest bytes changed')
    if reason not in REASONS:
        raise ValueError('Unverified host loss or unsupported failure reason')
    manifest, parent, child = [json.loads(raw) for raw in raws]
    owners = [task['id'] for task in manifest['tasks']]
    if owner not in owners:
        raise ValueError('Unknown original owner')
    lifecycle = bind(parent, [child], owners)
    closure = lifecycle['closures'].get(invocation)
    if (closure is None or closure['agent'] != 'ccr-' + owner or
        closure['terminal_state'] not in ('error', 'cancelled')):
        raise ValueError('Failed invocation lacks matching native terminal evidence')
    if (reason == 'native_child_failed' and closure['terminal_state'] != 'error' or
        reason == 'native_child_cancelled' and closure['terminal_state'] != 'cancelled'):
        raise ValueError('Failure reason conflicts with native terminal state')
    return {'format': 'ccr-native-failure-custody/v1',
            'manifest_sha256': expected_manifest_sha256,
            'task_id': owner, 'invocation': invocation, 'reason': reason,
            'parent_id': lifecycle['parent_id'], 'closure': closure,
            'retained_sha256': dict(zip(FILES, map(digest, raws))),
            'review_status': 'incomplete', 'review_receipt_created': False,
            'technical_accepted': False, 'slot_release_authorized': False,
            'whole_staged_loop_accepted': False}


def verify(directory, expected_manifest_sha256):
    directory = staged_receipt.directory(directory)
    if {path.name for path in directory.iterdir()} != {*FILES, 'failure.json'}:
        raise ValueError('Failure custody is partial or has unexpected files')
    record = json.loads(read(directory / 'failure.json'))
    recomputed = derive([read(directory / name) for name in FILES],
                        expected_manifest_sha256, record['task_id'],
                        record['invocation'], record['reason'])
    if record != recomputed:
        raise ValueError('Failure custody record or retained evidence changed')
    return recomputed


def seal(destination, manifest_path, parent_path, child_path, *,
         expected_manifest_sha256, owner, invocation, reason):
    raws = [read(path) for path in (manifest_path, parent_path, child_path)]
    record = derive(raws, expected_manifest_sha256, owner, invocation, reason)
    destination = Path(destination).absolute()
    # Validate every ancestor through the existing no-link receipt path guard.
    staged_receipt.directory(destination.parent)
    destination.mkdir(mode=0o700)  # No replacement, repair, or implicit reset.
    blobs = dict(zip(FILES, raws))
    blobs['failure.json'] = (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode()
    # Record is written last. A crash leaves a partial directory which verify
    # rejects; retain it for diagnosis rather than overwriting or deleting it.
    for name, raw in blobs.items():
        with (destination / name).open('xb') as stream:
            os.chmod(destination / name, 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    parent_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    return verify(destination, expected_manifest_sha256)
