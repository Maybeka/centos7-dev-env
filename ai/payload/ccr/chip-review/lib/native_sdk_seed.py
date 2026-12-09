"""Verified offline SDK provisioning for the tested OpenCode 1.18.29 profile.

Copy real published required JS dependencies, not an empty install marker.
No downloads, lifecycle scripts, native libraries or user-config writes.
"""
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil

SDK_ROOT=Path(__file__).resolve().parents[1]/'vendor/opencode-sdk-1.18.29'
VERSION='1.18.29'


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def mac_metadata(path):
    return any(part in {'.DS_Store','__MACOSX'} or part.startswith('._') for part in path.parts)


def inventory(source=None):
    source=Path(SDK_ROOT if source is None else source).absolute()
    if source.is_symlink() or not source.is_dir():raise ValueError('Bundled offline OpenCode SDK missing or linked')
    marker=source/'SDK-MANIFEST.json'
    if marker.is_symlink() or not marker.is_file() or marker.stat().st_size>8*1024*1024:
        raise ValueError('Original SDK manifest required')
    manifest=json.loads(marker.read_text())
    hashes=manifest.get('files')
    if (manifest.get('format')!='ccr-opencode-sdk-seed/v1' or manifest.get('opencode_version')!=VERSION
        or not isinstance(hashes,dict) or not 1<=len(hashes)<=20000):
        raise ValueError('Pinned 1.18.29 SDK manifest required')
    for name,expected in hashes.items():
        path=PurePosixPath(name)
        if (path.is_absolute() or '..' in path.parts or not path.parts
            or mac_metadata(path)
            or name=='SDK-MANIFEST.json' or not isinstance(expected,str)
            or not re.fullmatch('[0-9a-f]{64}',expected)
            or path.suffix.lower() in {'.node','.so','.dylib','.dll','.exe'}):
            raise ValueError('Unsafe or native SDK file inventory')
    actual=set();total=0
    for path in source.rglob('*'):
        if mac_metadata(path.relative_to(source)):continue
        if path.is_symlink():raise ValueError('SDK links are not supported')
        if path.is_file():
            name=path.relative_to(source).as_posix();actual.add(name);total+=path.stat().st_size
        elif not path.is_dir():raise ValueError('Non-ordinary SDK source')
    if actual!=set(hashes)|{'SDK-MANIFEST.json'} or total>150*1024*1024:
        raise ValueError('SDK source inventory changed or exceeds byte budget')
    for name,expected in hashes.items():
        if digest(source/name)!=expected:raise ValueError('SDK source content changed: '+name)
    package=json.loads((source/'package.json').read_text())
    lock=json.loads((source/'package-lock.json').read_text())
    expected={'@opencode-ai/plugin':VERSION}
    if (package.get('dependencies')!=expected or lock.get('lockfileVersion')!=3
        or lock.get('packages',{}).get('',{}).get('dependencies')!=expected):
        raise ValueError('SDK root dependency/lock changed')
    required={name.removeprefix('node_modules/'):item for name,item in lock['packages'].items()
              if name and item.get('optional') is not True}
    sources=manifest.get('sources',[])
    if (not {'@opencode-ai/plugin','@opencode-ai/sdk'}<=set(required)
        or len(sources)!=len(required) or {row.get('package') for row in sources}!=set(required)):
        raise ValueError('SDK required package closure differs from source provenance')
    for name,item in required.items():
        entry=PurePosixPath('node_modules')/name/'package.json'
        if entry.as_posix() not in hashes:raise ValueError('SDK required package missing')
        metadata=json.loads(source.joinpath(*entry.parts).read_text())
        if (metadata.get('name')!=name or metadata.get('version')!=item['version']
            or metadata.get('os') or metadata.get('cpu')):
            raise ValueError('SDK package identity or portability differs from lock')
        optional=set(metadata.get('optionalDependencies',{}))
        if not set(metadata.get('dependencies',{}))-optional<=set(required):
            raise ValueError('SDK non-optional dependency missing')
    return source,manifest,{**hashes,'SDK-MANIFEST.json':digest(marker)}


def seed(output,source=None):
    """Only fresh profile-local config dirs; all copied bytes become protected inputs."""
    output=Path(output).absolute()
    if output.is_symlink() or not output.is_dir():raise ValueError('Fresh prepared profile directory required')
    source,manifest,hashes=inventory(source)
    destinations=[output/'config-dir',output/'xdg-config/opencode']
    # Preflight both destinations before copying anything. Never merge into
    # user/global config or silently reinitialize an existing runtime cache.
    for destination in destinations:
        if any(path.is_symlink() for path in (destination,*destination.parents)):
            raise ValueError('SDK destination has a linked ancestor')
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError('Existing isolated SDK/config directory retained; use a fresh profile')
    protected={str(source/name):expected for name,expected in hashes.items()}
    for destination in destinations:
        destination.mkdir(parents=True,exist_ok=True,mode=0o700)
        for name,expected in hashes.items():
            target=destination/name;target.parent.mkdir(parents=True,exist_ok=True)
            with target.open('xb') as stream:
                with (source/name).open('rb') as original:shutil.copyfileobj(original,stream)
            if digest(target)!=expected:raise ValueError('SDK copy changed during preparation')
            target.chmod(0o444);protected[str(target)]=expected
    descriptor={'format':'ccr-native-sdk-provision/v1','opencode_version':VERSION,
        'source':str(source),'manifest_sha256':hashes['SDK-MANIFEST.json'],
        'source_file_count':len(hashes),'required_package_count':len(manifest['sources']),
        'destinations':list(map(str,destinations)),'downloaded_during_preparation':False,
        'user_configuration_modified':False,'target_platform_accepted':False}
    return descriptor,protected


def verify_profile(output,descriptor,protected):
    """No lazy online fallback or silently adopted user cache at launch."""
    output=Path(output).absolute()
    source,manifest,hashes=inventory()
    destinations=[output/'config-dir',output/'xdg-config/opencode']
    if (not isinstance(descriptor,dict) or descriptor.get('format')!='ccr-native-sdk-provision/v1'
        or descriptor.get('opencode_version')!=VERSION or descriptor.get('source')!=str(source)
        or descriptor.get('manifest_sha256')!=hashes['SDK-MANIFEST.json']
        or descriptor.get('source_file_count')!=len(hashes)
        or descriptor.get('required_package_count')!=len(manifest['sources'])
        or descriptor.get('destinations')!=list(map(str,destinations))):
        raise ValueError('Pinned offline SDK provisioning required; prepare a fresh native profile')
    for root in (source,*destinations):
        actual=set()
        for path in root.rglob('*'):
            if mac_metadata(path.relative_to(root)):continue
            if path.is_symlink():raise ValueError('SDK profile contains a link')
            if path.is_file():actual.add(path.relative_to(root).as_posix())
        # The host may create this non-executable metadata during startup.
        if actual-{'.gitignore'}!=set(hashes):raise ValueError('SDK profile inventory changed')
        for name,expected in hashes.items():
            path=root/name
            if protected.get(str(path))!=expected or digest(path)!=expected:
                raise ValueError('SDK profile differs from protected source/copy: '+name)
    return True
