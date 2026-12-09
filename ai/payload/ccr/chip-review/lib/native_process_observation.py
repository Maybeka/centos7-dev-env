"""Fresh, non-signalling native-host observations, not all-writer recovery.

OS identity hashes are consistency identifiers, not hardware attestation.
Unknown detached writers, old claims and fresh review dispatch remain separate.
"""
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import time
import uuid
from urllib.parse import urlsplit

import chip_review as review
import native_continuation_plan as plans
import native_delivery as delivery
from native_server_route import local_url
import staged_receipt as receipts


def _hash(value):return hashlib.sha256(value.encode()).hexdigest()


def identity():
    """Record only digests of local OS host/boot/namespace identifiers."""
    system=platform.system()
    try:
        if system=='Linux':
            machine=None
            for path in ('/etc/machine-id','/var/lib/dbus/machine-id'):
                try:machine=Path(path).read_text().strip().lower()
                except OSError:continue
                if re.fullmatch(r'[0-9a-f]{32}',machine) and int(machine,16):break
                machine=None
            boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip().lower()
            namespace=os.readlink('/proc/self/ns/pid')
            if not machine or not uuid.UUID(boot).int or not re.fullmatch(r'pid:\[\d+\]',namespace):
                raise ValueError('OS identity unavailable')
        elif system=='Darwin':
            # Fixed system tools, no shell, inherited provider environment,
            # registry networking or raw identifier output.
            def query(argv):
                p=subprocess.run(argv,capture_output=True,text=True,timeout=3,
                    env={'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','LC_ALL':'C'})
                if p.returncode:raise ValueError('OS identity unavailable')
                return p.stdout
            hardware=query(['/usr/sbin/ioreg','-rd1','-c','IOPlatformExpertDevice'])
            match=re.search(r'"IOPlatformUUID"\s*=\s*"([0-9a-fA-F-]{36})"',hardware)
            started=query(['/usr/sbin/sysctl','-n','kern.boottime'])
            instant=re.search(r'sec\s*=\s*(\d+),\s*usec\s*=\s*(\d+)',started)
            if not match or not instant:raise ValueError('OS identity unavailable')
            machine=str(uuid.UUID(match[1]));boot=instant[1]+':'+instant[2];namespace='darwin-native-pid-namespace'
            if not uuid.UUID(machine).int:raise ValueError('OS identity unavailable')
        else:raise ValueError('OS identity unsupported')
        return {'format':'ccr-native-os-identity/v1','status':'available','platform':system,
            'host_sha256':_hash(machine),'boot_sha256':_hash(boot),'pid_namespace_sha256':_hash(namespace)}
    except (OSError,ValueError,subprocess.SubprocessError):
        return {'format':'ccr-native-os-identity/v1','status':'unavailable','platform':system,
            'reason':'local_os_identifiers_unavailable'}


def _process(pid,group=False):
    try:
        (os.killpg if group else os.kill)(pid,0)
        return 'exists_or_id_reused'
    except ProcessLookupError:return 'absent'
    except PermissionError:return 'permission_denied'
    except OSError:return 'inconclusive'


def _endpoint(url):
    parsed=urlsplit(local_url(url))
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as stream:
            stream.settimeout(1)
            result=stream.connect_ex(('127.0.0.1',parsed.port))
        if result==errno.ECONNREFUSED:return 'connection_refused'
        return 'listening_or_port_reused' if result==0 else 'inconclusive'
    except OSError:return 'inconclusive'


def observe_state(state,host):
    """Internal actual OS probes. Never signal, stop, restart or release."""
    if (state.get('format')!='ccr-native-host-process/v1' or state.get('binding')!=host
            or type(state.get('pid')) is not int or state['pid']<2
            or type(state.get('process_group')) is not int or state.get('process_group')!=state['pid']):
        raise ValueError('Original native process/binding record required')
    original=state.get('host_identity');current=identity()
    result={'status':'blocked','known_native_processes_inactive_observed':False,
        'observed_at_ns':time.time_ns(),'observer_identity':current,
        'all_possible_writers_inactive_verified':False,'dispatch_authorized':False,
        'claims_released':False,'historical_record_is_not_live_process_evidence':True,
        'observation_must_be_repeated_at_future_dispatch':True}
    if not isinstance(original,dict) or original.get('status')!='available':
        return {**result,'reason':'legacy_or_unavailable_host_identity','os_process_probes_performed':False}
    if original!=current:
        return {**result,'reason':'host_boot_or_pid_namespace_not_matched','os_process_probes_performed':False}
    # Probe only validated positive IDs with signal zero. A reused identifier
    # blocks observation; it is never permission to kill the current occupant.
    pid=_process(state['pid']);group=_process(state['process_group'],True);endpoint=_endpoint(host['url'])
    result.update(os_process_probes_performed=True,pid_status=pid,process_group_status=group,endpoint_status=endpoint)
    clean=(state.get('status')=='stopped' and type(state.get('exit_code')) is int)
    if clean and pid=='absent' and group=='absent' and endpoint=='connection_refused':
        result.update(status='observed',known_native_processes_inactive_observed=True,
            reason='same_host_boot_known_processes_absent_and_endpoint_refused')
    else:result['reason']='known_process_endpoint_or_clean_shutdown_not_established'
    return result


def observe(plan,tasks,authority):
    """Re-audit scope/history and retained process record around fresh probes."""
    plans.verify(plan,tasks,authority)
    descriptor=Path(plan['predecessor']);run=review.load_json(descriptor)
    host=run['staged_bridge_binding']['receipts']['delivery']['native_server']
    expected=descriptor.parent/'native-host'
    if Path(host['authentication_file']).parent!=expected:
        raise ValueError('Original owned host namespace required')
    path=receipts.ordinary(expected/'process-state.json');before=path.read_bytes()
    record=observe_state(json.loads(before),host)
    plans.verify(plan,tasks,authority)
    if path.read_bytes()!=before:raise ValueError('Original process record changed during observation')
    record.update(format='ccr-native-predecessor-stop-observation/v1',plan_fingerprint=plan['fingerprint'],
        predecessor=str(descriptor),process_record=str(path),process_record_sha256=hashlib.sha256(before).hexdigest(),
        full_continuation_accepted=False,technical_accepted=False)
    record['fingerprint']=review.fingerprint(record)
    return record
