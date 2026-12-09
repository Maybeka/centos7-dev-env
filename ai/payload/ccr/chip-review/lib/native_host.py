"""One owned persistent OpenCode 2.x host; never sends a model prompt.

Supervises its actual process handle, not persisted session/job state. Native
job progress, interruption and failed-owner release require separate controls.
"""
import hashlib
import json
from pathlib import Path
import re
import signal
import subprocess
import time
import uuid
import os
from contextlib import contextmanager

import opencode_compat
from native_server_route import local_url


@contextmanager
def private_file(path):
    """Exclusive non-link creation; private before a child can write secrets."""
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as stream:
        os.fchmod(stream.fileno(),0o600)
        yield stream


def runtime_inventory(library):
    """Pin bundled Python and native adapter source, including new/deleted files."""
    library=Path(library)
    plugins=library.parent/'plugins'
    if library.is_symlink() or plugins.is_symlink():raise ValueError('Native runtime source root contains links')
    modules=list(library.rglob('*.py'))
    if plugins.exists():
        for path in plugins.rglob('*'):
            if path.is_symlink():raise ValueError('Native adapter runtime contains links')
            if path.is_file():modules.append(path)
    if any(path.is_symlink() for path in modules):raise ValueError('Native supervisor runtime contains links')
    return {str(path):hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(modules)}


