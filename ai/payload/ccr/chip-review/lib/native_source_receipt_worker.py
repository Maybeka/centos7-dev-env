"""Python >=3.12: source receipt capture in the original child environment.

No model, result generation, release or global environment mutation. Called
only after the coordinator verified a native terminal and inactive child.
"""
import argparse
import json
from pathlib import Path

import native_failure_custody as custody
import staged_occupancy as occupancy
import staged_receipt as receipts


def seal(path,sha256,owner,session):
    raw=custody.read(path)
    if custody.digest(raw)!=sha256:raise ValueError('Original source receipt worker input changed')
    spec=json.loads(raw)
    if (set(spec)!={'format','occupancy_binding','receipt_binding'}
        or spec['format']!='ccr-native-success-report-input/v1'):
        raise ValueError('Original source supervisor input required')
    binding=spec['occupancy_binding'];receipt=spec['receipt_binding'];result=[]
    if (binding['slots']!=receipt['slots'] or binding.get('native_server')!=receipt['delivery'].get('native_server')
        or binding.get('manifest_sha256')!=receipt['delivery']['tasks_sha256']):
        raise ValueError('Source worker original manifest/host/slots differ')
    def finalize(commit):
        def guard(_binding,_action,state,*_args):
            replay=occupancy.replay(binding,state);active=replay['active'].get(owner)
            native=replay['native_invocations'].get(active['claim_id']) if active else None
            if (not active or active['slot']!='source' or not native or native['child_id']!=session):
                raise ValueError('Original active source/native child required for receipt capture')
            result.append(commit())
            return state  # Capture only; no completion/release event.
        occupancy.transaction(binding,'status',guard=guard)
        return result[0]
    return receipts.seal(receipt,owner,'source',session,finalize=finalize)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,required=True);parser.add_argument('--input-sha256',required=True)
    parser.add_argument('--owner',required=True);parser.add_argument('--session',required=True)
    args=parser.parse_args(argv)
    try:
        print(json.dumps({'receipt':seal(args.input,args.input_sha256,args.owner,args.session)}));return 0
    except (OSError,ValueError,KeyError,TypeError) as error:
        print(json.dumps({'receipt_captured':False,'reason':str(error),'occupancy_released':False}));return 2


if __name__=='__main__':raise SystemExit(main())
