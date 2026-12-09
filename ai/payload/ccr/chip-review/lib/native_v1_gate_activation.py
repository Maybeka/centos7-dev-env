"""Same V1 host event/absent-call probe, not actual tool-dispatch acceptance."""
import json
from pathlib import Path
import sys
import time

import native_dispatch_hook as hook
import native_failure_custody as custody
import native_delivery as delivery
import staged_occupancy as occupancy


def verify(host,packet_path,packet_sha256):
    host.client_environment();packet_path=Path(packet_path).resolve()
    packet,binding=hook.load_packet(packet_path,packet_sha256)
    if binding.get('native_server')!=host.binding or Path(binding['occupancy']).parent.parent!=host.work:
        raise ValueError('V1 activation must use original live commissioned host')
    library=Path(__file__).resolve().parent
    expected={'python':sys.executable,'bridge':str(library/'native_dispatch_hook.py'),
        'binding':str(packet_path),'bindingSha256':packet_sha256,'work':str(host.work)}
    config=json.loads(Path(host.env['OPENCODE_CONFIG']).read_bytes())
    matches=[row for row in config.get('plugin',[]) if isinstance(row,list) and len(row)==2
        and row[0]==(library.parent/'plugins/ccr-native-gate/v1.mjs').as_uri()]
    tool_boundary=len(matches)==1 and matches[0][1].get('enforceToolBoundary') is True
    if tool_boundary:expected['enforceToolBoundary']=True
    if binding.get('continuation_source_required') is True:
        if not tool_boundary:raise ValueError('Source continuation requires the fixed pre-tool writing boundary')
        expected.update(continuationSource=True,sourceCheckTimeoutMs=180000)
    if binding.get('continuation_facet_dispatch_required') is True:
        if not tool_boundary:raise ValueError('Facet continuation requires the fixed pre-tool writing boundary')
        expected.update(continuationFacet=True,facetCheckTimeoutMs=180000)
    if len(matches)!=1 or matches[0][1]!=expected:raise ValueError('Original V1 gate registration differs')
    destination=host.output/'gate-activation.json'
    root=host.work/'output/v1-gate-activation-captures'
    if destination.exists() or root.exists():raise ValueError('V1 activation must be fresh; no evidence reuse')
    before=occupancy.transaction(binding,'status')['state']
    agents=host.registered_agents()
    if not {packet['primary_agent'],*('ccr-'+owner for owner in binding['slots'])}.issubset({row['id'] for row in agents}):
        raise ValueError('Original full V1 agents not registered')
    session=host.create_activation_session(packet_sha256)
    capture_path=root/(session['id']+'.json');deadline=time.monotonic()+30
    while not capture_path.exists() and time.monotonic()<deadline:
        host.client_environment();time.sleep(.05)
    raw=custody.read(capture_path);capture=json.loads(raw);request=capture.get('request',{})
    observed=request.get('session',{})
    actual=host._api('session.get',session['id'])['data']
    exported=json.loads(custody.read(host.capture_session(session['id'],host.work/'output')))
    after=occupancy.transaction(binding,'status')['state']
    passed=(capture.get('format')=='ccr-native-v1-gate-activation-capture/v1'
        and capture.get('packet_sha256')==packet_sha256 and capture.get('occupancy_fingerprint')==before['fingerprint']
        and request.get('probe_kind')=='synthetic_absent_call' and request.get('event_type')=='session.created'
        and request.get('message')=='CCR_DISPATCH_DENIED: CCR V1 unique actual task call missing'
        and observed.get('id')==session['id']==actual.get('id')
        and observed.get('title')==session['title']==actual.get('title')
        and observed.get('parentID') is None and actual.get('parentID') is None
        and observed.get('directory')==str(host.work)==actual.get('directory')
        and request.get('agent') in {'ccr-'+owner for owner in binding['slots']}
        and exported.get('messages')==[] and before==after)
    writing_capture=None
    if tool_boundary:
        writing_path=host.work/'output/v1-tool-boundary-activation-captures'/(session['id']+'.json')
        while not writing_path.exists() and time.monotonic()<deadline:
            host.client_environment();time.sleep(.05)
        writing_capture=json.loads(custody.read(writing_path));writing_request=writing_capture.get('request',{})
        passed=(passed and writing_capture.get('packet_sha256')==packet_sha256
            and writing_capture.get('occupancy_fingerprint')==before['fingerprint']
            and writing_request.get('probe_kind')=='synthetic_absent_write_call'
            and writing_request.get('session',{}).get('id')==session['id']
            and writing_request.get('message')=='CCR_TOOL_BOUNDARY_DENIED: CCR V1 unique actual writing call missing'
            and not (host.work/'output/synthetic-not-written.json').exists())
    host.client_environment()
    record={'format':'ccr-native-v1-gate-activation/v1','host_binding':dict(host.binding),
        'packet_sha256':packet_sha256,'session':session,'capture_path':str(capture_path),
        'capture_sha256':custody.digest(raw),'capture':capture,'occupancy_unchanged':before==after,
        'gate_activation_verified':passed,'v1_synthetic_absent_call_refused':passed,
        'tool_boundary_enabled':tool_boundary,'synthetic_absent_write_probe_verified':bool(tool_boundary and passed),
        'synthetic_absent_write_capture':writing_capture,
        'permission_hook_activated':False,'actual_tool_dispatch_observed':False,
        'model_prompt_sent':False,'child_creation_requested':False,'technical_accepted':False,
        'full_run_authorized':False}
    delivery.publish(destination,record)
    if not passed:raise ValueError('V1 same-host absent-call probe unverified')
    return record
