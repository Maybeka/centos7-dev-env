"""Owned child shell/temp/cache settings; not a same-UID/OS sandbox."""
import os
from pathlib import Path
import sys
import tempfile

import chip_review as review
import native_delivery as delivery
import staged_receipt as receipts

FORMAT='ccr-native-runtime-io/v1'
DIRS=('tmp','cache','cache/bun-install','cache/bun-transpiler','cache/npm','cache/python','shell','home')
STARTUP=('.zshenv','.zshrc','.zprofile','.zlogin','.profile','.bashrc','.bash_profile','absent.env')


def settings(output):
    root=Path(output)/'runtime-io'
    return {'HOME':str(root/'home'),'SHELL':'/bin/sh','BASH_ENV':str(root/'shell/absent.env'),'ENV':str(root/'shell/absent.env'),
        'ZDOTDIR':str(root/'shell'),'HISTFILE':str(root/'shell/history'),
        'TMPDIR':str(root/'tmp'),'TEMP':str(root/'tmp'),'TMP':str(root/'tmp'),
        'BUN_INSTALL_CACHE_DIR':str(root/'cache/bun-install'),
        'BUN_RUNTIME_TRANSPILER_CACHE_PATH':str(root/'cache/bun-transpiler'),
        'npm_config_cache':str(root/'cache/npm'),'NPM_CONFIG_CACHE':str(root/'cache/npm'),
        'PYTHONDONTWRITEBYTECODE':'1','PYTHONPYCACHEPREFIX':str(root/'cache/python')}


def prepare(output):
    output=receipts.directory(Path(output).resolve());root=output/'runtime-io'
    root.mkdir(mode=0o700)
    for name in DIRS:(root/name).mkdir(mode=0o700)
    shell=Path('/bin/sh').resolve()
    if not shell.is_file() or not os.access(shell,os.X_OK):raise ValueError('Approved POSIX /bin/sh unavailable')
    value={'format':FORMAT,'root':str(root),'environment':settings(output),'directories':list(DIRS),
        'shell':{'requested':'/bin/sh','resolved':str(shell),'sha256':delivery.digest(shell)}}
    path=root/'descriptor.json';delivery.publish(path,value)
    return {'path':str(path),'sha256':delivery.digest(path)}


def verify(output,path,expected_sha256,environment=None):
    output=receipts.directory(Path(output).resolve());root=output/'runtime-io'
    path=receipts.ordinary(Path(path))
    if path!=root/'descriptor.json' or delivery.digest(path)!=expected_sha256:
        raise ValueError('Original private runtime IO descriptor required')
    value=review.load_json(path);shell=Path('/bin/sh').resolve()
    expected={'format':FORMAT,'root':str(root),'environment':settings(output),'directories':list(DIRS),
        'shell':{'requested':'/bin/sh','resolved':str(shell),'sha256':delivery.digest(shell)}}
    if value!=expected or not os.access(shell,os.X_OK):raise ValueError('Private runtime IO or POSIX shell binding changed')
    for directory in (root,*(root/name for name in DIRS)):
        receipts.directory(directory);stat=directory.stat()
        if stat.st_uid!=os.getuid() or stat.st_mode&0o077:raise ValueError('Runtime IO directory must remain private to this user')
    for directory in ('shell','home'):
        for name in STARTUP:
            target=root/directory/name
            if target.exists() or target.is_symlink():raise ValueError('Unexpected shell startup input in isolated runtime')
    if environment is not None and any(environment.get(key)!=item for key,item in value['environment'].items()):
        raise ValueError('Owned shell/temp/cache environment changed')
    return value


def apply(output,run,environment):
    pin=run.get('runtime_io')
    if not isinstance(pin,dict) or set(pin)!={'path','sha256'}:
        raise ValueError('Fresh preparation with private runtime IO required')
    if run['protected_input_hashes'].get(pin['path'])!=pin['sha256']:
        raise ValueError('Runtime IO descriptor is not a protected preparation input')
    value=verify(output,pin['path'],pin['sha256'])
    for key in list(environment):
        if key.startswith('BASH_FUNC_') or key in {'CDPATH','BASHOPTS','SHELLOPTS'}:environment.pop(key,None)
    environment.update(value['environment'])
    environment.update(CCR_RUNTIME_IO_DESCRIPTOR=pin['path'],CCR_RUNTIME_IO_SHA256=pin['sha256'])
    return environment


def info(environment=None):
    """Only whitelisted runtime metadata, never arbitrary environment values."""
    env=os.environ if environment is None else environment
    result={'format':'ccr-runtime-info/v1','python_executable':sys.executable,
        'python_version':sys.version.split()[0],'runtime_library_root':str(Path(__file__).resolve().parent),
        'owned_runtime':False,'os_isolation_proven':False,'review_completed':False}
    path=env.get('CCR_RUNTIME_IO_DESCRIPTOR')
    if path is None:return result
    output=Path(path).parent.parent
    record=verify(output,path,env.get('CCR_RUNTIME_IO_SHA256'),env)
    return {**result,'owned_runtime':True,'descriptor_sha256':env.get('CCR_RUNTIME_IO_SHA256'),
        'runtime_root':record['root'],'environment':{key:env.get(key) for key in record['environment']},
        'temp_directory':tempfile.gettempdir(),'bytecode_disabled':bool(sys.dont_write_bytecode),
        'exported_shell_functions_present':any(key.startswith('BASH_FUNC_') for key in env)}
