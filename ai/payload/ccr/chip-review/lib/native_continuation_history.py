"""Per-decision lineage memo with exact dependency rechecks, never a disk cache.

Only read-only plan reconstruction is memoized. No live process observations,
claims, dispatch permissions or generated completions are cached.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import copy
from pathlib import Path

import chip_review as review
import native_delivery as delivery
import staged_receipt as receipts

MAX_DEPTH=64
_audit=ContextVar('ccr_readonly_continuation_ancestry',default=None)


def check_inputs(plan):
    pins=plan.get('retained_files_sha256');runtime=plan.get('planner_runtime_sha256')
    if not isinstance(pins,dict) or not pins or not isinstance(runtime,dict) or not runtime:
        raise ValueError('Original retained and planner runtime identities required')
    for name,expected in {**pins,**runtime}.items():
        if name in pins and name in runtime and pins[name]!=runtime[name]:
            raise ValueError('Conflicting retained/planner bytes')
        path=receipts.ordinary(Path(name))
        if delivery.digest(path)!=expected:raise ValueError('Retained lineage input changed')
    roots=[Path(name).parent for name in runtime if Path(name).name=='native_continuation_plan.py']
    if len(roots)!=1:raise ValueError('One original planner library required')
    from native_host import runtime_inventory
    if runtime_inventory(roots[0])!=runtime:raise ValueError('Original planner inventory changed')
    predecessor=receipts.ordinary(Path(plan['predecessor']))
    if delivery.digest(predecessor)!=plan['predecessor_sha256']:raise ValueError('Original lineage predecessor changed')
    binding=review.load_json(predecessor)['staged_bridge_binding'];receipt=binding['receipts'];native=receipt['delivery']
    contexts=[binding[key] for key in ('continuation_report','continuation_source','continuation_facet') if binding.get(key) is not None]
    if len(contexts)>1:raise ValueError('Conflicting continuation profiles')
    if contexts:
        profile=contexts[0]
        if delivery.digest(receipts.ordinary(Path(profile['plan'])))!=profile['plan_sha256']:
            raise ValueError('Original copied ancestral plan changed')
    root=Path(native['work'])/'output';receipt_root=Path(receipt['output'])
    visible={str(p) for name in ('admission.json','review-failure.json','failure.json') for p in root.rglob(name)}
    visible.update(str(p) for p in receipt_root.glob('*/receipt.json'))
    evidence=root/'evidence'
    visible.update(str(p) for p in evidence.glob('task-*/*.json'))
    def observable(name):
        path=Path(name)
        return (path.is_relative_to(root) and path.name in {'admission.json','review-failure.json','failure.json'}
            or path.parent.parent==receipt_root and path.name=='receipt.json'
            or path.parent.parent==evidence and path.suffix=='.json' and path.parent.name.startswith('task-'))
    if visible!={name for name in pins if observable(name)}:
        raise ValueError('Retained lineage artifact inventory changed')
    env={**native['environment'],'CCR_NATIVE_AUTH_FILE':native['native_server']['authentication_file']}
    # Includes native module inventory (new/deleted files), config, private
    # authentication and snapshot. It never contacts the old native service.
    manifest=delivery.check(native,environment=env)
    receipts.layout(receipt,manifest)


@contextmanager
def audit_scope():
    existing=_audit.get()
    if existing is not None:
        yield existing
        return
    state={'memo':{},'stack':[]};token=_audit.set(state)
    try:
        yield state
        for plan in state['memo'].values():check_inputs(plan)
    finally:_audit.reset(token)


def reconstruct(key,compute):
    with audit_scope() as state:
        identity=key[0]
        if identity in state['stack'] or len(state['stack'])>=MAX_DEPTH:
            raise ValueError('Cyclic or over-depth continuation history; no partial inheritance')
        if key in state['memo']:
            check_inputs(state['memo'][key])
            return copy.deepcopy(state['memo'][key])
        state['stack'].append(identity)
        try:
            result=compute()
            state['memo'][key]=copy.deepcopy(result)
            return result
        finally:state['stack'].pop()
