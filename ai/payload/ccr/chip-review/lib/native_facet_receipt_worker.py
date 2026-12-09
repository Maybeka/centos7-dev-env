"""Python >=3.12: original facet seal in its child environment, no model."""
import argparse
import json
from pathlib import Path
import native_failure_custody as custody
import staged_bridge as bridge


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,required=True);parser.add_argument('--input-sha256',required=True)
    parser.add_argument('--owner',required=True);parser.add_argument('--session',required=True)
    parser.add_argument('--phase',required=True);parser.add_argument('--claim-id',required=True)
    args=parser.parse_args(argv)
    try:
        raw=custody.read(args.input)
        if custody.digest(raw)!=args.input_sha256:raise ValueError('Original facet worker input changed')
        spec=json.loads(raw)
        if set(spec)!={'format','bridge_binding'} or spec['format'] not in ('ccr-native-facet-coordinator-input/v1','ccr-native-correction-coordinator-input/v1'):
            raise ValueError('Original full facet coordinator binding required')
        if (spec['format']=='ccr-native-facet-coordinator-input/v1' and not args.phase.startswith('followup-')
            or spec['format']=='ccr-native-correction-coordinator-input/v1' and args.phase!='corrected'):
            raise ValueError('Original coordinator phase required')
        result=bridge.run(spec['bridge_binding'],'seal',args.owner,args.phase,args.session,args.claim_id)
        print(json.dumps(result,ensure_ascii=False));return 0 if result['status']=='recorded' else 2
    except (OSError,ValueError,KeyError,TypeError) as error:
        print(json.dumps({'receipt_captured':False,'reason':str(error),'occupancy_released':False}));return 2


if __name__=='__main__':raise SystemExit(main())
