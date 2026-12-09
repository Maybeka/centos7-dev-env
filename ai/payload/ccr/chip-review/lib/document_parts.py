"""Read-only package provenance diagnostics, never a binary semantic decoder."""
import hashlib
import io
import posixpath
from urllib.parse import unquote, urlsplit
import zipfile

from source_representation import xlsx_representation
from traceability import local, xml


def inspect_parts(raw):
    # Reuse the full existing ZIP/XML bounds and representation validation.
    # This diagnostic does not change that representation or its read gate.
    _, metadata=xlsx_representation(raw)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names=set(archive.namelist());defaults={};overrides={};relationships=[]
        if '[Content_Types].xml' in names:
            for node in xml(archive.read('[Content_Types].xml')):
                if local(node.tag)=='Default':defaults[node.get('Extension')]=node.get('ContentType')
                if local(node.tag)=='Override':overrides[node.get('PartName','').lstrip('/')]=node.get('ContentType')
        for name in sorted(names):
            if not name.endswith('.rels'):continue
            directory=posixpath.dirname(name)
            if posixpath.basename(directory)!='_rels':continue
            source=posixpath.join(posixpath.dirname(directory),posixpath.basename(name)[:-5])
            base=posixpath.dirname(source)
            for node in xml(archive.read(name)):
                if local(node.tag)!='Relationship':continue
                target=node.get('Target','');mode=node.get('TargetMode','Internal');resolved=None
                reason=None
                if mode=='External':reason='external target retained; not fetched'
                elif mode!='Internal':reason='unknown target mode'
                else:
                    uri=urlsplit(target)
                    decoded=unquote(uri.path)
                    if uri.scheme or uri.netloc or '\\' in decoded or not decoded:
                        reason='unsupported internal target URI'
                    else:
                        resolved=posixpath.normpath(decoded.lstrip('/') if decoded.startswith('/') else posixpath.join(base,decoded))
                        if resolved=='..' or resolved.startswith('../'):
                            resolved=None;reason='target escapes package'
                        elif resolved not in names:reason='target missing from package'
                relationships.append({'relationship_part':name,'source_part':source or '/',
                    'id':node.get('Id'),'type':node.get('Type'),'target':target,'target_mode':mode,
                    'resolved_target':resolved,'resolution_note':reason})
        opaque=[]
        for item in metadata['opaque_parts']:
            name=item['path'];incoming=[row for row in relationships if row['resolved_target']==name and row['resolution_note'] is None]
            types={row['type'] for row in incoming};hint='unclassified_binary'
            if 'http://customschemas.google.com/relationships/workbookmetadata' in types:
                hint='google_custom_workbook_metadata_relationship'
            elif 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/printerSettings' in types:
                hint='ooxml_printer_settings_relationship'
            opaque.append({**item,'declared_content_type':overrides.get(name,defaults.get(name.rsplit('.',1)[-1])),
                'incoming_relationships':incoming,'relationship_hint':hint,'semantic_decoder_available':False,
                'interpretation_complete':False})
        return {'format':'chip-review-document-parts-diagnostic/v1','source_sha256':hashlib.sha256(raw).hexdigest(),
            'projection_sha256':metadata['projection_sha256'],'opaque_parts':opaque,
            'unresolved_or_external_relationships':[row for row in relationships if row['resolution_note'] is not None],
            'complete_interpretation_input':metadata['complete_interpretation_input'],
            'completion_declared':False,'semantic_acceptance':False,
            'policy':'Relationship provenance is not a binary schema; raw parts and original interpretation boundary are unchanged.'}
