"""Pinned loopback routing for one isolated native server, not a liveness check.

Binding stores a nonce, URL and password digest, never the password. An active
host environment without a matching binding must not fall back to standalone.
"""
import hashlib
import re
import json
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit


def local_url(value):
    if not isinstance(value,str):raise ValueError('Native server URL must be text')
    parsed=urlsplit(value)
    if (parsed.scheme!='http' or parsed.hostname!='127.0.0.1' or parsed.username is not None or
        parsed.password is not None or parsed.path or parsed.query or parsed.fragment or
        parsed.port is None or not 1<=parsed.port<=65535 or value!=f'http://127.0.0.1:{parsed.port}'):
        raise ValueError('Native server URL must be canonical explicit loopback HTTP')
    return value


def authentication(host,environment):
    """Read only the original private descriptor; never expose its contents."""
    name=host['authentication_file'];expected=host['authentication_file_sha256']
    if (not isinstance(name,str) or not Path(name).is_absolute() or Path(name).resolve()!=Path(name)
        or environment.get('CCR_NATIVE_AUTH_FILE')!=name
        or not isinstance(expected,str) or not re.fullmatch(r'[a-f0-9]{64}',expected)):
        raise ValueError('Original native authentication descriptor path/hash required')
    path=Path(name)
    if any(part.is_symlink() for part in (path,*path.parents)):
        raise ValueError('Native authentication descriptor contains links')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600 or info.st_uid!=os.getuid()
            or info.st_nlink!=1 or stat.S_IMODE(path.parent.stat().st_mode)!=0o700):
            raise ValueError('Native authentication descriptor is not original private owned file')
        with os.fdopen(fd,'rb',closefd=False) as stream:raw=stream.read(4097)
    finally:os.close(fd)
    if len(raw)>4096 or hashlib.sha256(raw).hexdigest()!=expected:
        raise ValueError('Original native authentication descriptor changed')
    try:record=json.loads(raw)
    except (ValueError,UnicodeDecodeError):raise ValueError('Native authentication descriptor malformed') from None
    if (not isinstance(record,dict) or set(record)!={'format','url','server_id','password'}
        or record['format']!='ccr-native-client-auth/v1' or record['url']!=host['url']
        or record['server_id']!=host['server_id'] or not isinstance(record['password'],str)
        or not record['password'] or hashlib.sha256(record['password'].encode()).hexdigest()!=host['password_sha256']):
        raise ValueError('Native authentication descriptor differs from original host')
    return record['password']


def route(binding,environment):
    host=binding.get('native_server')
    keys=('CCR_NATIVE_SERVER_URL','CCR_NATIVE_SERVER_ID','CCR_NATIVE_SERVER_PASSWORD')
    if host is None:
        if any(environment.get(key) for key in keys) or environment.get('CCR_NATIVE_AUTH_FILE'):
            raise ValueError('Active native host is not bound; refuse standalone export fallback')
        return None,dict(environment)
    base={'url','server_id','password_sha256'};auth={'authentication_file','authentication_file_sha256'}
    if not isinstance(host,dict) or set(host) not in (base,base|auth):
        raise ValueError('Need native host URL/nonce/password digest only; no plaintext credentials')
    url=local_url(host['url']);nonce=host['server_id'];expected=host['password_sha256']
    if (not isinstance(nonce,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,128}',nonce) or
        not isinstance(expected,str) or not re.fullmatch(r'[a-f0-9]{64}',expected)):
        raise ValueError('Invalid native host nonce or credential digest')
    result=dict(environment)
    if auth.issubset(host):
        private_password=authentication(host,environment)
        if not any(environment.get(key) for key in keys):
            result.update(CCR_NATIVE_SERVER_URL=url,CCR_NATIVE_SERVER_ID=nonce,CCR_NATIVE_SERVER_PASSWORD=private_password)
    elif environment.get('CCR_NATIVE_AUTH_FILE'):
        raise ValueError('Active native authentication descriptor is not bound')
    password=result.get('CCR_NATIVE_SERVER_PASSWORD')
    if (result.get('CCR_NATIVE_SERVER_URL')!=url or result.get('CCR_NATIVE_SERVER_ID')!=nonce or
        not isinstance(password,str) or not password or hashlib.sha256(password.encode()).hexdigest()!=expected):
        raise ValueError('Native server binding differs from active host environment')
    for key in list(result):
        if key.upper() in {'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY'}:result.pop(key)
    result.update(OPENCODE_PASSWORD=password,OPENCODE_SERVER_PASSWORD=password,NO_PROXY='127.0.0.1,localhost')
    return url,result
