"""Attribute compiler artifacts to actual native owner tool exports, not prose."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import shlex


def audit(plan,manifest,exports,owner_sessions,fingerprint):
    root=Path(plan['work'])/'output/evidence'
    artifacts={str(p.resolve()):p for p in root.glob('task-*/*.json')}
    calls=[];errors=[];attributed=set()
    for owner,sessions in owner_sessions.items():
        bridge=plan.get('compiler_bridges',{}).get(owner)
        if not bridge:continue
        for session in sessions:
            for message in exports.get(session,{}).get('messages',[]):
                for part in message.get('parts',[]):
                    if part.get('type')!='tool' or part.get('tool')!='bash':continue
                    state=part.get('state',{})
                    try:argv=shlex.split(state.get('input',{}).get('command',''))
                    except ValueError:continue
                    if not argv or argv[0]!=bridge:continue
                    if argv[1:] in (['--help'],['-h']):continue
                    row={'owner':owner,'session':session,'tool_state':state.get('status'),'exit':state.get('metadata',{}).get('exit'),'verified':False}
                    calls.append(row)
                    if state.get('status')!='completed' or row['exit']!=0:
                        row['reason']='failed/unfinished native command';continue
                    try:
                        if any(token in {';','&&','||','|','>','2>&1'} for token in argv):raise ValueError('not a plain bridge command')
                        output=json.loads(state.get('output',''))
                        path=Path(output['artifact'])
                        directory=root/owner
                        if directory.is_symlink() or path.is_symlink() or path.parent!=directory or str(path.resolve()) not in artifacts:
                            raise ValueError('artifact outside its owner or missing')
                        document=json.loads(path.read_text())
                        identity=fingerprint({k:v for k,v in document.items() if k!='evidence_id'})
                        if document.get('format')!='chip-review-mcp-evidence/v2' or document.get('evidence_id')!=identity or output.get('evidence_id')!=identity:
                            raise ValueError('evidence identity mismatch')
                        if document.get('manifest_fingerprint')!=manifest['fingerprint'] or document.get('snapshot_id')!=manifest['snapshot']['snapshot_id']:
                            raise ValueError('manifest/snapshot mismatch')
                        server=Path(plan['mcp_server']).resolve()
                        if document.get('server')!=str(server) or document.get('server_sha256')!=hashlib.sha256(server.read_bytes()).hexdigest():
                            raise ValueError('server mismatch')
                        expected=plan['protected_input_hashes'].get(bridge)
                        if not expected or hashlib.sha256(Path(bridge).read_bytes()).hexdigest()!=expected:
                            raise ValueError('bridge changed')
                        if document.get('execution',{}).get('status')!='success' or output.get('tool')!=document.get('tool'):
                            raise ValueError('not successful bound evidence')
                        row.update(verified=True,evidence_id=identity,artifact=str(path))
                        attributed.add(str(path.resolve()))
                    except (ValueError,KeyError,TypeError,OSError) as error:
                        row['reason']=str(error);errors.append({'owner':owner,'session':session,'reason':str(error)})
    orphaned=sorted(set(artifacts)-attributed)
    return {'scope':'native tool invocation attribution, not semantic correctness or compiler completeness',
            'calls':calls,'verified_successful_calls':sum(r['verified'] for r in calls),
            'errors':errors,'unattributed_artifacts':orphaned,
            'integrity_passed':not errors and not orphaned,
            'autonomous_use_demonstrated':any(r['verified'] for r in calls)}
