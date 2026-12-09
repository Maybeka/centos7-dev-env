"""Python >=3.12: bounded stdin bridge for an actual OpenCode V2 hook.

Only original source authorization; no spawn/resume/release or repair. Native
context is supplied by the adapter, not model prose. Same-UID tampering is not
prevented by a checksum or this cooperative bookkeeping.
"""
import argparse
import json
from pathlib import Path
import sys
import re
import native_failure_custody as custody
import native_dispatch_gate as gate
import staged_occupancy as occupancy
import native_delivery as delivery
import staged_receipt as receipts

LIMIT=65536


def load_packet(packet_path,expected_sha256):
    raw=custody.read(packet_path)
    if len(raw)>occupancy.MAX_BYTES or custody.digest(raw)!=expected_sha256:raise ValueError('Original dispatch binding packet changed')
    packet=json.loads(raw)
    if isinstance(packet,dict) and packet.get('format')=='ccr-native-gate-bootstrap/v1':
        import native_gate_bootstrap
        packet=native_gate_bootstrap.resolve(packet_path,expected_sha256)
    fields={'format','occupancy_binding','manifest_path','primary_agent'}
    if (not isinstance(packet,dict) or not (
        packet.get('format')=='ccr-native-dispatch-hook-input/v1' and set(packet)==fields or
        packet.get('format')=='ccr-native-dispatch-hook-input/v2' and set(packet)==fields|{'receipt_binding'} or
        packet.get('format')=='ccr-native-dispatch-hook-input/v3' and set(packet)==fields|{'receipt_binding','bridge_binding'})):
        raise ValueError('Original dispatch hook packet required')
    binding=packet['occupancy_binding'];manifest_raw=custody.read(packet['manifest_path'])
    if custody.digest(manifest_raw)!=binding.get('manifest_sha256'):raise ValueError('Original hook manifest changed')
    manifest=json.loads(manifest_raw)
    owners=[task['id'] for task in manifest['tasks']]
    if len(owners)!=len(set(owners)) or set(binding['slots'])!=set(owners):raise ValueError('Hook must retain all original owners')
    if packet['format'].endswith('/v3'):
        import native_gate_bootstrap
        native_gate_bootstrap.verify_bridge_packet(packet)
    if packet['format'].endswith(('/v2','/v3')):
        rb=packet['receipt_binding'];native=rb['delivery']
        if (rb['slots']!=binding['slots'] or native.get('native_server')!=binding.get('native_server')
            or native['tasks_sha256']!=binding['manifest_sha256'] or native['tasks']!=packet['manifest_path']
            or native['work']!=str(Path(binding['occupancy']).parent.parent)):
            raise ValueError('Original hook receipt/manifest/host/work binding differs')
    return packet,binding


def decide(packet_path,expected_sha256,request):
    packet,binding=load_packet(packet_path,expected_sha256)
    facet_dispatch=binding.get('continuation_facet_dispatch_required') is True
    if (binding.get('continuation_facet_required') or packet.get('bridge_binding',{}).get('continuation_facet') is not None) and not facet_dispatch:
        raise ValueError('Facet continuation claim-only profile cannot authorize model dispatch')
    if packet.get('bridge_binding',{}).get('continuation_report') is not None:
        raise ValueError('Continuation report/reservation profile cannot authorize a model dispatch')
    if (not isinstance(request,dict) or set(request)!={'format','tool','parent','agent','message_id','call_id','input'}
            or request['format']!='ccr-native-dispatch-hook-request/v1' or request['tool']!='subagent'
            or not isinstance(request['input'],dict) or set(request['input'])!={'agent','requested_session'}
            or request['agent']!=packet['primary_agent']):
        raise ValueError('Actual native primary subagent hook context required')
    for key in ('message_id','call_id'):
        if not isinstance(request[key],str) or not 0<len(request[key])<=256 or '/' in request[key]:
            raise ValueError('Actual native invocation identity required')
    if facet_dispatch:
        if not packet['format'].endswith('/v3'):raise ValueError('New facet dispatch requires complete original V3 bridge')
        import native_continuation_facet_dispatch
        return native_continuation_facet_dispatch.authorize(packet['bridge_binding'],request['parent'],
            request['input']['agent'],request['message_id']+'/'+request['call_id'],
            requested_session=request['input']['requested_session'],primary_agent=packet['primary_agent'])
    if packet.get('bridge_binding',{}).get('continuation_source') is not None:
        import native_continuation_source
        return native_continuation_source.authorize(packet['bridge_binding'],request['parent'],
            request['input']['agent'],request['message_id']+'/'+request['call_id'],
            requested_session=request['input']['requested_session'],primary_agent=packet['primary_agent'])
    if request['input']['requested_session'] is not None and packet['format'].endswith(('/v2','/v3')):
        state=occupancy.transaction(binding,'status')['state']
        active=occupancy.replay(binding,state)['active'].get(request['input']['agent'][4:])
        if active is not None and active['slot'].startswith('followup-'):
            if not packet['format'].endswith('/v3'):
                raise ValueError('Facet dispatch requires complete V3 bridge packet')
            import native_facet_dispatch
            return native_facet_dispatch.authorize(binding,packet['bridge_binding'],request['parent'],
                request['input']['agent'],request['message_id']+'/'+request['call_id'],
                requested_session=request['input']['requested_session'],primary_agent=packet['primary_agent'])
        import native_corrected_dispatch
        return native_corrected_dispatch.authorize(binding,packet['receipt_binding'],request['parent'],
            request['input']['agent'],request['message_id']+'/'+request['call_id'],
            requested_session=request['input']['requested_session'],primary_agent=packet['primary_agent'])
    return gate.authorize(binding,request['parent'],request['input']['agent'],
        request['message_id']+'/'+request['call_id'],requested_session=request['input']['requested_session'],
        primary_agent=packet['primary_agent'])


