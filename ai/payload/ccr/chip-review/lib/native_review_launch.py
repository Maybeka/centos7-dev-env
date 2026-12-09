"""Native V1 interactive launcher for an existing frozen preparation.

Use a fresh native session, including for explicit source continuation.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import termios
import time

import native_commission
import native_delivery as delivery
import native_failure_custody as custody
from native_primary_connection import PrimaryConnection
from native_v1_host import NativeV1Host
import staged_bridge as bridge
import staged_occupancy as occupancy
import native_sdk_seed


def load_prepared(path,*,continuation_source=False):
    path=Path(path).absolute()
    if path.name!='test-run.json':raise ValueError('Original pending preparation test-run.json required; not a commissioned record')
    run=json.loads(custody.read(path));output=path.parent
    if run.get('continuation_facet_profile') or run.get('staged_bridge_binding',{}).get('continuation_facet'):
        raise ValueError('Internal facet claim-only profile cannot launch interactive review')
    source_profile=run.get('continuation_source_profile')
    source_binding=run.get('staged_bridge_binding',{}).get('continuation_source')
    if bool(source_profile or source_binding)!=continuation_source or continuation_source and not (source_profile and source_binding):
        raise ValueError('Explicit --continuation-source must match a fresh source-only preparation')
    if run.get('continuation_report_profile') or run.get('staged_bridge_binding',{}).get('continuation_report'):
        raise ValueError('Continuation report-only preparation cannot launch interactive review; new-session dispatch integration pending')
    native_commission.verify_prepared(output,run)
    if (run.get('native_major')!=1 or run.get('persistent_native_host',{}).get('state')!='pending_commission'
        or not run.get('occupancy_initialization_deferred')):
        raise ValueError('Fresh pending V1 preparation required; no implicit host recovery')
    if any((output/name).exists() for name in ('native-host','before-native-host.json','commissioned-run.json')):
        raise ValueError('Existing host/commission artifacts retained; do not restart')
    native=run['staged_bridge_binding']['receipts']['delivery']
    if native.get('runtime_module_root')!=str(Path(__file__).resolve().parent):
        raise ValueError('Preparation must pin this installed runtime library')
    native_sdk_seed.verify_profile(output,run.get('native_sdk_provision'),run['protected_input_hashes'])
    return output,run


def predecessor_stop(run):
    from native_continuation_report import context
    from native_process_observation import observe

    original=run['staged_bridge_binding']
    profile=context(original)
    work=Path(run['work'])
    plan_path=work/'input/continuation-plan.json'
    if profile!=original.get('continuation_source') or profile['plan']!=str(plan_path):
        raise ValueError('Original fixed source continuation plan required')
    raw=custody.read(plan_path)
    if custody.digest(raw)!=profile['plan_sha256']:
        raise ValueError('Original source continuation plan changed')
    plan=json.loads(raw)
    record=observe(plan,Path(plan['original_inputs']['tasks']),Path(plan['original_inputs']['authority']))
    if record.get('known_native_processes_inactive_observed') is not True:
        raise ValueError('Predecessor inactivity could not be established: '+record['reason'])
    return record


def child_environment(output,run,base):
    env=dict(base)
    for key in ('OPENCODE_CONFIG_CONTENT','OPENCODE_PASSWORD','OPENCODE_SERVER_PASSWORD',
        'CCR_NATIVE_SERVER_URL','CCR_NATIVE_SERVER_ID','CCR_NATIVE_SERVER_PASSWORD','CCR_NATIVE_AUTH_FILE'):
        env.pop(key,None)
    native=run['staged_bridge_binding']['receipts']['delivery']
    expected={**{'XDG_'+name.upper()+'_HOME':str(output/('xdg-'+name)) for name in ('data','config','cache','state')},
        'OPENCODE_CONFIG':str(output/'opencode.json'),'OPENCODE_CONFIG_DIR':str(output/'config-dir')}
    if native['environment']!=expected:raise ValueError('Original isolated namespace differs from prepared directory')
    env.update(expected);env.update(CCR_PYTHON=sys.executable,CCR_ENV_FILE=str(output/'absent.env'),
        PWD=run['work'],OPENCODE_DISABLE_MODELS_FETCH='true',
        OPENCODE_DISABLE_PROJECT_CONFIG='true',
        OPENCODE_EXPERIMENTAL_BACKGROUND_SUBAGENTS='true',
        OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX=str(run['model_budget']['output_tokens']))
    # Dependency installation is not implicit authority to use a public
    # registry. Missing extra provider SDKs must be provisioned explicitly.
    env.update(npm_config_offline='true',NPM_CONFIG_OFFLINE='true',
        npm_config_userconfig=str(output/'absent.npmrc'),
        npm_config_globalconfig=str(output/'absent-global.npmrc'))
    env['PATH']=str(Path(run['work'])/'bin')+os.pathsep+str(Path(__file__).resolve().parent.parent/'bin')+os.pathsep+env.get('PATH','')
    from native_runtime_io import apply
    apply(output,run,env)
    if run.get('configured_provider_source'):
        source=run['configured_provider_source']
        if source not in run['protected_input_hashes'] or delivery.digest(Path(source))!=run['protected_input_hashes'][source]:
            raise ValueError('Selected provider source is not the original protected input')
        from native_configured_provider import selected
        selected(source,run['model'],env)
    return env


def terminate_client(process):
    if process is None or process.poll() is not None:return
    # Native UI shares the user's foreground terminal; never signal its
    # inherited process group (which includes the launcher or user's shell).
    process.terminate()
    try:process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill();process.wait(timeout=5)


def interactive(output,run,env):
    native=run['staged_bridge_binding']['receipts']['delivery']
    with NativeV1Host(native['opencode'],run['work'],env,output/'native-host') as host:
        commissioned,_=native_commission.commission(output,run,host)
        connection=PrimaryConnection(host,commissioned['staged_bridge_binding'],host.work/'output/primary-connection')
        client=None
        terminal_state=termios.tcgetattr(sys.stdin.fileno()) if sys.stdin.isatty() else None
        try:
            connection.start()
            client=subprocess.Popen(connection.attach_command(),cwd=host.work,env=host.client_environment())
            while client.poll() is None:
                host.client_environment();snapshot=connection.runtime.snapshot()
                if snapshot['error'] or snapshot['status']!='running':
                    raise ValueError('Native bookkeeping stopped; keep evidence and refuse continued UI')
                time.sleep(.25)
        finally:
            try:terminate_client(client)
            finally:
                try:
                    try:
                        if connection.session is not None:
                            final=connection.output/'native-final-session';final.mkdir(mode=0o700)
                            host.capture_session(connection.session['id'],final)
                    finally:
                        if connection.runtime is not None:connection.stop()
                finally:
                    if terminal_state is not None:termios.tcsetattr(sys.stdin.fileno(),termios.TCSANOW,terminal_state)
        state=occupancy.transaction(bridge.occupancy_binding(commissioned['staged_bridge_binding']),'status')['state']
        active=occupancy.replay(bridge.occupancy_binding(commissioned['staged_bridge_binding']),state)['active']
        delivery.publish(output/'native-interactive-terminal.json',{'format':'ccr-native-interactive-terminal/v1',
            'client_exit_code':client.returncode,'active_claims_retained':len(active),
            'launcher_sent_model_prompt':False,'technical_accepted':False,'full_review_accepted':False,
            'scope':'Native UI exit is not review completion; existing results require independent report validation'})
        return 3 if active else client.returncode


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepared-run',type=Path,required=True)
    parser.add_argument('--interactive',action='store_true',help='Explicitly open native TUI; user input may call the configured model')
    parser.add_argument('--continuation-source',action='store_true',help='Explicit source-only continuation in a fresh native host')
    args=parser.parse_args(argv)
    try:
        output,run=load_prepared(args.prepared_run,continuation_source=args.continuation_source)
        if not args.interactive:
            stopped=predecessor_stop(run) if args.continuation_source else None
            print(json.dumps({'format':'ccr-native-launch-preflight/v1','passed':True,'original_owners':len(run['original_remaining_task_ids']),
                **({'known_predecessor_processes_inactive':True} if stopped else {}),
                'host_started':False,'model_prompt_sent':False,'credentials_checked':False,'full_review_accepted':False}));return 0
        if not sys.stdin.isatty() or not sys.stdout.isatty():raise ValueError('Interactive native TUI requires a real terminal; no hidden/noninteractive fallback')
        env=child_environment(output,run,os.environ)
        if args.continuation_source:
            stopped=predecessor_stop(run)
            delivery.publish(output/'predecessor-stop-observation.json',stopped)
        return interactive(output,run,env)
    except (OSError,ValueError,KeyError,TypeError) as error:
        print('CCR native launch: '+str(error),file=sys.stderr);return 2
    except KeyboardInterrupt:
        print('CCR native launch: interrupted; retained artifacts are not review acceptance',file=sys.stderr);return 130


if __name__=='__main__':raise SystemExit(main())
