"""Pre-execution model-tool write confinement, not OS/same-UID isolation.

Only pinned staged entrypoints and literal argv are allowed. Read-only source
errors remain the CLI's responsibility; this gate does not invent coverage.
"""
import hashlib
import json
from pathlib import Path
import re
import shlex

import chip_review as review
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts

FLAGS={
    'continuation-facet-input':{'--current','--current-sha256','--task','--claim-id','--offset','--limit','--expect-input'},
    'source':{'--tasks','--task','--path','--offset','--limit'},
    'status':{'--tasks','--result','--read-proof','--require-read-proof'},
    'dispatch':{'--tasks','--result','--read-proof','--require-read-proof','--task','--offset','--limit','--all-tasks','--expect-ledger'},
    'authority':{'--tasks','--inventory','--page','--offset','--limit','--expect-inventory'},
    'trace-dispatch':{'--tasks','--authority','--plan','--task','--result','--evidence','--read-proof','--require-read-proof','--offset','--limit','--expect-state','--index-only'},
    'trace-plan':{'--tasks','--authority','--spec','--plan','--output'},
}
BOOLEAN={'--require-read-proof','--all-tasks','--page','--index-only'}
REPEAT={'--result','--read-proof','--evidence','--file'}


def options(argv,allowed):
    value={};i=0
    while i<len(argv):
        key=argv[i];i+=1
        if key not in allowed or key in value and key not in REPEAT:
            raise ValueError('Unknown, abbreviated, positional or duplicate command argument')
        if key in BOOLEAN:item=True
        else:
            if i>=len(argv) or argv[i].startswith('--'):raise ValueError('Missing literal command argument')
            item=argv[i];i+=1
        value.setdefault(key,[]).append(item)
    return value


def target(value):
    if not isinstance(value,str) or any(ord(c)<32 for c in value):raise ValueError('Literal absolute target required')
    path=Path(value)
    if not path.is_absolute() or path.resolve()!=path or any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError('Canonical absolute non-link target required')
    receipts.directory(path.parent)
    if path.exists():receipts.ordinary(path)
    return path


def planning(value,work,state):
    path=target(value)
    if path.parent!=work/'output/planning' or path.suffix!='.json':raise ValueError('Primary writes only planning JSON')
    if any(row['event'].get('context',{}).get('plan_path')==str(path) for row in state['events']):
        raise ValueError('Claimed planning input is immutable')
    return path