class NativeHost:
    def __init__(self, executable, work, environment, output, startup_timeout=15):
        if type(startup_timeout) not in (int,float) or not 0<startup_timeout<=60:
            raise ValueError('Native host startup timeout must be in (0,60]')
        self.executable=str(Path(executable).resolve());self.work=Path(work).resolve()
        self.output=Path(output).resolve();self.env=dict(environment)
        self.env['PWD']=str(self.work)
        for name in ('OPENCODE_PASSWORD','OPENCODE_SERVER_PASSWORD',
                     'CCR_NATIVE_SERVER_URL','CCR_NATIVE_SERVER_ID','CCR_NATIVE_SERVER_PASSWORD','CCR_NATIVE_AUTH_FILE'):
            self.env.pop(name,None)
        self.env['CCR_NATIVE_AUTH_FILE']=str(self.output/'client-auth.json')
        self.startup_timeout=startup_timeout;self.process=None;self.binding=None;self.password=None;self.api_index=0
        self.fixed_inputs=None
        self.gate_commission_pin=None
        self.auth_pin=None
        from native_process_observation import identity
        self.host_identity=identity()
        self.state={'format':'ccr-native-host-process/v1','host_manager_sent_prompt':False,
                    'scope':'Owned process lifecycle only; clients may submit prompts','status':'not_started',
                    'host_identity':self.host_identity}

    def _record(self):
        # Private process diagnostics: never include raw authentication.
        path=self.output/'process-state.json'
        temporary=self.output/'process-state.next'
        with private_file(temporary) as stream:
            stream.write(json.dumps(self.state,indent=2).encode())
        temporary.replace(path)

    def _input_record(self):
        names=('XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_STATE_HOME',
               'OPENCODE_CONFIG','OPENCODE_CONFIG_DIR','PWD','CCR_NATIVE_AUTH_FILE')
        config=Path(self.env['OPENCODE_CONFIG'])
        if config.is_symlink() or not config.is_file():raise ValueError('Owned native configuration missing or linked')
        library=Path(__file__).resolve().parent
        runtime_io=None
        if self.env.get('CCR_RUNTIME_IO_DESCRIPTOR') is not None or self.env.get('CCR_RUNTIME_IO_SHA256') is not None:
            from native_runtime_io import verify
            runtime_io=verify(self.output.parent,self.env.get('CCR_RUNTIME_IO_DESCRIPTOR',''),
                self.env.get('CCR_RUNTIME_IO_SHA256'),self.env)
        return {'work':str(self.work),'executable':self.executable,
                'runtime_io':runtime_io,
                'namespace':{name:self.env.get(name) for name in names},
                'executable_sha256':hashlib.sha256(Path(self.executable).read_bytes()).hexdigest(),
                'configuration_sha256':hashlib.sha256(config.read_bytes()).hexdigest(),
                'runtime_sha256':runtime_inventory(library)}

    def _pin_inputs(self):
        if self.fixed_inputs is not None:raise ValueError('Native inputs already pinned; no rebaseline')
        self.fixed_inputs=self._input_record()

    def _check_inputs(self):
        if self.fixed_inputs is not None and self._input_record()!=self.fixed_inputs:
            raise ValueError('Owned native configuration, executable, namespace or supervisor runtime changed')
        if self.auth_pin is not None:
            if self.binding.get('authentication_file_sha256')!=self.auth_pin:
                raise ValueError('Original native authentication binding changed; no rebaseline')
            from native_server_route import authentication
            authentication(self.binding,self.env)
        if self.gate_commission_pin is not None and any(
            Path(path).is_symlink() or not Path(path).is_file() or
            hashlib.sha256(Path(path).read_bytes()).hexdigest()!=expected
            for path,expected in self.gate_commission_pin.items()):
            raise ValueError('Once-only native gate commission changed')

    def pin_gate_commission(self,path,expected_sha256,commit):
        self.client_environment()
        if self.gate_commission_pin is not None:raise ValueError('Native gate commission already pinned; no rebaseline')
        path=Path(path);commit=Path(commit)
        if (not path.resolve().is_relative_to(self.output.parent) or not commit.resolve().is_relative_to(self.output.parent)
            or path.is_symlink() or commit.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected_sha256):
            raise ValueError('Original native gate commission paths/hash differ')
        self.gate_commission_pin={str(path):expected_sha256,str(commit):hashlib.sha256(commit.read_bytes()).hexdigest()}

    def start(self):
        if self.process is not None or self.output.exists():raise ValueError('Native host output/process must be fresh')
        self.output.mkdir(parents=True,mode=0o700)
        self.output.chmod(0o700)
        required={'XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','OPENCODE_CONFIG','OPENCODE_CONFIG_DIR'}
        if not required<=set(self.env) or self.env.get('OPENCODE_CONFIG_CONTENT'):
            raise ValueError('Explicit isolated native namespace required; no config-content override')
        for name in required:
            path=Path(self.env[name])
            if not path.is_absolute() or not path.resolve().is_relative_to(self.output.parent):
                raise ValueError('Native namespace must remain under the owned run directory')
        data=self.env.get('XDG_DATA_HOME');config=self.env.get('OPENCODE_CONFIG')
        if not data or not config or not Path(config).is_file():raise ValueError('Explicit isolated native data/config required')
        if (Path(data)/'opencode/opencode.db').exists():
            raise ValueError('Existing native store requires explicit recovery; refuse automatic job recovery')
        if opencode_compat.major(self.executable,self.env,str(self.work))!=2:
            raise ValueError('Persistent native host requires OpenCode 2.x')
        self._pin_inputs()
        started=time.monotonic()
        try:
            with private_file(self.output/'server.stdout') as stdout,private_file(self.output/'server.stderr') as stderr:
                self.process=subprocess.Popen([self.executable,'serve','--hostname','127.0.0.1','--port','0'],
                    cwd=self.work,env=self.env,stdout=stdout,stderr=stderr,start_new_session=True)
            self.state.update(status='starting',pid=self.process.pid,process_group=self.process.pid)
            self._record()
            while time.monotonic()-started<self.startup_timeout:
                if self.process.poll() is not None:raise ValueError('Native host exited before readiness')
                text=(self.output/'server.stdout').read_text(errors='replace')
                endpoint=re.search(r'http://127\.0\.0\.1:\d+',text)
                password=re.search(r'^server password (\S+)',text,re.MULTILINE)
                if endpoint and password:
                    self.password=password[1]
                    self.binding={'url':local_url(endpoint[0]),'server_id':uuid.uuid4().hex,
                        'password_sha256':hashlib.sha256(self.password.encode()).hexdigest()}
                    auth=Path(self.env['CCR_NATIVE_AUTH_FILE'])
                    with private_file(auth) as stream:
                        stream.write(json.dumps({'format':'ccr-native-client-auth/v1','url':self.binding['url'],
                            'server_id':self.binding['server_id'],'password':self.password}).encode())
                    self.auth_pin=hashlib.sha256(auth.read_bytes()).hexdigest()
                    self.binding.update(authentication_file=str(auth),authentication_file_sha256=self.auth_pin)
                    self.state.update(status='ready',binding=self.binding,startup_seconds=time.monotonic()-started)
                    self._record();return self
                time.sleep(.05)
            raise ValueError('Native host readiness deadline exceeded')
        except Exception:
            self.close();raise

    def client_environment(self):
        if self.binding is None or self.process is None or self.process.poll() is not None:
            raise ValueError('Native host is not currently alive and ready')
        self._check_inputs()
        result=dict(self.env)
        result.update(CCR_NATIVE_SERVER_URL=self.binding['url'],CCR_NATIVE_SERVER_ID=self.binding['server_id'],
                      CCR_NATIVE_SERVER_PASSWORD=self.password,OPENCODE_PASSWORD=self.password,
                      OPENCODE_SERVER_PASSWORD=self.password,NO_PROXY='127.0.0.1,localhost')
        return result

    def _api(self,operation,session=None,*,resume=False,data=None):
        if operation not in {'session.get','session.active','session.interrupt','session.create','session.permission.create','location.get','agent.list'}:
            raise ValueError('Native supervisor API operation not permitted')
        if (data is not None) != (operation in {'session.create','session.permission.create'}):
            raise ValueError('Native API structured input differs from operation')
        if session is not None and not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
            raise ValueError('Actual session ID required')
        from native_server_route import route
        url,env=route({'native_server':self.binding},self.client_environment())
        command=[self.executable,'api',operation,'--server',url]
        if data is not None:command+=['--data',json.dumps(data)]
        if session is not None:command+=['--param','sessionID='+session]
        if operation=='session.interrupt':command+=['--param','resume='+str(resume).lower()]
        self.api_index+=1
        prefix=self.output/(f'api-{self.api_index:03}-'+operation)
        with private_file(Path(str(prefix)+'.stdout')) as stdout,private_file(Path(str(prefix)+'.stderr')) as stderr:
            result=subprocess.run(command,cwd=self.work,env=env,stdout=stdout,stderr=stderr,timeout=15)
        if result.returncode:raise ValueError('Native supervisor API returned nonzero: '+operation)
        return json.loads(Path(str(prefix)+'.stdout').read_text())

    def interrupt_child(self,manifest_path,manifest_sha256,parent_id,owner_id,child_id):
        """Request interruption only after fresh owned namespace checks.

        Does not generate a task result or authorize occupancy release. Caller
        must separately capture and bind terminal events/failure custody.
        """
        raw=Path(manifest_path).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=manifest_sha256:raise ValueError('Original manifest changed before interrupt')
        manifest=json.loads(raw)
        if owner_id not in {row['id'] for row in manifest['tasks']}:raise ValueError('Interrupt owner not in original manifest')
        if parent_id==child_id:raise ValueError('Child interrupt cannot target parent')
        parent=self._api('session.get',parent_id)['data']
        child=self._api('session.get',child_id)['data']
        if (parent.get('id')!=parent_id or parent.get('parentID') is not None or
            Path(parent.get('location',{}).get('directory','')).resolve()!=self.work or
            child.get('id')!=child_id or child.get('parentID')!=parent_id or child.get('agent')!='ccr-'+owner_id):
            raise ValueError('Interrupt target differs from owned parent/owner namespace')
        active=self._api('session.active')['data']
        if child_id not in active:
            return {'interrupt_requested':False,'reason':'native_child_not_active','native_terminal_confirmed':False,
                    'slot_release_authorized':False,'technical_accepted':False}
        response=self._api('session.interrupt',child_id,resume=False)
        data=response.get('data') if isinstance(response,dict) else None
        if not isinstance(data,dict) or type(data.get('interrupted')) is not bool:
            raise ValueError('Native interrupt acknowledgement shape differs; retain occupancy')
        return {'interrupt_requested':data['interrupted'],'parent_id':parent_id,
            'owner_id':owner_id,'child_id':child_id,'native_terminal_confirmed':False,
            'slot_release_authorized':False,'technical_accepted':False}

    def require_child_inactive(self,parent_id,owner_id,child_id):
        """Fresh owned-host observation, not retained SQLite or terminal prose.

        Caller must serialize scheduling/resume with this check and ledger
        commit; native API has no atomic compare-and-release operation.
        """
        if parent_id==child_id:raise ValueError('Expected child, not parent')
        parent=self._api('session.get',parent_id)['data']
        child=self._api('session.get',child_id)['data']
        if (parent.get('id')!=parent_id or parent.get('parentID') is not None or
            Path(parent.get('location',{}).get('directory','')).resolve()!=self.work or
            child.get('id')!=child_id or child.get('parentID')!=parent_id or child.get('agent')!='ccr-'+owner_id):
            raise ValueError('Inactive check differs from owned parent/owner namespace')
        active=self._api('session.active')['data']
        if not isinstance(active,dict) or child_id in active:
            raise ValueError('Native child still active or malformed active response; retain occupancy')
        self.client_environment()  # Recheck the owned process after API observations.
        return {'parent_id':parent_id,'owner_id':owner_id,'child_id':child_id,
                'inactive_observed':True,'technical_accepted':False}

    def capture_session(self,session,directory):
        """Export from this pinned alive service without changing global env."""
        import native_delivery
        import staged_receipt
        directory=staged_receipt.directory(directory)
        if not directory.is_relative_to(self.work/'output'):
            raise ValueError('Supervisor exports must stay inside owned review output')
        env=self.client_environment()
        target=directory/(session+'.json')
        native_delivery.export({'work':str(self.work),'opencode':self.executable,'native_server':dict(self.binding)},
            session,target,directory/(session+'.stderr'),environment=env)
        self.client_environment()
        return target

    def close(self):
        if self.process is None:return
        if self.process.poll() is None:
            try:os.killpg(self.process.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:os.killpg(self.process.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                self.process.wait(timeout=3)
        self.state.update(status='stopped',exit_code=self.process.poll())
        self.password=None
        self._record()

    def __enter__(self):return self.start()
    def __exit__(self,*args):self.close()
