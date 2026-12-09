"""One proof per unique original outcome event; never set-compress duplicates."""


def index(events,key,label):
    indexed={};errors=[]
    for event in events:indexed.setdefault(event[key],[]).append(event)
    for fingerprint,rows in indexed.items():
        if len(rows)!=1:
            errors.append({'path':'<native-events>','error':f'Duplicate {label} event fingerprint: {fingerprint}'})
    return indexed,errors


def match(indexed,key,result):
    fingerprint=result[key];events=indexed.get(fingerprint,[])
    if (len(events)!=1 or result.get('retained_content_verified') is not True
            or result.get('task_id')!=events[0]['task_id']
            or 'slot' in result and result['slot']!=events[0]['slot']):
        raise ValueError('Verified outcome does not cover one unique original owner/event')
    return fingerprint
