"""Pinned V1 REST export only; no standalone database fallback or model call."""
import base64
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request
from native_host import private_file
from native_server_route import route
from native_v1_host import NoRedirect
import read_proof


def observe(binding,session,directory,environment):
    """Read-only corrected-dispatch observation of the original V1 service.

    Retain raw exports/status. No prompt, abort, database or CLI fallback.
    """
    directory=Path(directory)
    target=directory/'original-session.json';stderr=directory/'export.stderr'
    export(binding,session,target,stderr,environment)
    document=json.loads(target.read_bytes())
    info=document['info'];messages=document['messages']
    agents={message['info'].get('agent',message['info'].get('mode')) for message in messages[-8:]
        if isinstance(message,dict) and isinstance(message.get('info'),dict)}-{None}
    if len(agents)!=1:raise ValueError('V1 corrected child agent unavailable or ambiguous')
    child={**info,'agent':next(iter(agents)),'location':{'directory':info['directory']}}
    server,env=route(binding,environment)
    auth=base64.b64encode(('opencode:'+env['CCR_NATIVE_SERVER_PASSWORD']).encode()).decode()
    request=urllib.request.Request(server+'/session/status?'+urllib.parse.urlencode({'directory':binding['work']}),
        headers={'Authorization':'Basic '+auth})
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with private_file(directory/'status.json') as output,private_file(directory/'status.stderr') as errors:
        try:
            with opener.open(request,timeout=10) as response:raw=response.read(1024*1024+1)
            if len(raw)>1024*1024:raise ValueError('V1 status response exceeds limit')
            status=json.loads(raw)
            if not isinstance(status,dict) or any(not isinstance(row,dict) or row.get('type') not in ('idle','busy','retry') for row in status.values()):
                raise ValueError('V1 status response invalid')
            route(binding,environment)
            output.write(raw)
        except (OSError,ValueError) as error:
            errors.write(b'Bound V1 status failed; no fallback.\n')
            raise ValueError('Bound V1 corrected status unavailable') from error
        finally:
            for path in (directory/'status.json',directory/'status.stderr'):
                if path.is_file() and not path.is_symlink():path.chmod(0o444)
    return [child,{key:value for key,value in status.items() if value['type']!='idle'}]


def export(binding,session,target,stderr,environment):
    if not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
        raise ValueError('Actual V1 export session required')
    server,env=route(binding,environment)
    if server is None:raise ValueError('V1 REST export requires original bound service')
    work=Path(binding['work'])
    if not work.is_absolute() or work.resolve()!=work:raise ValueError('Original V1 work directory required')
    auth=base64.b64encode(('opencode:'+env['CCR_NATIVE_SERVER_PASSWORD']).encode()).decode()
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    def fetch(path,limit):
        request=urllib.request.Request(server+path+'?'+urllib.parse.urlencode({'directory':str(work)}),
            headers={'Authorization':'Basic '+auth})
        try:
            with opener.open(request,timeout=10) as response:raw=response.read(limit+1)
            if len(raw)>limit:raise ValueError('V1 export response exceeds limit')
            return json.loads(raw)
        except (OSError,ValueError) as error:
            raise ValueError('Bound V1 export service response failed; no fallback') from error
    try:
        with private_file(target) as output,private_file(stderr) as errors:
            try:
                if fetch('/global/health',4096)!={'healthy':True,'version':'1.18.29'}:
                    raise ValueError('V1 export service version/health differs from tested 1.18.29')
                info=fetch('/session/'+session,read_proof.MAX_EXPORT)
                messages=fetch('/session/'+session+'/message',read_proof.MAX_EXPORT)
                if not isinstance(info,dict) or info.get('id')!=session or info.get('directory')!=str(work) or not isinstance(messages,list):
                    raise ValueError('V1 export actual session/work namespace differs')
                # Preserve native V1 records; never fabricate V2 event metadata.
                payload=json.dumps({'info':info,'messages':messages},ensure_ascii=False).encode()
                if len(payload)>read_proof.MAX_EXPORT:raise ValueError('V1 export exceeds 128 MiB; refuse truncation')
                route(binding,environment)  # Recheck original private descriptor after HTTP.
                output.write(payload)
            except (OSError,ValueError) as error:
                errors.write(b'Bound V1 export failed; original service/namespace/evidence must be checked.\n')
                raise
    finally:
        for path in (target,stderr):
            if path.is_file() and not path.is_symlink():path.chmod(0o444)
