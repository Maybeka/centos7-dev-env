"""Read-only predecessor audit for an EXPLICIT new isolated review attempt.

No host/claim/session creation, release, dispatch or inherited-completion event.
A plan is not execution: future preparation/report adapters must reverify it.
Original sessions remain historical identities, never new-session read proofs.
"""
from pathlib import Path
import json

import chip_review as review
import native_delivery as delivery
import native_report_gate as gates
import staged_bridge as bridge
import staged_occupancy as occupancy
import staged_receipt as receipts
import native_continuation_history as history
import review_snapshot
from traceability import verify_inventory,matrix_policy
from trace_assignment import work_id

FORMAT='ccr-native-new-attempt-continuation-plan/v1'


def destination(plan,tasks,output):
    """Reject overlapping preparation writes after verify(), before commands.

    This is a layout guard, not an OS sandbox or all-writer stop proof.
    Resolve existing aliases so a symlink cannot hide a protected directory.
    """
    output=Path(output).resolve()
    predecessor=Path(plan['predecessor'])
    native=review.load_json(predecessor)['staged_bridge_binding']['receipts']['delivery']
    snapshot=Path(review.load_json(Path(tasks))['snapshot']['root'])
    roots=[predecessor.parent,snapshot,Path(__file__).resolve().parent.parent,
           Path(native['runtime_module_root']).parent]
    for name in plan['retained_files_sha256']:
        ancestor=Path(name)
        if ancestor.name=='commissioned-run.json':
            roots.append(ancestor.parent)
            previous_native=review.load_json(ancestor)['staged_bridge_binding']['receipts']['delivery']
            roots.append(Path(previous_native['runtime_module_root']).parent)
    for root in roots:
        if not root.is_absolute():raise ValueError('Absolute retained namespace required')
        root=root.resolve()
        if output.is_relative_to(root) or root.is_relative_to(output):
            raise ValueError('Continuation preparation overlaps retained namespace, snapshot or runtime')
    for retained in plan['retained_files_sha256']:
        path=Path(retained)
        if not path.is_absolute():raise ValueError('Absolute retained file required')
        path=path.resolve()
        if path.is_relative_to(output) or output.is_relative_to(path):
            raise ValueError('Continuation preparation overlaps a retained dependency')
    return output


def partition(manifest,inventory,validation,selection):
    """Pure partition; callers MUST independently authenticate validation first."""
    owners=[t['id'] for t in manifest['tasks']]
    identities=[(g['kind'],i['id']) for g in inventory['lists'] for i in g['items']]
    if not owners or len(owners)!=len(set(owners)) or not identities or len(identities)!=len(set(identities)):
        raise ValueError('Original nonempty unique owner/item scope required')
    if (validation.get('manifest_fingerprint')!=manifest['fingerprint']
            or selection.get('manifest_fingerprint')!=manifest['fingerprint']):
        raise ValueError('Predecessor validation/selection belongs to another manifest')
    ledger=validation['completion'];rows=ledger['tasks']
    if len(rows)!=len(owners) or {r['task_id'] for r in rows}!=set(owners):
        raise ValueError('Predecessor ledger narrowed or duplicated original owner scope')
    selected={r['task_id']:r for r in selection['selected']}
    if len(selected)!=len(selection['selected']) or not set(selected)<=set(owners):
        raise ValueError('Selected predecessor owners differ')
    gate=validation['native_completion_gate']
    if gate.get('status')!='verified':raise ValueError('Predecessor native content audits incomplete')
    allowed=gate['allowed_source_results'];inherited=[];redo=[]
    # Never silently inherit a result after discarding rejected technical data.
    rejected=(validation.get('rejected') or any(validation.get(k,{}).get('rejected')
              for k in ('forward_risks','assumptions','questions'))
              or validation['traceability'].get('rejected_observations'))
    by_owner={r['task_id']:r for r in rows}
    for owner in owners:
        row=by_owner[owner]
        owner=row['task_id'];chosen=selected.get(owner)
        if (not rejected and row.get('status')=='completed' and row.get('native_completion')=='verified'
                and chosen is not None and chosen['receipt_status']=='recorded'
                and row.get('result_file')==chosen['result']==allowed.get(owner)
                and owner not in gate['active_owner_ids'] and owner not in gate['failed_owner_ids']):
            delivery_record=chosen['delivery']
            inherited.append({**{k:chosen[k] for k in ('task_id','slot','result','result_sha256','receipt_fingerprint')},
                'historical_session_id':delivery_record['session_id'],'read_proof':delivery_record['proof'],
                'read_proof_sha256':delivery_record['proof_sha256']})
        else:redo.append(owner)
    matrix=validation['traceability'];policy=matrix_policy(inventory['spec'])
    if (matrix.get('manifest_fingerprint')!=manifest['fingerprint']
            or matrix.get('inventory_fingerprint')!=inventory['fingerprint'] or matrix.get('policy')!=policy):
        raise ValueError('Original matrix identity/policy differs')
    matrix_rows=matrix['rows'];by_id={(r['kind'],r['id']):r for r in matrix_rows}
    if len(matrix_rows)!=len(by_id) or set(by_id)!=set(identities):
        raise ValueError('Original matrix items narrowed or duplicated')
    complete=[];pending=[];inherited_ids={r['task_id'] for r in inherited}
    for kind,identity in identities:
        row=by_id[(kind,identity)]
        fields=policy['required_facets'][kind]+(['execution'] if policy['require_execution'] else [])
        if row['required_facets']!=policy['required_facets'][kind]:
            raise ValueError('Original required facets differ')
        for field in fields:
            key=work_id(manifest,inventory,kind,identity,field)
            claims=row.get('facets',{}).get(field,{}).get('contributions',[])
            done=(field not in row['unreviewed_facets'] and bool(claims)
                  and all(c.get('task_id') in inherited_ids for c in claims))
            (complete if done else pending).append(key)
    return {'original_owner_ids':owners,'source_file_assignments':sum(len(t['files']) for t in manifest['tasks']),
        'original_authority_items':[{'kind':k,'id':i} for k,i in identities],
        'inheritable_source_results':inherited,'source_owner_ids_to_redo':redo,
        'required_work_count':len(complete)+len(pending),
        'inheritable_reviewed_work_ids':sorted(complete),'pending_work_ids':sorted(pending),
        'source_completion_is_not_facet_completion':True,'input_authenticity_verified':False}


