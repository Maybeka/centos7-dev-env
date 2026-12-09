"""Once-only late host binding under a previously fixed gate descriptor.

No baseline replacement, model launch or migration of existing ledgers.
Checksums detect accidental drift, not malicious same-UID modification.
"""
import json
from pathlib import Path

import native_delivery as delivery
import native_failure_custody as custody
import staged_bridge as bridge

FORMAT='ccr-native-gate-bootstrap/v1'
FIELDS=('occupancy','slots','manifest_sha256','dispatch_gate_required')


def verify_bridge_packet(packet):
    """V3 retains the complete fixed bridge, not merely a session identifier.

    This is a configuration-binding check, not fresh evidence admission or
    permission to dispatch a facet. Those checks remain dispatch-time duties.
    """
    if packet.get('format')!='ccr-native-dispatch-hook-input/v3':
        raise ValueError('Complete V3 dispatch bridge required')
    original=packet.get('bridge_binding')
    if (not isinstance(original,dict) or
        bridge.occupancy_binding(original)!=packet.get('occupancy_binding') or
        original.get('receipts')!=packet.get('receipt_binding')):
        raise ValueError('Complete dispatch bridge differs from original occupancy/receipts')


def template(binding):
    result={key:binding[key] for key in FIELDS}
    if binding.get('continuation_source_required') is True:result['continuation_source_required']=True
    if binding.get('continuation_facet_required') is True:result['continuation_facet_required']=True
    if 'continuation_facet_dispatch_required' in binding:
        if binding['continuation_facet_dispatch_required'] is not True or not result.get('continuation_facet_required'):
            raise ValueError('Explicit facet dispatch requires its fixed facet profile')
        result['continuation_facet_dispatch_required']=True
    if 'continuation_facet_commit_required' in binding:
        if binding['continuation_facet_commit_required'] is not True or not result.get('continuation_facet_dispatch_required'):
            raise ValueError('Explicit facet commit requires its fixed dispatch profile')
        result['continuation_facet_commit_required']=True
    if result.get('continuation_source_required') and result.get('continuation_facet_required'):
        raise ValueError('One continuation execution profile required')
    return result


def prepare(path,manifest,occupancy_template,primary_agent='build'):
    path=Path(path).resolve();manifest=Path(manifest).resolve()
    fixed=template(occupancy_template)
    if delivery.digest(manifest)!=fixed['manifest_sha256'] or fixed['dispatch_gate_required'] is not True:
        raise ValueError('Original gate bootstrap manifest/explicit gate required')
    commit=path.with_name(path.name+'.commission.json')
    if path.exists() or commit.exists():raise ValueError('Gate bootstrap must be fresh; no overwrite')
    packet={'format':FORMAT,'occupancy_template':fixed,'manifest_path':str(manifest),
        'primary_agent':primary_agent,'commission_path':str(commit)}
    delivery.publish(path,packet)
    return delivery.digest(path)


def read(path,expected_sha256):
    raw=custody.read(path)
    if custody.digest(raw)!=expected_sha256:raise ValueError('Original gate bootstrap changed')
    packet=json.loads(raw)
    if (set(packet)!={'format','occupancy_template','manifest_path','primary_agent','commission_path'}
        or packet['format']!=FORMAT or packet['commission_path']!=str(Path(path).with_name(Path(path).name+'.commission.json'))):
        raise ValueError('Original gate bootstrap descriptor required')
    if delivery.digest(packet['manifest_path'])!=packet['occupancy_template']['manifest_sha256']:
        raise ValueError('Original gate bootstrap manifest changed')
    return packet


def resolve(path,expected_sha256):
    boot=read(path,expected_sha256)
    raw=custody.read(boot['commission_path']);commit=json.loads(raw)
    if (set(commit)!={'format','bootstrap_sha256','host_binding','packet','packet_fingerprint'}
        or commit['format']!='ccr-native-gate-commission/v1' or commit['bootstrap_sha256']!=expected_sha256
        or bridge.review.fingerprint(commit['packet'])!=commit['packet_fingerprint']):
        raise ValueError('Original once-only gate commission required')
    packet=commit['packet'];binding=packet['occupancy_binding']
    if (template(binding)!=boot['occupancy_template'] or binding.get('native_server')!=commit['host_binding']
        or packet.get('manifest_path')!=boot['manifest_path'] or packet.get('primary_agent')!=boot['primary_agent']
        or not binding.get('bridge_fingerprint') or packet.get('format') not in
            ('ccr-native-dispatch-hook-input/v2','ccr-native-dispatch-hook-input/v3')):
        raise ValueError('Commission narrowed or changed original gate scope/host')
    if packet['format'].endswith('/v3'):
        verify_bridge_packet(packet)
    return packet


def commission(host,path,expected_sha256,final_bridge):
    host.client_environment();boot=read(path,expected_sha256)
    binding=bridge.occupancy_binding(final_bridge)
    if (template(binding)!=boot['occupancy_template'] or binding.get('native_server')!=host.binding
        or Path(binding['occupancy']).parent.parent!=host.work):
        raise ValueError('Final gate binding differs from original scope/live host')
    ledger=Path(binding['occupancy'])/'stage-occupancy.json'
    if ledger.exists():raise ValueError('Existing gate ledger cannot be commissioned or reset')
    packet={'format':'ccr-native-dispatch-hook-input/v3','occupancy_binding':binding,
        'manifest_path':boot['manifest_path'],'primary_agent':boot['primary_agent'],
        'receipt_binding':final_bridge['receipts'],'bridge_binding':final_bridge}
    verify_bridge_packet(packet)
    delivery.publish(boot['commission_path'],{'format':'ccr-native-gate-commission/v1',
        'bootstrap_sha256':expected_sha256,'host_binding':dict(host.binding),'packet':packet,
        'packet_fingerprint':bridge.review.fingerprint(packet)})
    host.pin_gate_commission(path,expected_sha256,boot['commission_path'])
    return binding
