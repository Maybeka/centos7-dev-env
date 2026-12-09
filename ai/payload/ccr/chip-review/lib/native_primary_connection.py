"""Bind a fresh V1 primary to bookkeeping and native attach, never send prompts.

This is a runtime connection API, not a new chat/model engine or full launcher.
The caller owns the host and must stop this connection before closing it.
"""
import copy
from pathlib import Path

import native_delivery as delivery
from native_v1_host import NativeV1Host
from native_review_runtime import ReviewRuntime
from native_server_route import local_url
import staged_bridge as bridge
import staged_occupancy as occupancy


class PrimaryConnection:
    def __init__(self,host,original,output,*,interval=5,stall_seconds=None,owner_seconds=None):
        self.host=host;self.original=copy.deepcopy(original);self.output=Path(output).resolve()
        self.interval=interval;self.started=False;self.session=None;self.runtime=None
        self.stall_seconds=stall_seconds;self.owner_seconds=owner_seconds

    def start(self):
        if self.started:raise ValueError('Primary connection starts once; preserve partial startup')
        self.started=True
        if not isinstance(self.host,NativeV1Host):raise ValueError('Primary attach currently requires tested V1 host')
        env=self.host.client_environment()
        if self.original['receipts']['delivery'].get('native_server')!=self.host.binding:
            raise ValueError('Primary connection requires original commissioned host')
        if self.output!=self.host.work/'output/primary-connection' or self.output.exists():
            raise ValueError('Primary connection requires fresh fixed primary-connection output')
        bridge.check(self.original,environment=env)
        state=occupancy.transaction(bridge.occupancy_binding(self.original),'status')['state']
        if state['events']:raise ValueError('Primary connection cannot recover or rebind existing owner activity')
        fingerprint=bridge.review.fingerprint(self.original)
        self.output.mkdir(mode=0o700)
        delivery.publish(self.output/'startup.json',{'format':'ccr-native-primary-startup/v1',
            'bridge_fingerprint':fingerprint,'status':'primary_creation_requested','review_authorized':False,
            'review_elapsed_limits':{'stall_seconds':self.stall_seconds,'owner_seconds':self.owner_seconds}})
        self.session=self.host.create_primary_session(fingerprint)
        delivery.publish(self.output/'primary.json',{'format':'ccr-native-primary-connection/v1',
            'host_binding':dict(self.host.binding),'bridge_fingerprint':fingerprint,'session':self.session,
            'model_prompt_sent':False,'review_authorized':False})
        self.runtime=ReviewRuntime(self.host,self.original,self.session['id'],self.output/'supervisor',interval=self.interval,
            stall_seconds=self.stall_seconds,owner_seconds=self.owner_seconds).start()
        return self

    def attach_command(self,*,mini=False):
        if self.runtime is None or self.runtime.snapshot()['status']!='running':
            raise ValueError('Primary bookkeeping not live; refuse attach command')
        if type(mini) is not bool:raise ValueError('Mini selection must be boolean')
        self.host.client_environment()
        actual=self.host._api('session.get',self.session['id'])['data']
        if (actual.get('id')!=self.session['id'] or actual.get('parentID') is not None
            or actual.get('directory')!=str(self.host.work) or actual.get('title')!=self.session['title']):
            raise ValueError('Designated primary identity changed')
        command=[self.host.executable,'attach',local_url(self.host.binding['url']),
            '--dir',str(self.host.work),'--session',self.session['id'],'--pure']
        return command+(['--mini'] if mini else [])

    def stop(self):
        if self.runtime is None:raise ValueError('Primary runtime not started; retain partial state')
        return self.runtime.stop()
