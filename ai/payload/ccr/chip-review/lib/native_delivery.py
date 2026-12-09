"""Bound native-session export for in-loop read proofs; never starts a model."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import uuid
import chip_review as review
import read_proof
import review_snapshot
import opencode_compat
import native_server_route


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def publish(path, value):
    with Path(path).open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,indent=2);stream.write('\n')
    Path(path).chmod(0o444)


def check(binding, *, environment=None):
    env=os.environ if environment is None else environment
    native_server_route.route(binding,env)
    tasks = Path(binding['tasks'])
    if tasks.is_symlink() or not tasks.is_file() or digest(tasks)!=binding['tasks_sha256']:
        raise ValueError('Bound original manifest changed')
    manifest = review.load_json(tasks)
    review_snapshot.verify(manifest['snapshot'])
    executable = Path(binding['opencode'])
    if not executable.is_absolute() or not executable.is_file() or digest(executable)!=binding['opencode_sha256'] or not os.access(executable,os.X_OK):
        raise ValueError('Approved native export executable changed/missing')
    directory = Path(binding['output'])
    if not directory.is_absolute() or directory.is_symlink() or directory.resolve()!=directory or not directory.is_dir() or directory.is_relative_to(Path(manifest['snapshot']['root']).resolve()):
        raise ValueError('Bound proof directory unsafe or inside snapshot')
    required = {'XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','OPENCODE_CONFIG'}
    allowed = required | {'OPENCODE_CONFIG_DIR'}
    if not required <= set(binding['environment']) <= allowed or any(env.get(name)!=value for name,value in binding['environment'].items()) or env.get('OPENCODE_CONFIG_CONTENT'):
        raise ValueError('Native export must use the original isolated review environment')
    config = Path(binding['environment']['OPENCODE_CONFIG'])
    if config.is_symlink() or not config.is_file() or digest(config)!=binding['config_sha256']:
        raise ValueError('Bound isolated configuration changed')
    if 'runtime_module_root' in binding:
        library=Path(binding['runtime_module_root'])
        if (not library.is_absolute() or library.resolve()!=library or not library.is_dir() or
            any(path.is_symlink() for path in (library,*library.parents))):
            raise ValueError('Bound runtime module directory unsafe')
        modules={str(path) for path in library.rglob('*.py')}
        if not modules or modules!=set(binding.get('runtime_sha256',{})):
            raise ValueError('Bound runtime module inventory changed; use fresh preparation')
        if any(any(part.is_symlink() for part in (Path(name),*Path(name).parents)) for name in modules):
            raise ValueError('Bound runtime module links changed')
    for name,expected in binding.get('runtime_sha256',{}).items():
        if Path(name).is_symlink() or not Path(name).is_file() or digest(name)!=expected:
            raise ValueError('Bound delivery verifier runtime changed')
    work = Path(binding['work'])
    if not work.is_absolute() or not work.is_dir() or work.resolve()!=work:
        raise ValueError('Bound review working directory missing/unsafe')
    return manifest


def export(binding, session, target, stderr, *, environment=None):
    env = opencode_compat.environment(os.environ if environment is None else environment, binding['work'])
    server,env=native_server_route.route(binding,env)
    version = opencode_compat.major(binding['opencode'], env, binding['work'])
    if version==1 and server is not None:
        import native_v1_export
        return native_v1_export.export(binding,session,target,stderr,env)
    # Regular-file stdout avoids truncation from native CLI pipe buffering.
    with target.open('xb') as output,stderr.open('xb') as errors:
        def file_limit():
            _,hard = resource.getrlimit(resource.RLIMIT_FSIZE)
            limit = read_proof.MAX_EXPORT if hard==resource.RLIM_INFINITY else min(hard,read_proof.MAX_EXPORT)
            resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
        child = subprocess.Popen(opencode_compat.export_command(binding['opencode'],session,version,server=server),
                                  cwd=binding['work'],stdout=output,stderr=errors,
                                  env=env,start_new_session=True,preexec_fn=file_limit)
        try:
            code = child.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid,signal.SIGTERM)
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=3)
            raise ValueError('Native export timed out; process group recycled')
    target.chmod(0o444);stderr.chmod(0o444)
    if code:
        raise ValueError('Native export returned nonzero exit '+str(code))
    if target.stat().st_size>read_proof.MAX_EXPORT:
        raise ValueError('Native export exceeds 128 MiB; no truncated proof accepted')


def capture(binding, task_id, session):
    if not isinstance(session,str) or not re.fullmatch(r'ses_[A-Za-z0-9]+',session):
        raise ValueError('Need an actual native session ID, not a path or shell command')
    manifest = check(binding)
    task = next((t for t in manifest['tasks'] if t['id']==task_id),None)
    if not task or binding['task_fingerprints'].get(task_id)!=task['fingerprint']:
        raise ValueError('Task not among bound review owners')
    directory = Path(binding['output'])/(task_id+'-'+uuid.uuid4().hex)
    directory.mkdir()
    raw = directory/'session.json'
    result = {'format':'chip-review-native-delivery-attempt/v1','task_id':task_id,'session_id':session,
              'manifest_fingerprint':manifest['fingerprint'],'task_fingerprint':task['fingerprint'],
              'model_started':False,'status':'failed','whole_task_delivered':False,
              'interpretation':'Native export/content consistency only; no identity/comprehension/liveness or technical completion assertion.'}
    try:
        export(binding,session,raw,directory/'stderr.log')
        # Recheck protected runtime/input state after the actual export.
        check(binding)
        proof = read_proof.build_proof(manifest,task_id,[raw])
        if proof['owner_sessions']!=[session]:
            raise ValueError('Export does not contain this actual original owner session')
        destination = directory/'read-proof.json'
        publish(destination,proof)
        result.update(status='delivered' if proof['whole_task_delivered'] else 'incomplete',
                      proof=str(destination),proof_sha256=digest(destination),
                      session_export=str(raw),session_export_sha256=digest(raw),
                      whole_task_delivered=proof['whole_task_delivered'])
    except (OSError,ValueError,review.ReviewError,review_snapshot.SnapshotError) as error:
        result['error']=str(error)
    finally:
        for path in (raw,directory/'stderr.log'):
            if path.is_file() and not path.is_symlink():
                path.chmod(0o444)
    publish(directory/'attempt.json',result)
    return result


def main(binding,argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task',required=True,choices=sorted(binding['task_fingerprints']))
    parser.add_argument('--session',required=True)
    args = parser.parse_args(argv)
    try:
        value = capture(binding,args.task,args.session)
        print(json.dumps(value,ensure_ascii=False))
        return 0 if value['whole_task_delivered'] else 2
    except (OSError,ValueError,review.ReviewError,review_snapshot.SnapshotError) as error:
        print('native delivery: '+str(error),file=sys.stderr)
        return 2