def build(predecessor,expected_sha256,tasks,authority):
    path=receipts.ordinary(Path(predecessor).absolute())
    if path.resolve()!=path or path.name!='commissioned-run.json' or delivery.digest(path)!=expected_sha256:
        raise ValueError('Explicit original canonical predecessor required')
    key=(str(path),expected_sha256,str(Path(tasks).absolute()),str(Path(authority).absolute()))
    return history.reconstruct(key,lambda:_build(path,expected_sha256,tasks,authority))


def _build(predecessor,expected_sha256,tasks,authority):
    """Recompute original native/receipt/writer/read/technical content, no writes.

    Explicit original private descriptor is required for its existing binding;
    no global user configuration fallback and no native service requests.
    """
    predecessor=receipts.ordinary(Path(predecessor).absolute())
    if (predecessor.resolve()!=predecessor or predecessor.name!='commissioned-run.json'
            or delivery.digest(predecessor)!=expected_sha256):
        raise ValueError('Original commissioned predecessor bytes required')
    run=review.load_json(predecessor);binding=run['staged_bridge_binding'];rb=binding['receipts'];native=rb['delivery']
    environment=dict(native['environment']);host=native.get('native_server',{})
    if not host.get('authentication_file'):raise ValueError('Original private native descriptor required')
    environment['CCR_NATIVE_AUTH_FILE']=host['authentication_file']
    old_manifest=delivery.check(native,environment=environment)
    manifest=review.load_json(receipts.ordinary(Path(tasks).absolute()))
    inventory=review.load_json(receipts.ordinary(Path(authority).absolute()))
    if delivery.digest(tasks)!=native['tasks_sha256'] or manifest!=old_manifest:
        raise ValueError('Continuation must retain exact original manifest/snapshot/scope')
    if delivery.digest(authority)!=binding['authority_sha256'] or review.load_json(Path(binding['authority']))!=inventory:
        raise ValueError('Continuation must retain full original authority and contexts')
    verify_inventory(manifest,inventory);receipts.layout(rb,manifest)
    work=Path(native['work']);bound=bridge.occupancy_binding(binding)
    if Path(bound['occupancy'])!=work/'output/stage-occupancy':raise ValueError('Original occupancy namespace required')
    statepath=receipts.ordinary(Path(bound['occupancy'])/occupancy.STATE)
    # Never call occupancy.transaction(status): even that rewrites old state.
    state_raw=statepath.read_bytes();state=json.loads(state_raw);occupancy.replay(bound,state)
    root=work/'output';paths=sorted(root.rglob('admission.json'))
    if len(paths)>occupancy.event_limit(bound):raise ValueError('Too many admissions; no truncation')
    inherited=None
    with review_snapshot.readonly_decision_scope(manifest['snapshot']):
        if any(binding.get(key) is not None for key in ('continuation_report','continuation_source','continuation_facet')):
            import native_continuation_report as reports
            profile=reports.context(binding);profile_path=receipts.ordinary(Path(profile['plan']))
            if delivery.digest(profile_path)!=profile['plan_sha256']:raise ValueError('Original ancestral plan changed')
            inherited=review.load_json(profile_path)
            same,selection,_history,evidence,gate=reports.inputs(binding)
            if same!=manifest:raise ValueError('Continuation ancestry changed the original manifest')
        else:
            gate=gates.recompute(bound,rb,state,paths)
            selection=receipts.select(rb,manifest);evidence=bridge.evidence_documents(binding)
        if gate['status']!='verified':raise ValueError('Incomplete predecessor native outcome audit')
        candidates=[r for r in selection['selected'] if r['receipt_status']=='recorded'
                    and r['result']==gate['allowed_source_results'].get(r['task_id'])
                    and r['task_id'] not in gate['active_owner_ids']+gate['failed_owner_ids']]
        result_paths=[Path(r['result']) for r in candidates]
        proofs=[review.load_json(Path(r['delivery']['proof'])) for r in candidates]
        merged=review.collect_findings(result_paths,manifest,proofs,True)
        validation=review.validate_findings(manifest,merged['findings'],evidence,
            task_results=merged['task_results'],authority=inventory,read_proofs=proofs,require_read_proof=True,native_gate=gate)
        validation['native_completion_gate']=gate
        split=partition(manifest,inventory,validation,selection)
    # Pin the retained dependency set, not mutable user-global config or DB.
    pins={}
    def pin(path):
        path=receipts.ordinary(Path(path).absolute());pins[str(path)]=delivery.digest(path)
    if inherited is not None:
        pin(profile_path)
        if pins[str(profile_path)]!=profile['plan_sha256']:
            raise ValueError('Original ancestral plan changed after audit')
        for name,expected in {**inherited['retained_files_sha256'],**inherited['planner_runtime_sha256']}.items():
            pin(name)
            if pins[name]!=expected:raise ValueError('Ancestor dependency changed while planning')
    for path in (predecessor,tasks,authority,statepath,native['environment']['OPENCODE_CONFIG'],host['authentication_file']):pin(path)
    for path in native.get('runtime_sha256',{}):pin(path)
    for row in receipts.inventory(rb,manifest):
        for path in (Path(row['snapshot_path']).parent/'receipt.json',row['snapshot_path'],row['attempt_path']):pin(path)
        for item in row.get('capture_input',{}).values():pin(item['path'])
        retained=row.get('delivery') or {}
        for key in ('proof','session_export'):
            if retained.get(key):pin(retained[key])
        if retained.get('proof'):pin(Path(retained['proof']).parent/'attempt.json')
    for name in ('admission.json','review-failure.json','failure.json'):
        for path in sorted(root.rglob(name)):
            pin(path);value=review.load_json(path)
            if value.get('format')=='ccr-native-cross-attempt-facet-success-admission/v1':
                for name,expected in value['retained_files_sha256'].items():
                    pin(name)
                    if pins[name]!=expected:raise ValueError('Original cross-attempt admission dependency changed')
            for export in value.get('exports',{}):pin(export)
            if name=='failure.json':
                for filename in ('manifest.json','parent.json','child.json'):pin(path.parent/filename)
    for path in sorted((root/'evidence').glob('task-*/*.json')) if (root/'evidence').exists() else []:pin(path)
    if statepath.read_bytes()!=state_raw:raise ValueError('Predecessor changed during audit')
    plan={'format':FORMAT,'predecessor':str(predecessor),'predecessor_sha256':expected_sha256,
        'original_inputs':{'tasks':str(Path(tasks).absolute()),'authority':str(Path(authority).absolute())},
        'manifest_fingerprint':manifest['fingerprint'],'snapshot_id':manifest['snapshot']['snapshot_id'],
        'inventory_fingerprint':inventory['fingerprint'],'scope':split,'retained_files_sha256':pins,
        'predecessor_validation_fingerprint':review.fingerprint(validation),
        'historical_native_binding':{'server_id':host['server_id'],'work':native['work']},
        'prior_claims_modified':False,'new_native_sessions_created':False,'historical_sessions_reused':False,
        'dispatch_authorized':False,'new_attempt_prepared':False,'full_continuation_implemented':False,
        'current_predecessor_process_inactivity_verified':False,
        'technical_accepted':False,'human_quality_accepted':False,'linux_host_accepted':False}
    from native_host import runtime_inventory
    plan['planner_runtime_sha256']=runtime_inventory(Path(__file__).resolve().parent)
    plan['fingerprint']=review.fingerprint(plan)
    return plan


def verify(plan,tasks,authority):
    if plan.get('format')!=FORMAT or plan.get('fingerprint')!=review.fingerprint({k:v for k,v in plan.items() if k!='fingerprint'}):
        raise ValueError('Continuation plan content changed')
    history.check_inputs(plan)
    computed=build(plan['predecessor'],plan['predecessor_sha256'],tasks,authority)
    # A new immutable verifier installation may have another path/version.
    # Authenticate the ORIGINAL planner bytes separately; every semantic plan
    # field and retained dependency must still match fresh current rebuilding.
    core=lambda value:{k:v for k,v in value.items() if k not in ('fingerprint','planner_runtime_sha256')}
    if core(computed)!=core(plan):
        raise ValueError('Continuation plan differs from fresh predecessor recomputation')
    history.check_inputs(plan)
    return plan
