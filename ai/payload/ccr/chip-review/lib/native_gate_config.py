"""Version-specific thin adapter registration; no user config writes."""
import copy
from pathlib import Path


def register(config,major,plugin,options):
    result=copy.deepcopy(config);plugin=Path(plugin).resolve()
    if major==1:
        if any(key in result for key in ('providers','agents','plugins')):
            raise ValueError('V1 gate requires original V1 configuration')
        entry=plugin/'v1.mjs'
        if not entry.is_file():raise ValueError('Missing V1 adapter')
        result['plugin']=[*result.get('plugin',[]),[entry.as_uri(),copy.deepcopy(options)]]
    elif major==2:
        if any(key in result for key in ('provider','agent','plugin')):
            raise ValueError('V2 gate requires explicit V2 configuration')
        if not (plugin/'index.mjs').is_file():raise ValueError('Missing V2 adapter')
        result['plugins']=[*result.get('plugins',[]),{'package':str(plugin),'options':copy.deepcopy(options)}]
    else:raise ValueError('Unsupported OpenCode gate version')
    return result