def bind_after(packet_path,expected_sha256,request):
    packet,binding=load_packet(packet_path,expected_sha256)
    facet_dispatch=binding.get('continuation_facet_dispatch_required') is True
    if (binding.get('continuation_facet_required') or packet.get('bridge_binding',{}).get('continuation_facet') is not None) and not facet_dispatch:
        raise ValueError('Facet continuation claim-only profile cannot bind a review child')
    if packet.get('bridge_binding',{}).get('continuation_report') is not None:
        raise ValueError('Continuation report/reservation profile cannot bind a review child')
    expected={'format','tool','parent','child','agent','message_id','call_id','input','dispatch_status','child_id'}
    if (not isinstance(request,dict) or set(request)!=expected
            or request['format']!='ccr-native-dispatch-hook-after/v1' or request['tool']!='subagent'
            or request['agent']!=packet['primary_agent'] or request['dispatch_status'] not in ('running','completed')
            or not isinstance(request['input'],dict) or set(request['input'])!={'agent','requested_session'}
            or request['input']['requested_session'] is not None and not packet['format'].endswith(('/v2','/v3'))):
        raise ValueError('Actual original source after-hook context required')
    for key in ('message_id','call_id'):
        if not isinstance(request[key],str) or not 0<len(request[key])<=256 or '/' in request[key]:
            raise ValueError('Actual native after-hook invocation identity required')
    parent=request['parent'];child=request['child'];agent=request['input']['agent']
    work=Path(binding['occupancy']).parent.parent
    if (not isinstance(parent,dict) or not isinstance(child,dict) or not isinstance(agent,str)
            or not agent.startswith('ccr-task-') or parent.get('parentID') is not None
            or parent.get('agent')!=packet['primary_agent'] or parent.get('location',{}).get('directory')!=str(work)
            or child.get('id')!=request['child_id'] or child.get('parentID')!=parent.get('id')
            or child.get('agent')!=agent or child.get('location',{}).get('directory')!=str(work)):
        raise ValueError('Actual after-hook parent/child/owner namespace differs')
    owner=agent[4:];invocation=request['message_id']+'/'+request['call_id'];results=[]
    def guarded(_binding,_action,state,*_args):
        replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
        if active is None:raise ValueError('Original claim must remain active after dispatch')
        if active['slot'].startswith('followup-') and not packet['format'].endswith('/v3'):
            raise ValueError('Facet after-hook requires complete V3 bridge packet')
        requested=request['input']['requested_session']
        if (active['slot']=='source' and requested is not None or active['slot']!='source' and
            requested!=active['context']['admission']['session_id'] or requested is not None and requested!=child['id']):
            raise ValueError('Original phase/actual resumed session differs after dispatch')
        token=active['claim_id'];authorization=replay['dispatch_authorizations'].get(token)
        if (authorization is None or authorization['parent_id']!=parent['id'] or authorization['invocation']!=invocation
                or token in replay['native_invocations']):
            raise ValueError('After-hook requires one matching unbound original authorization')
        if facet_dispatch:
            import native_continuation_facet_dispatch
            native_continuation_facet_dispatch.verify_binding(packet['bridge_binding'],active,authorization,child['id'])
        event={'action':'bind-native','task_id':owner,'slot':active['slot'],'claim_id':token,
               'parent_id':parent['id'],'child_id':child['id'],'invocation':invocation}
        updated=occupancy.append(binding,state,event)  # Validate before any artifact write.
        root=work/'output/dispatch-hook-captures'
        if not root.exists():root.mkdir(mode=0o700)
        receipts.directory(root);destination=root/token;destination.mkdir(mode=0o700)
        delivery.publish(destination/'after-hook.json',{'format':'ccr-native-dispatch-hook-capture/v1',
            'packet_sha256':expected_sha256,'occupancy_prefix_fingerprint':state['fingerprint'],
            'request':request,'native_binding':event,'technical_accepted':False,'completion_established':False})
        results.append({'native_binding_observed':True,'task_id':owner,'claim_id':token,
            'child_id':child['id'],'claim_retained':True,'review_completed':False,'technical_accepted':False,
            'whole_staged_loop_accepted':False})
        return updated
    occupancy.transaction(binding,'transition',guard=guarded)
    return results[0]


