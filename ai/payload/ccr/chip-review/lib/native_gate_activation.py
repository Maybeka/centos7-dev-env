"""Same live host permission-hook activation; no model or child creation.

This proves a missing tool-context request is refused by this host's gate.
It is not tool dispatch/read evidence or authorization of the full executor.
"""
import json
from pathlib import Path
import sys

import native_dispatch_hook as hook
import native_failure_custody as custody
import native_delivery as delivery
import staged_occupancy as occupancy


def verify(host, packet_path, packet_sha256):
    from native_v1_host import NativeV1Host
    if isinstance(host,NativeV1Host):
        from native_v1_gate_activation import verify as verify_v1
        return verify_v1(host,packet_path,packet_sha256)
    host.client_environment()
    packet_path=Path(packet_path).resolve()
    packet,binding=hook.load_packet(packet_path,packet_sha256)
    if Path(binding['occupancy']).parent.parent!=host.work:
        raise ValueError('Activation packet differs from live host workspace')
    config=json.loads(Path(host.env['OPENCODE_CONFIG']).read_bytes())
    library=Path(__file__).resolve().parent
    matches=[item for item in config.get('plugins',[]) if isinstance(item,dict)
        and item.get('package')==str(library.parent/'plugins/ccr-native-gate')]
    expected={'python':sys.executable,'bridge':str(library/'native_dispatch_hook.py'),
        'binding':str(packet_path),'bindingSha256':packet_sha256,'work':str(host.work)}
    if len(matches)!=1 or matches[0].get('options')!=expected:
        raise ValueError('Original live host gate installation/options differ')
    destination=host.output/'gate-activation.json'
    if destination.exists():raise ValueError('Activation already attempted; cannot reuse old acceptance')
    capture_root=host.work/'output/gate-activation-captures'
    if capture_root.exists() and any(capture_root.iterdir()):
        raise ValueError('Existing activation capture cannot commission a new host')
    before=occupancy.transaction(binding,'status')['state']
    host._api('location.get')
    agents=host._api('agent.list')['data']
    owner=next(iter(binding['slots']))
    if not {packet['primary_agent'],*('ccr-'+item for item in binding['slots'])}.issubset({row.get('id') for row in agents}):
        raise ValueError('Original native agents not activated; no permission acceptance')
    session=host._api('session.create',data={'agent':packet['primary_agent'],
        'title':'CCR gate activation; no prompt or child',
        'location':{'directory':str(host.work)}})['data']
    if (session.get('parentID') is not None or session.get('agent')!=packet['primary_agent']
        or session.get('location',{}).get('directory')!=str(host.work)):
        raise ValueError('Activation session differs from original host context')
    response=host._api('session.permission.create',session['id'],
        data={'action':'subagent','resources':['ccr-'+owner]})['data']
    after=occupancy.transaction(binding,'status')['state']
    host.client_environment()
    capture_path=host.work/'output/gate-activation-captures'/(session['id']+'.json')
    raw=custody.read(capture_path) if capture_path.exists() else b'{}'
    capture=json.loads(raw);request=capture.get('request',{})
    passed=(response.get('effect')=='deny' and before==after
        and capture.get('format')=='ccr-native-gate-activation-capture/v1'
        and capture.get('packet_sha256')==packet_sha256
        and request.get('parent',{}).get('id')==session['id']
        and request.get('action')=='subagent' and request.get('resources')==['ccr-'+owner]
        and request.get('message')=='CCR_DISPATCH_DENIED: Original dispatch context missing or changed')
    record={'format':'ccr-native-gate-activation/v1','host_binding':dict(host.binding),
        'fixed_inputs':host.fixed_inputs,'packet_sha256':packet_sha256,
        'session':session,'native_permission_response':response,
        'capture_path':str(capture_path),'capture_sha256':custody.digest(raw),'capture':capture,
        'occupancy_fingerprint':before['fingerprint'],'occupancy_unchanged':before==after,
        'permission_hook_activated':passed,'model_prompt_sent':False,
        'child_creation_requested':False,'technical_accepted':False,'full_run_authorized':False,
        'scope':'Same-host missing-dispatch-context permission refusal, not actual tool dispatch or review completion'}
    delivery.publish(destination,record)
    if not passed:raise ValueError('Same-host CCR gate activation failed; no review model launched')
    return record
