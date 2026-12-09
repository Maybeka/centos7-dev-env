"""Bounded immutable authority projections, not review or replacement inventories."""
from __future__ import annotations
import copy
import json
from traceability import verify_inventory, canonical_hash, matrix_policy, TraceError

PAGE_BYTES = 48*1024


def authority_page(manifest, inventory, offset=0, limit=20, expect_inventory=None):
    verify_inventory(manifest,inventory)
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=200:
        raise TraceError('offset 为非负整数；limit 为 1 至 200')
    if offset and expect_inventory is None:
        raise TraceError('续页必须传 --expect-inventory，不能混用另一份库存的 offset')
    if expect_inventory is not None and expect_inventory!=inventory['fingerprint']:
        raise TraceError('inventory fingerprint 已变化，重新从首页遍历')
    total=sum(len(group['items']) for group in inventory['lists'])
    if offset>total: raise TraceError('offset 超过完整库存条目数')
    policy=matrix_policy(inventory['spec'])
    value={'format':'chip-review-authority-page/v1','manifest_fingerprint':manifest['fingerprint'],
           'snapshot_id':inventory['snapshot_id'],'inventory_fingerprint':inventory['fingerprint'],
           'counts':copy.deepcopy(inventory['counts']),'total_items':total,'offset':offset,
           'requested_limit':limit,'returned_count':0,'next_offset':None,'byte_budget':PAGE_BYTES,
           **copy.deepcopy(policy),
           'items':[],'fingerprint':'0'*64,
           'policy':'immutable projection only; validate uses full original inventory; traversal is not review completion'}
    def size(): return len((json.dumps(value,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
    index=0
    for group in inventory['lists']:
        for item in group['items']:
            if index>=offset and len(value['items'])<limit:
                row={'index':index,'kind':group['kind'],'authority_path':group['path'],
                     'authority_sha256':group['sha256'],'item':copy.deepcopy(item)}
                value['items'].append(row)
                value['returned_count']=len(value['items'])
                stop=offset+len(value['items'])
                value['next_offset']=stop if stop<total else None
                if size()>PAGE_BYTES:
                    value['items'].pop()
                    if not value['items']: raise TraceError('单条权威条目或公共元数据超过页预算；不截断、不丢弃字段')
                    value['returned_count']=len(value['items'])
                    value['next_offset']=offset+len(value['items'])
                    value.pop('fingerprint');value['fingerprint']=canonical_hash(value)
                    return value
            index+=1
            if len(value['items'])==limit: break
        if len(value['items'])==limit: break
    if size()>PAGE_BYTES: raise TraceError('公共元数据超过页预算')
    value.pop('fingerprint');value['fingerprint']=canonical_hash(value)
    return value