def capture_activation(packet_path,expected_sha256,request):
    packet,binding=load_packet(packet_path,expected_sha256)
    parent=request.get('parent',{});work=Path(binding['occupancy']).parent.parent
    if (set(request)!={'format','parent','action','resources','message'}
        or request['format']!='ccr-native-gate-activation-hook/v1'
        or request['action']!='subagent' or len(request['resources'])!=1
        or request['resources'][0] not in {'ccr-'+owner for owner in binding['slots']}
        or request['message']!='CCR_DISPATCH_DENIED: Original dispatch context missing or changed'
        or parent.get('parentID') is not None or parent.get('agent')!=packet['primary_agent']
        or parent.get('location',{}).get('directory')!=str(work)
        or not re.fullmatch(r'ses_[A-Za-z0-9]+',parent.get('id',''))):
        raise ValueError('Actual missing-context permission activation required')
    root=work/'output/gate-activation-captures'
    if not root.exists():root.mkdir(mode=0o700)
    receipts.directory(root)
    delivery.publish(root/(parent['id']+'.json'),{'format':'ccr-native-gate-activation-capture/v1',
        'packet_sha256':expected_sha256,'request':request,'model_prompt_sent':False})
    return {'denial_observed':True,'technical_accepted':False}


def capture_v1_activation(packet_path,expected_sha256,request):
    packet,binding=load_packet(packet_path,expected_sha256)
    session=request.get('session',{});work=Path(binding['occupancy']).parent.parent
    probe=request.get('probe_kind')
    messages={'synthetic_absent_call':'CCR_DISPATCH_DENIED: CCR V1 unique actual task call missing',
        'synthetic_absent_write_call':'CCR_TOOL_BOUNDARY_DENIED: CCR V1 unique actual writing call missing'}
    title='CCR V1 activation '+expected_sha256+' '
    if (set(request)!={'format','session','agent','event_type','probe_kind','message'}
        or request['format']!='ccr-native-v1-gate-activation-hook/v1'
        or request['event_type']!='session.created' or probe not in messages
        or request['agent'] not in {'ccr-'+owner for owner in binding['slots']}
        or request['message']!=messages[probe]
        or session.get('parentID') is not None or session.get('directory')!=str(work)
        or not re.fullmatch(r'ses_[A-Za-z0-9]+',session.get('id',''))
        or not isinstance(session.get('title'),str) or not session['title'].startswith(title)
        or not re.fullmatch(r'[a-f0-9]{32}',session['title'][len(title):])):
        raise ValueError('Original V1 synthetic absent-call probe required')
    state=occupancy.transaction(binding,'status')['state']
    root=work/'output'/('v1-tool-boundary-activation-captures' if probe=='synthetic_absent_write_call' else 'v1-gate-activation-captures')
    if not root.exists():root.mkdir(mode=0o700)
    receipts.directory(root)
    delivery.publish(root/(session['id']+'.json'),{'format':'ccr-native-v1-gate-activation-capture/v1',
        'packet_sha256':expected_sha256,'request':request,'occupancy_fingerprint':state['fingerprint'],
        'model_prompt_sent':False,'actual_tool_dispatch_observed':False})
    return {'v1_probe_observed':True,'dispatch_authorized':False,'technical_accepted':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,required=True);parser.add_argument('--input-sha256',required=True)
    args=parser.parse_args(argv)
    try:
        raw=sys.stdin.buffer.read(LIMIT+1)
        if len(raw)>LIMIT:raise ValueError('Native hook request exceeds limit')
        request=json.loads(raw)
        if isinstance(request,dict) and request.get('format')=='ccr-native-tool-boundary/v1':
            from native_tool_boundary import check
            packet,_=load_packet(args.input,args.input_sha256)
            result=check(packet,request)
        else:result=(capture_v1_activation(args.input,args.input_sha256,request)
                if isinstance(request,dict) and request.get('format')=='ccr-native-v1-gate-activation-hook/v1'
                else capture_activation(args.input,args.input_sha256,request)
                if isinstance(request,dict) and request.get('format')=='ccr-native-gate-activation-hook/v1'
                else bind_after(args.input,args.input_sha256,request)
                if isinstance(request,dict) and request.get('format')=='ccr-native-dispatch-hook-after/v1'
                else decide(args.input,args.input_sha256,request))
        print(json.dumps(result));return 0
    except (OSError,ValueError,KeyError,TypeError) as error:
        print(json.dumps({'dispatch_authorized':False,'model_started':False,
            'technical_accepted':False,'whole_staged_loop_accepted':False,'reason':str(error)}));return 2


if __name__=='__main__':raise SystemExit(main())
