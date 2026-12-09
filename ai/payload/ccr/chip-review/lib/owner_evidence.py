"""Scoped native-test compiler bridge; no caller-selected manifest/output/server."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import signal
import uuid
import chip_review as review
import filelist_config as config


def root_environment(names):
    try:return config.root_environment(names)
    except config.ConfigurationError as error:raise review.ReviewError(str(error)) from error


def prefix_environment(entries):
    try:return config.prefix_environment(entries)
    except config.ConfigurationError as error:raise review.ReviewError(str(error)) from error


def project_environment(snapshot_root,roots,prefixes):
    try:return config.project_environment(snapshot_root,roots,prefixes)
    except config.ConfigurationError as error:raise review.ReviewError(str(error)) from error


def main(binding,argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    inputs=parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--filelist')
    inputs.add_argument('--file',action='append',dest='files')
    parser.add_argument('--top',action='append',dest='tops',help='explicit project top module; repeat when needed')
    parser.add_argument('--tool',choices=('pyslang_get_diagnostics','pyslang_get_project_summary'),default='pyslang_get_diagnostics')
    parser.add_argument('--startup-timeout',type=float,default=30)
    parser.add_argument('--request-timeout',type=float,default=120)
    parser.add_argument('--total-timeout',type=float,default=180)
    args=parser.parse_args(argv)
    if not (0<args.startup_timeout<=120 and 0<args.request_timeout<=600 and 0<args.total_timeout<=900):
        parser.error('有限时预算上限为 startup 120/request 600/total 900 秒')
    try:
        tasks=Path(binding['tasks'])
        if hashlib.sha256(tasks.read_bytes()).hexdigest()!=binding['tasks_sha256']:
            raise review.ReviewError('原 manifest 被改写，拒绝执行')
        manifest=review.load_json(tasks)
        values=project_environment(manifest['snapshot']['root'],binding.get('root_environment',[]),binding.get('prefix_environment',[])) if binding.get('root_environment') or binding.get('prefix_environment') else {}
        owner=next((t for t in manifest['tasks'] if t['id']==binding['task_id']),None)
        if not owner or owner['fingerprint']!=binding['task_fingerprint']:
            raise review.ReviewError('owner task 绑定失效')
        directory=Path(binding['output'])
        if directory.is_symlink() or directory.resolve()!=directory or not directory.is_dir():
            raise review.ReviewError('证据输出目录不存在或已被替换')
        query={'project_root':manifest['repository']}
        if args.filelist:query['filelist']=args.filelist
        else:query['files']=args.files
        if args.tops:query['top_modules']=args.tops
        previous=os.environ.get('CHIP_REVIEW_MCP_SERVER')
        previous_allowed=os.environ.get('PYSLANG_MCP_FILELIST_ROOT_VARS')
        previous_prefixes=os.environ.get('PYSLANG_MCP_FILELIST_PREFIX_VARS')
        previous_roots={n:os.environ.get(n) for n in values}
        os.environ.update(values)
        os.environ['PYSLANG_MCP_FILELIST_ROOT_VARS']=','.join(n for n in values if n.endswith('_ROOT'))
        os.environ['PYSLANG_MCP_FILELIST_PREFIX_VARS']=','.join(n for n in values if n.endswith('_PREFIX'))
        os.environ['CHIP_REVIEW_MCP_SERVER']=binding['server']
        def interrupt(signum,frame):raise KeyboardInterrupt('native owner terminated')
        previous_signal=signal.signal(signal.SIGTERM,interrupt)
        try:
            value=review.mcp_evidence(Path(manifest['repository']),args.tool,query,args.startup_timeout,
                                      args.request_timeout,args.total_timeout,manifest,
                                      filelist_root_env=binding.get('root_environment',[]),filelist_prefix_env=binding.get('prefix_environment',[]))
        finally:
            signal.signal(signal.SIGTERM,previous_signal)
            if previous is None:os.environ.pop('CHIP_REVIEW_MCP_SERVER',None)
            else:os.environ['CHIP_REVIEW_MCP_SERVER']=previous
            if previous_allowed is None:os.environ.pop('PYSLANG_MCP_FILELIST_ROOT_VARS',None)
            else:os.environ['PYSLANG_MCP_FILELIST_ROOT_VARS']=previous_allowed
            if previous_prefixes is None:os.environ.pop('PYSLANG_MCP_FILELIST_PREFIX_VARS',None)
            else:os.environ['PYSLANG_MCP_FILELIST_PREFIX_VARS']=previous_prefixes
            for name,previous_value in previous_roots.items():
                if previous_value is None:os.environ.pop(name,None)
                else:os.environ[name]=previous_value
        target=directory/(uuid.uuid4().hex+'.json')
        scratch=target.with_suffix('.pending')
        with scratch.open('x',encoding='utf-8') as stream:
            json.dump(value,stream,ensure_ascii=False,indent=2);stream.write('\n')
        scratch.chmod(0o444)
        os.link(scratch,target)
        scratch.unlink()
        print(json.dumps({'artifact':str(target),'evidence_id':value['evidence_id'],
                          'tool':value['tool'],'execution':value['execution'],
                          'policy':'read artifact diagnostics; tool success is not compile success or runtime behavior'},ensure_ascii=False))
        return 0
    except (OSError,review.ReviewError) as error:
        print('owner evidence: '+str(error),file=sys.stderr)
        return 2
