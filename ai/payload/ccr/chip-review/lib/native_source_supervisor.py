"""Serialized source-owner supervision on an already commissioned native host.

No dispatch/automatic restart or success receipt. A completed child remains
occupied until independent review receipt validation. Not the full executor.
"""
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import uuid

import native_failure_custody as custody
import native_failure_release as failure
import native_success_release as success
from native_progress_guard import ProgressGuard
import read_proof
import staged_receipt
import native_correction_evidence


class SourceSupervisor:
    def __init__(self,host,binding,manifest_path,parent_id,output,*,stall_seconds=None,owner_seconds=None,receipt_binding=None):
        self.host=host;self.binding=copy.deepcopy(binding);self.manifest_path=Path(manifest_path)
        self.sha=binding.get('manifest_sha256');self.lock=threading.RLock();self.tracked={}
        self.manifest=json.loads(self._manifest())
        self.receipt_binding=copy.deepcopy(receipt_binding)
        if receipt_binding is not None and (receipt_binding['slots']!=binding['slots'] or
            receipt_binding['delivery'].get('native_server')!=binding.get('native_server') or
            receipt_binding['delivery']['tasks_sha256']!=self.sha or
            Path(receipt_binding['delivery']['tasks'])!=self.manifest_path):
            raise ValueError('Success receipts must use the original commissioned source binding')
        if set(binding['slots'])!={task['id'] for task in self.manifest['tasks']}:
            raise ValueError('Supervisor must retain all original owners')
        self.guard=ProgressGuard(self.manifest,parent_id,stall_seconds=stall_seconds,owner_seconds=owner_seconds)
        self.output=Path(output).absolute()
        staged_receipt.directory(self.output.parent)
        if not self.output.is_relative_to(host.work/'output'):
            raise ValueError('Supervisor directory outside owned review output')
        self.output.mkdir(mode=0o700)
        if self.receipt_binding is not None:
            import native_delivery
            native_delivery.publish(self.output/'report-input.json',{
                'format':'ccr-native-success-report-input/v1','occupancy_binding':self.binding,
                'receipt_binding':self.receipt_binding})

    def _manifest(self):
        raw=custody.read(self.manifest_path)
        if custody.digest(raw)!=self.sha:raise ValueError('Original supervisor manifest changed')
        if self.binding.get('native_server')!=self.host.binding:
            raise ValueError('Supervisor host differs from original pinned binding')
        self.host.client_environment()
        if getattr(self,'receipt_binding',None) is not None:
            import native_delivery
            native_delivery.check(self.receipt_binding['delivery'],environment=self.host.client_environment())
        return raw

    def _capture(self,sessions,*,directory=None):
        if directory is None:
            directory=self.output/('capture-'+uuid.uuid4().hex);directory.mkdir(mode=0o700)
        paths={sid:self.host.capture_session(sid,directory) for sid in dict.fromkeys(sessions)}
        return paths,{sid:json.loads(custody.read(path)) for sid,path in paths.items()}

    def register(self,owner,session,invocation,claim_id,*,adopt_hook_binding=False,phase='source'):
        with self.lock:
            self._manifest()
            paths,raw=self._capture([self.guard.parent_id,session])
            staged=copy.deepcopy(self.guard)
            staged.register(owner,session,invocation,time.monotonic(),native_parent=raw[self.guard.parent_id],native_child=raw[session],phase=phase)
            binder=failure.verify_registered if adopt_hook_binding else failure.register
            binder(self.binding,owner,phase,claim_id,invocation,raw[self.guard.parent_id],raw[session])
            self.guard=staged
            self.tracked[invocation]={'owner':owner,'session':session,'claim_id':claim_id,'phase':phase,'status':'supervised'}

    def poll(self):
        with self.lock:
            self._manifest()  # Dead host is an error, never an expiry/release.
            pending={key:row for key,row in self.tracked.items() if row['status']=='supervised'}
            if not pending:return {'owners':copy.deepcopy(self.tracked),'whole_staged_loop_accepted':False}
            # Poll exports are scratch inputs. Terminal failure custody copies its
            # evidence before this directory closes. Success captures separately.
            with tempfile.TemporaryDirectory(prefix='poll-',dir=self.output) as directory:
                return self._observe_pending(pending,Path(directory))

    def _observe_pending(self,pending,directory):
        paths,raw=self._capture([self.guard.parent_id,*[row['session'] for row in pending.values()]],directory=directory)
        proofs=[read_proof.build_proof(self.manifest,row['owner'],[paths[row['session']]]) for row in pending.values()]
        # A newly started child may not have an assistant message yet.
        # Absence of owner evidence is no progress, not a foreign session.
        proofs=[proof for proof in proofs if proof['owner_sessions']]
        observation=self.guard.observe(time.monotonic(),native_parent=raw[self.guard.parent_id],
            native_children=[raw[sid] for sid in raw if sid!=self.guard.parent_id],proofs=proofs,host_alive=True)
        for action in observation['actions']:
            # Record intent before the API: an API failure retains occupancy
            # and cannot create an unbounded interrupt retry loop.
            row=self.tracked[action['invocation']];row['interrupt_reason']=action['reason']
            row['interrupt_response']=self.host.interrupt_child(self.manifest_path,self.sha,self.guard.parent_id,
                row['owner'],row['session'])
        for key,row in pending.items():
            epoch=self.guard.epochs[key]
            if epoch['state']!='native_terminal_verified':continue
            if epoch['terminal']=='completed':
                row['status']='awaiting_review_receipt'
                continue  # Never automatically turn native success into review acceptance.
            directory=self.output/('failure-'+uuid.uuid4().hex)
            reason=row.get('interrupt_reason') or ('native_child_failed' if epoch['terminal']=='error' else 'native_child_cancelled')
            custody.seal(directory,self.manifest_path,paths[self.guard.parent_id],paths[row['session']],
                expected_manifest_sha256=self.sha,owner=row['owner'],invocation=key,reason=reason)
            row['failure_custody']=str(directory)
            row['status']='failure_custody_retained'  # Release error requires explicit recovery, not repeated seal.
            row['release']=failure.release(self.binding,directory,self.sha,owner=row['owner'],slot=row['phase'],
                claim_id=row['claim_id'],host=self.host)
            row['status']='failed_quarantined'
        return {'owners':copy.deepcopy(self.tracked),'observation':observation,'whole_staged_loop_accepted':False}

    def accept_source(self,owner,*,review_failed=False):
        """Explicit independent success gate; native completion alone is insufficient."""
        with self.lock:
            self._manifest()
            if self.receipt_binding is None:raise ValueError('Success receipt gate was not configured at supervisor creation')
            candidates=[row for row in self.tracked.values() if row['owner']==owner and row['phase']=='source' and row['status']=='awaiting_review_receipt']
            if len(candidates)!=1:raise ValueError('One natively completed original source owner required')
            row=candidates[0]
            paths,_raw=self._capture([self.guard.parent_id,row['session']])
            admitted=success.release(self.binding,self.receipt_binding,self.host,paths[self.guard.parent_id],paths[row['session']],
                self.output/(('review-failure-' if review_failed else 'success-')+uuid.uuid4().hex),
                owner=owner,claim_id=row['claim_id'],review_failed=review_failed)
            row.update(status='failed_quarantined' if review_failed else 'source_machine_completed')
            row['review_failure' if review_failed else 'success_admission']=admitted
            return copy.deepcopy(row)

    def prepare_source_correction(self,owner):
        """Retain prerequisites only; dispatch and source-claim handoff stay disabled."""
        with self.lock:
            self._manifest()
            if self.receipt_binding is None:raise ValueError('Original receipt binding required')
            rows=[row for row in self.tracked.values() if row['owner']==owner and row['phase']=='source' and row['status']=='awaiting_review_receipt']
            if len(rows)!=1 or rows[0].get('correction_evidence'):
                raise ValueError('One original natively completed source, without earlier correction evidence, required')
            row=rows[0];paths,_raw=self._capture([self.guard.parent_id,row['session']])
            root=self.host.work/'output/source-correction-evidence'
            if not root.exists():root.mkdir(mode=0o700)
            result=native_correction_evidence.prepare(self.binding,self.receipt_binding,self.host,
                paths[self.guard.parent_id],paths[row['session']],root/owner,owner=owner,claim_id=row['claim_id'])
            row['correction_evidence']=result
            return copy.deepcopy(row)
