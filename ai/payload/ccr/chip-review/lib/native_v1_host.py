"""Owned OpenCode 1.18.29 service observations; never submit model prompts.

V1 REST is not V2 CLI RPC. Only health/get/status/abort/export are implemented;
commissioning, task admission and production Skill integration remain separate.
"""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from native_host import NativeHost,private_file
from native_server_route import local_url
import read_proof


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


class NativeV1Host(NativeHost):
    def registered_agents(self):
        """Read only identity/mode, never fetch or retain global config."""
        self.client_environment()
        # V1 returns every original owner's full prompt in /agent. Keep the
        # established 128 MiB native-response bound; never truncate owners.
        # The first workspace request also initializes isolated plugin/SDK
        # dependencies. Health readiness alone does not mean config readiness.
        # Give this one read a bounded startup budget; normal API reads stay 10s.
        raw=self._http('/agent',limit=read_proof.MAX_EXPORT,timeout=60)
        if (not isinstance(raw,list) or not raw or any(not isinstance(row,dict)
            or not isinstance(row.get('name'),str) or not row['name']
            or row.get('mode') not in ('primary','subagent','all') for row in raw)
            or len({row['name'] for row in raw})!=len(raw)):
            raise ValueError('V1 registered agent identities invalid')
        result=[{'id':row['name'],'mode':row['mode']} for row in raw]
        self.client_environment();self.api_index+=1
        with private_file(self.output/f'api-{self.api_index:03}-registered-agents.json') as stream:
            stream.write(json.dumps({'identities':result},ensure_ascii=False).encode())
        return result

    def create_activation_session(self,packet_sha256):
        """One empty root session for activation; no prompt/parent/agent override.

        Creation is not dispatch-hook acceptance or authority to review. This
        deliberately does not extend the supervisor's general _api whitelist.
        """
        if not isinstance(packet_sha256,str) or not re.fullmatch(r'[0-9a-f]{64}',packet_sha256):
            raise ValueError('Original activation packet SHA-256 required')
        self.client_environment()
        title='CCR V1 activation '+packet_sha256+' '+uuid.uuid4().hex
        session=self._http('/session',body={'title':title},limit=1024*1024)
        if (not isinstance(session,dict) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session.get('id',''))
            or session.get('parentID') is not None or session.get('directory')!=str(self.work)
            or session.get('title')!=title):
            raise ValueError('V1 activation session namespace differs; retain partial session')
        messages=self._http('/session/'+session['id']+'/message')
        if messages!=[]:raise ValueError('V1 activation session not empty; no model acceptance')
        self.client_environment();self.api_index+=1
        with private_file(self.output/f'api-{self.api_index:03}-activation-session.json') as stream:
            stream.write(json.dumps({'session':session,'packet_sha256':packet_sha256,
                'model_prompt_sent':False,'child_creation_requested':False,
                'dispatch_hook_activated':False,'technical_accepted':False},ensure_ascii=False).encode())
        return session

    def client_environment(self):
        result=super().client_environment()
        result['OPENCODE_SERVER_USERNAME']='opencode'
        return result

    def create_primary_session(self,bridge_fingerprint):
        """Empty designated root for native user interaction, not a prompt."""
        if not isinstance(bridge_fingerprint,str) or not re.fullmatch(r'[a-f0-9]{64}',bridge_fingerprint):
            raise ValueError('Original full bridge fingerprint required')
        self.client_environment()
        title='CCR V1 primary '+bridge_fingerprint+' '+uuid.uuid4().hex
        session=self._http('/session',body={'title':title},limit=1024*1024)
        if (not isinstance(session,dict) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session.get('id',''))
            or session.get('parentID') is not None or session.get('directory')!=str(self.work)
            or session.get('title')!=title):
            raise ValueError('V1 primary session differs from original namespace; retain partial session')
        if self._http('/session/'+session['id']+'/message')!=[]:
            raise ValueError('V1 new primary session already contains messages')
        self.client_environment();self.api_index+=1
        with private_file(self.output/f'api-{self.api_index:03}-primary-session.json') as stream:
            stream.write(json.dumps({'session':session,'bridge_fingerprint':bridge_fingerprint,
                'model_prompt_sent':False,'review_authorized':False},ensure_ascii=False).encode())
        return session

    def _http(self,path,*,body=None,limit=read_proof.MAX_EXPORT,timeout=10):
        if type(timeout) not in (int,float) or not 0<timeout<=60:
            raise ValueError('V1 HTTP timeout must be finite and at most 60 seconds')
        if not path.startswith('/') or path.startswith('//') or self.binding is None or not self.password:
            raise ValueError('Original V1 local service required')
        url=local_url(self.binding['url'])+path
        separator='&' if '?' in path else '?'
        url+=separator+urllib.parse.urlencode({'directory':str(self.work)})
        auth=base64.b64encode(('opencode:'+self.password).encode()).decode()
        request=urllib.request.Request(url,headers={'Authorization':'Basic '+auth,'Content-Type':'application/json'},
            data=json.dumps(body).encode() if body is not None else None)
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        try:
            with opener.open(request,timeout=timeout) as response:raw=response.read(limit+1)
            if len(raw)>limit:raise ValueError('V1 response exceeds bound; no truncated evidence')
            return json.loads(raw)
        except (OSError,ValueError) as error:
            # No credential, URL auth or API response body in the diagnostic.
            raise ValueError('Original V1 service response failed ('+type(error).__name__+')') from error

    def start(self):
        if self.process is not None or self.output.exists():raise ValueError('Native V1 host must be fresh')
        self.output.mkdir(parents=True,mode=0o700);self.output.chmod(0o700)
        required={'XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','OPENCODE_CONFIG','OPENCODE_CONFIG_DIR'}
        if not required<=set(self.env) or self.env.get('OPENCODE_CONFIG_CONTENT'):
            raise ValueError('Explicit isolated V1 namespace required')
        for name in required:
            path=Path(self.env[name])
            if not path.is_absolute() or not path.resolve().is_relative_to(self.output.parent):
                raise ValueError('V1 namespace outside owned run')
        if (Path(self.env['XDG_DATA_HOME'])/'opencode/opencode.db').exists():
            raise ValueError('Existing V1 store requires explicit recovery')
        version=subprocess.check_output([self.executable,'--version'],env=self.env,cwd=self.work,text=True,timeout=15).strip()
        if version!='1.18.29':raise ValueError('Native V1 service currently pins tested 1.18.29')
        self._pin_inputs();self.password=uuid.uuid4().hex+uuid.uuid4().hex
        launch_env={**self.env,'OPENCODE_SERVER_PASSWORD':self.password,'OPENCODE_SERVER_USERNAME':'opencode'}
        started=time.monotonic()
        try:
            with private_file(self.output/'server.stdout') as stdout,private_file(self.output/'server.stderr') as stderr:
                self.process=subprocess.Popen([self.executable,'serve','--hostname','127.0.0.1','--port','0'],
                    cwd=self.work,env=launch_env,stdout=stdout,stderr=stderr,start_new_session=True)
            self.state.update(status='starting',pid=self.process.pid,process_group=self.process.pid,native_version=version)
            self._record()
            while time.monotonic()-started<self.startup_timeout:
                if self.process.poll() is not None:raise ValueError('V1 service exited before readiness')
                text=(self.output/'server.stdout').read_text(errors='replace')
                match=re.search(r'http://127\.0\.0\.1:\d+',text)
                if match:
                    self.binding={'url':local_url(match[0]),'server_id':uuid.uuid4().hex,
                        'password_sha256':hashlib.sha256(self.password.encode()).hexdigest()}
                    if self._http('/global/health',limit=4096)!={'healthy':True,'version':version}:
                        raise ValueError('V1 service health/version differs')
                    auth=Path(self.env['CCR_NATIVE_AUTH_FILE'])
                    with private_file(auth) as stream:stream.write(json.dumps({'format':'ccr-native-client-auth/v1',
                        'url':self.binding['url'],'server_id':self.binding['server_id'],'password':self.password}).encode())
                    self.auth_pin=hashlib.sha256(auth.read_bytes()).hexdigest()
                    self.binding.update(authentication_file=str(auth),authentication_file_sha256=self.auth_pin)
                    self.state.update(status='ready',binding=self.binding,startup_seconds=time.monotonic()-started)
                    self._record();return self
                time.sleep(.05)
            raise ValueError('Native V1 service readiness deadline exceeded')
        except BaseException:self.close();raise

    def _api(self,operation,session=None,*,resume=False,data=None):
        self.client_environment()
        if data is not None or resume or operation not in {'session.get','session.active','session.interrupt'}:
            raise ValueError('V1 supervisor operation not implemented/permitted')
        if session is not None and not re.fullmatch(r'ses_[A-Za-z0-9]+',session):raise ValueError('Actual V1 session required')
        if operation=='session.active':
            if session is not None:raise ValueError('Active observation takes no session')
            raw=self._http('/session/status')
            if not isinstance(raw,dict) or any(not isinstance(v,dict) or v.get('type') not in ('idle','busy','retry') for v in raw.values()):
                raise ValueError('V1 status shape invalid')
            result={k:v for k,v in raw.items() if v['type']!='idle'}
        else:
            if session is None:raise ValueError('Actual V1 session required')
            path='/session/'+session
            if operation=='session.interrupt':
                raw=self._http(path+'/abort',body={})
                if type(raw) is not bool:raise ValueError('V1 abort acknowledgement invalid')
                result={'interrupted':raw}
            else:
                raw=self._http(path);messages=self._http(path+'/message?limit=8')
                if not isinstance(raw,dict) or raw.get('id')!=session or raw.get('directory')!=str(self.work) or not isinstance(messages,list):
                    raise ValueError('V1 actual session namespace differs')
                agents={row['info'].get('agent',row['info'].get('mode')) for row in messages if isinstance(row,dict) and isinstance(row.get('info'),dict)}-{None}
                if len(agents)>1:raise ValueError('V1 actual session agent ambiguous')
                result={**raw,'location':{'directory':raw['directory']},'agent':next(iter(agents),None)}
        self.api_index+=1
        with private_file(self.output/f'api-{self.api_index:03}-{operation}.json') as stream:
            stream.write(json.dumps({'raw':raw,'data':result},ensure_ascii=False).encode())
        self.client_environment()
        return {'data':result}

    def capture_session(self,session,directory):
        import staged_receipt
        directory=staged_receipt.directory(directory)
        if not re.fullmatch(r'ses_[A-Za-z0-9]+',session) or not directory.is_relative_to(self.work/'output'):
            raise ValueError('V1 export must use actual session in owned output')
        self.client_environment()
        info=self._http('/session/'+session);messages=self._http('/session/'+session+'/message')
        if not isinstance(info,dict) or info.get('id')!=session or info.get('directory')!=str(self.work) or not isinstance(messages,list):
            raise ValueError('V1 original service export namespace differs')
        payload=json.dumps({'info':info,'messages':messages},ensure_ascii=False).encode()
        if len(payload)>read_proof.MAX_EXPORT:raise ValueError('V1 export exceeds 128 MiB; no truncation')
        self.client_environment()
        target=directory/(session+'.json')
        with private_file(target) as stream:stream.write(payload)
        target.chmod(0o444)
        return target