def check(packet,request):
    """Called only after the original bootstrap/bridge packet was verified."""
    required={'format','tool','caller','message_id','call_id','input'}
    if (not isinstance(request,dict) or set(request)!=required or request['format']!='ccr-native-tool-boundary/v1'
            or not isinstance(request['input'],dict)):
        raise ValueError('Actual native tool boundary context required')
    original=packet.get('bridge_binding')
    if not isinstance(original,dict):raise ValueError('Complete V3 bridge required for write confinement')
    native=original['receipts']['delivery'];work=Path(native['work']);caller=request['caller']
    if (not isinstance(caller,dict) or caller.get('location',{}).get('directory')!=str(work)
            or not re.fullmatch(r'ses_[A-Za-z0-9]+',caller.get('id',''))
            or any(not isinstance(request[k],str) or not request[k] or '/' in request[k] for k in ('message_id','call_id'))):
        raise ValueError('Tool caller/identity differs from original native workspace')
    config_path=receipts.ordinary(Path(native['environment']['OPENCODE_CONFIG']))
    if hashlib.sha256(config_path.read_bytes()).hexdigest()!=native['config_sha256']:
        raise ValueError('Original isolated configuration changed')
    config=review.load_json(config_path)
    agent=caller.get('agent');primary=agent==packet['primary_agent'] and caller.get('parentID') is None
    owner=agent[4:] if isinstance(agent,str) and agent.startswith('ccr-task-') else None
    if not primary and (owner not in original['receipts']['slots'] or not caller.get('parentID')):
        raise ValueError('Only the original primary or a bound source owner can use writing tools')
    configured=config.get('agent',{}).get(agent)
    if not isinstance(configured,dict):raise ValueError('Actual caller absent from original configured agents')
    bound=bridge.occupancy_binding(original)
    state_path=receipts.ordinary(Path(bound['occupancy'])/occupancy.STATE);before=state_path.read_bytes()
    state=json.loads(before);replay=occupancy.replay(bound,state)
    def owner_stage(replayed):
        stage=replayed['active'].get(owner)
        if stage is None:raise ValueError('Owner has no active stage; sealed/accepted attempts are immutable')
        authorization=replayed['dispatch_authorizations'].get(stage['claim_id'])
        invocation=replayed['native_invocations'].get(stage['claim_id'])
        if (authorization is None or authorization['parent_id']!=caller['parentID']
                or invocation is not None and invocation['child_id']!=caller['id']):
            raise ValueError('Owner tool lacks its actual authorized parent/stage')
        return stage
    active=owner_stage(replay) if not primary else None
    planning_target=None
    tool=request['tool'];args=request['input'];report_only=original.get('continuation_report') is not None
    if tool in ('write','edit'):
        if report_only:raise ValueError('Report/reservation profile cannot perform model writes')
        path=target(args.get('filePath'))
        if primary:planning_target=planning(str(path),work,state)
        elif str(path)!=original['receipts']['slots'][owner][active['slot']]:
            raise ValueError('Owner may write only its active stage result')
        result={'tool_allowed':True,'effect':'bound_planning_write' if primary else 'bound_owner_result_write'}
    elif tool in ('bash','shell'):
        command=args.get('command')
        if not isinstance(command,str) or not command or any(c in command for c in ('\x00','\n','\r')):
            raise ValueError('One literal command required; no multiline shell program')
        for name in ('workdir','cwd'):
            if args.get(name) is not None and args[name]!=str(work):raise ValueError('Shell working directory changed')
        argv=shlex.split(command)
        if not argv:raise ValueError('Empty command')
        stage=str(work/'bin/ccr-stage');cli=str(work/'bin/chip-review')
        executable=None
        if primary and argv[0]==stage:
            executable=stage
            if argv[1:]!=['--help']:
                paging={'--offset','--limit','--expect-queue'}
                parsed=options(argv[1:],{'--action','--task','--slot','--session','--claim-id','--plan','--observe-seconds'}|paging)
                action=parsed.get('--action',[None])[0]
                if action not in {'claim','seal','release','status','occupancy-status','report','await-stage','continuation-queue'}:
                    raise ValueError('Original stage action required')
                if action=='continuation-queue':
                    if (original.get('continuation_source') is None or report_only
                            or not set(parsed)<={'--action','--task'}|paging
                            or '--task' in parsed and parsed['--task'][0] not in original['receipts']['slots']):
                        raise ValueError('Source queue requires the original source continuation profile and read-only paging')
                elif set(parsed)&paging:raise ValueError('Only the continuation queue accepts stage paging')
                if action=='await-stage':
                    from native_stage_wait import supported
                    if (not {'--action','--task','--slot','--claim-id'}<=set(parsed)
                            or not set(parsed)<={'--action','--task','--slot','--claim-id','--observe-seconds'}
                            or parsed['--task'][0] not in original['receipts']['slots']
                            or not supported(original,parsed['--slot'][0]) or not parsed['--claim-id'][0]):
                        raise ValueError('Primary wait requires a supported profile and exact stage arguments')
                elif '--observe-seconds' in parsed:raise ValueError('Only stage wait accepts an observation window')
                if report_only and action not in {'status','occupancy-status','report'}:
                    raise ValueError('Report/reservation profile cannot mutate stages')
        elif not report_only and argv[0] in ('chip-review',cli):
            executable=cli
            if argv[1:] not in (['--help'],['runtime-info']):
                if len(argv)<2 or argv[1] not in FLAGS:raise ValueError('Use fixed stage entry; ordinary report/collect/validate and generic commands are disabled')
                cmd=argv[1];parsed=options(argv[2:],FLAGS[cmd])
                if cmd=='continuation-facet-input':
                    from native_continuation_facet_claim import context_enabled,descriptor
                    if not context_enabled(original):raise ValueError('Handoff paging requires its original explicit context profile')
                    current,digest=descriptor(original)
                    selected=parsed.get('--task',[None])[0];stage=replay['active'].get(selected)
                    if (parsed.get('--current')!=[str(current)] or parsed.get('--current-sha256')!=[digest]
                            or stage is None or parsed.get('--claim-id')!=[stage['claim_id']]
                            or not primary and selected!=owner):
                        raise ValueError('Handoff paging must retain the actual original claim and namespace')
                elif parsed.get('--tasks')!=[native['tasks']]:raise ValueError('Command must retain the original manifest')
                if not primary and (cmd not in {'source','authority','continuation-facet-input'} or cmd in {'source','continuation-facet-input'} and parsed.get('--task')!=[owner]):
                    raise ValueError('Owner shell is limited to its source/authority reads and compiler bridge')
                for key,expected in (('--authority',original['authority']),('--inventory',original['authority'])):
                    if key in parsed and parsed[key]!=[expected]:raise ValueError('Original full authority required')
                if cmd=='authority' and ('--inventory' not in parsed or '--page' not in parsed):
                    raise ValueError('Only frozen authority paging is allowed')
                if '--output' in parsed:planning_target=planning(parsed['--output'][0],work,state)
        elif not primary and not report_only and argv[0]==str(work/'bin'/('ccr-evidence-'+owner)):
            executable=argv[0]
            options(argv[1:],{'--filelist','--file','--tool','--startup-timeout','--request-timeout','--total-timeout'})
        else:raise ValueError('Shell executable is not an original scoped entrypoint')
        run_path=receipts.ordinary(work.parent/'commissioned-run.json');run=review.load_json(run_path)
        if run['staged_bridge_binding']!=original:raise ValueError('Current tool bridge differs from original commissioning')
        executable_path=receipts.ordinary(Path(executable))
        if hashlib.sha256(executable_path.read_bytes()).hexdigest()!=run['protected_input_hashes'].get(executable):
            raise ValueError('Original scoped executable bytes changed')
        # Re-serialize argv, do not execute the original shell string. All
        # command substitutions/operators in argument values become literals.
        # Preserve the documented basename for source read-proof compatibility.
        result={'tool_allowed':True,'effect':'scoped_literal_command','canonical_command':shlex.join(argv)}
    else:raise ValueError('Unsupported mutating tool; no patch/multiedit bypass')
    after=json.loads(state_path.read_bytes());latest=occupancy.replay(bound,after)
    if (hashlib.sha256(config_path.read_bytes()).hexdigest()!=native['config_sha256']
            or not primary and owner_stage(latest)!=active):
        raise ValueError('Configuration or stage changed during tool decision')
    if planning_target is not None:planning(str(planning_target),work,after)
    return {**result,'model_dispatched':False,'review_completed':False,'os_isolation_proven':False}
