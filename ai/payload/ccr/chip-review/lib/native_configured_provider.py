"""Read explicitly selected provider into child environment; never print keys."""
import copy
import json
from pathlib import Path

KEY_ENV='CCR_FULL_PROVIDER_KEY'


def selected(path,model,env):
    pid,mid=model.split('/',1)
    document=json.loads(Path(path).read_text())
    provider=copy.deepcopy(document.get('providers',document.get('provider',{}))[pid])
    if 'settings' in provider:
        provider['options']=provider.pop('settings');package=provider.pop('package')
        if not package.startswith('aisdk:'):raise ValueError('Selected provider package unsupported')
        provider['npm']=package.removeprefix('aisdk:')
    provider['models']={mid:provider['models'][mid]}
    key=provider.get('options',{}).get('apiKey')
    if not isinstance(key,str) or not key:raise ValueError('Selected provider credential unavailable')
    if key.startswith('{env:') and key.endswith('}'):key=env.get(key[5:-1])
    if not key:raise ValueError('Selected provider credential environment unavailable')
    env[KEY_ENV]=key;provider['options']['apiKey']='{env:'+KEY_ENV+'}'
    return provider
