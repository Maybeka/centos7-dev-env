"""Start bookkeeping on an owned, commissioned host and actual primary.

No host attachment/recovery, prompts, session creation, model requests, or
automatic handoff. Caller owns the host and must stop this runtime before it.
"""
import copy
from pathlib import Path

import staged_bridge as bridge
from native_source_supervisor import SourceSupervisor
from native_review_coordinator import ReviewCoordinator
from native_source_loop import SourceLoop


class ReviewRuntime:
    def __init__(self,host,original,parent_id,output,*,interval=5,stall_seconds=None,owner_seconds=None):
        self.host=host;self.original=copy.deepcopy(original);self.parent_id=parent_id
        self.output=Path(output).absolute();self.interval=interval
        self.stall_seconds=stall_seconds;self.owner_seconds=owner_seconds
        self.supervisor=None;self.coordinator=None;self.loop=None;self.started=False

    def start(self):
        if self.started:raise ValueError('Review runtime starts once; explicit recovery required')
        self.started=True  # A partial failure cannot be silently retried.
        environment=self.host.client_environment()
        native=self.original['receipts']['delivery']
        if native.get('native_server')!=self.host.binding or Path(native['work'])!=self.host.work:
            raise ValueError('Review runtime must use original commissioned owned host')
        bridge.check(self.original,environment=environment)
        parent=self.host._api('session.get',self.parent_id)['data']
        if (parent.get('id')!=self.parent_id or parent.get('parentID') is not None
            or Path(parent.get('location',{}).get('directory','')).resolve()!=self.host.work):
            raise ValueError('Review runtime requires actual original primary session')
        self.supervisor=SourceSupervisor(self.host,bridge.occupancy_binding(self.original),
            Path(native['tasks']),self.parent_id,self.output,receipt_binding=self.original['receipts'],
            stall_seconds=self.stall_seconds,owner_seconds=self.owner_seconds)
        self.coordinator=ReviewCoordinator(self.supervisor,self.original)
        self.loop=SourceLoop(self.coordinator,self.output/'loop',kind='review',interval=self.interval).start()
        return self

    def snapshot(self):
        if self.loop is None:raise ValueError('Review runtime loop not started')
        return self.loop.snapshot()

    def stop(self):
        if self.loop is None:raise ValueError('Review runtime loop not started; retain partial artifacts')
        return self.loop.stop()
