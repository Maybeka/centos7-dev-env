"""Commission a fresh full-scope preparation on an already owned native host.

No model launch, baseline reset, global environment mutation or recovery.
"""
import copy
import json
from pathlib import Path
import sys

import native_delivery as delivery
import native_gate_activation
import native_gate_bootstrap
import native_server_route
import review_snapshot
import staged_bridge as bridge
import staged_occupancy as occupancy


def verify_prepared(output,run):
    config_path=output/'opencode.json'
    for name,expected in run['protected_input_hashes'].items():
        if Path(name).is_symlink() or not Path(name).is_file() or delivery.digest(Path(name))!=expected:
            raise ValueError('Protected prepared input changed: '+name)
    if run['protected_input_hashes'].get(str(config_path))!=delivery.digest(config_path):
        raise ValueError('Prepared isolated configuration changed')
    config=json.loads(config_path.read_bytes());pid,mid=run['model'].split('/',1)
    budget=run['model_budget']
    context=budget.get('context_tokens');generated=budget.get('output_tokens')
    if (type(context) is not int or not 32768<=context<=1000000 or type(generated) is not int
        or not 1024<=generated<=384000 or generated>=context):
        raise ValueError('Prepared model budget invalid')
    if config.get('providers',config.get('provider',{}))[pid]['models'][mid]['limit']!={
        'context':budget['context_tokens'],'output':budget['output_tokens']}:
        raise ValueError('Prepared model limits changed')
    review_snapshot.verify(run['snapshot'])


def commission(output,run,host):
    output=Path(output).resolve();planned=run.get('persistent_native_host',{})
    checkpoint=output/'before-native-host.json'
    if (run.get('status')!='prepared' or planned.get('state')!='pending_commission'
        or not run.get('occupancy_initialization_deferred') or checkpoint.exists() or (output/'commissioned-run.json').exists()
        or any((output/name).exists() for name in ('events.jsonl','staged-execution-audit.json'))):
        raise ValueError('Native host commissioning requires untouched pending preparation')
    verify_prepared(output,run)
    binding=copy.deepcopy(run['staged_bridge_binding']);native=binding['receipts']['delivery']
    if (Path(binding['occupancy'])/occupancy.STATE).exists() or list(Path(binding['receipts']['output']).iterdir()):
        raise ValueError('Existing occupancy or receipts must not be rebound/reset')
    if any(Path(path).exists() for paths in binding['receipts']['slots'].values() for path in paths.values()):
        raise ValueError('Existing owner attempts must not be commissioned')
    env=host.client_environment()
    if (str(host.work)!=run['work'] or host.executable!=str(Path(native['opencode']).resolve())
        or host.output.parent.resolve()!=output
        or any(env.get(key)!=value for key,value in native['environment'].items())):
        raise ValueError('Owned host namespace differs from prepared native exporter')
    library=Path(__file__).resolve().parent
    if native.get('runtime_module_root')!=str(library):raise ValueError('Original commissioned runtime library differs')
    renderings=[(Path(run['native_delivery_bridge']),'native_delivery',native),
        (Path(run['staged_bridge']),'staged_bridge',binding)]
    if [path for path,_,_ in renderings]!=[host.work/'bin/ccr-native-delivery',host.work/'bin/ccr-stage']:
        raise ValueError('Commission bridge paths differ from fixed original entrypoints')
    native['native_server']=dict(host.binding);native_server_route.route(native,env)
    delivery.publish(checkpoint,run)
    result=copy.deepcopy(run);result['native_delivery_binding']=native;result['staged_bridge_binding']=binding
    for path,module,arguments in renderings:
        path.chmod(0o755)
        path.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(library))+
            ')\nfrom '+module+' import main\nsys.exit(main('+repr(arguments)+'))\n')
        path.chmod(0o555);result['protected_input_hashes'][str(path)]=delivery.digest(path)
    native_gate_bootstrap.commission(host,planned['bootstrap_path'],planned['bootstrap_sha256'],binding)
    occupancy.transaction(bridge.occupancy_binding(binding),'init')
    bridge.check(binding,environment=env)
    activation=native_gate_activation.verify(host,planned['bootstrap_path'],planned['bootstrap_sha256'])
    result['occupancy_initialization_deferred']=False
    result['persistent_native_host']={'state':'commissioned','binding':dict(host.binding),
        'execution_adapter_enabled':False,'checkpoint_sha256':delivery.digest(checkpoint),
        'bootstrap_path':planned['bootstrap_path'],'bootstrap_sha256':planned['bootstrap_sha256'],
        'gate_activation':activation}
    # Preserve the preparation record; do not turn it into a mutable baseline.
    delivery.publish(output/'commissioned-run.json',result)
    return result,env
