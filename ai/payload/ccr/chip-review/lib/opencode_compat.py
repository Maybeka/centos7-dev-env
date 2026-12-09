"""Native OpenCode CLI version boundary (Python >= 3.12).

Never requests config.get: its response may contain expanded credentials.
"""
import os
import re
import subprocess
import copy
from native_server_route import local_url


def environment(env, work):
    value = dict(env)
    value['PWD'] = str(work)  # V2 prefers PWD to process.cwd().
    return value


def major(executable, env=None, work=None):
    try:
        result = subprocess.run([str(executable), '--version'], env=environment(env or os.environ, work) if work else env,
                                cwd=work, capture_output=True, text=True, timeout=15, check=True)
    except (OSError,subprocess.SubprocessError) as error:
        raise ValueError('Cannot verify native OpenCode version; no export/model started') from error
    match = re.fullmatch(r'(?:opencode v)?([12])\.\d+\.\d+(?:[^\s]*)?', result.stdout.strip())
    if not match:
        raise ValueError('Unsupported native OpenCode version; refuse guessed CLI flags')
    return int(match[1])


def export_command(executable, session, version, *, server=None):
    if server is not None:
        if version!=2:raise ValueError('Pinned persistent native export requires OpenCode 2.x')
        return [str(executable),'session','export','--server',local_url(server),session]
    if version == 2:
        return [str(executable), 'session', 'export', '--standalone', session]
    if version == 1:
        return [str(executable), 'export', '--pure', session]
    raise ValueError('Unsupported native OpenCode major version')


def run_command(executable, model, prompt, work, version, agent=None, *, server=None):
    if server is not None and version!=2:raise ValueError('Pinned persistent native run requires OpenCode 2.x')
    flags = ['--server',local_url(server)] if server is not None else ['--standalone'] if version == 2 else ['--pure', '--dir', str(work)]
    command = [str(executable), 'run', *flags, '--format', 'json', '--model', model]
    if agent:
        command += ['--agent', agent]
    return command + [prompt]


def permission_rules(legacy,work=None):
    """Preserve ordered decisions; do not depend on V1 policy translation."""
    if not isinstance(legacy,dict):raise ValueError('Need legacy permission map')
    aliases={'bash':'shell','task':'subagent'}
    result=[]
    for action,decisions in legacy.items():
        action=aliases.get(action,action)
        if isinstance(decisions,str):decisions={'*':decisions}
        if not isinstance(decisions,dict):raise ValueError('Malformed permission decisions')
        for resource,effect in decisions.items():
            if effect not in {'allow','deny','ask'}:raise ValueError('Unknown permission effect')
            result.append({'action':action,'resource':resource,'effect':effect})
            # V2 FileAccess uses Location-relative resources for internal paths
            # even when read/write input.path is absolute. External paths remain
            # absolute. Keep both equivalent lexical forms, in original order.
            if work is not None and action in {'read','edit'} and os.path.isabs(resource):
                relative=os.path.relpath(resource,str(work))
                # Never turn /work/* into a global '*': V2 glob matching
                # would also match sibling/external resources. Specific input,
                # output and owner paths already have anchored aliases.
                if relative not in {'*','**'}:
                    result.append({'action':action,'resource':relative,'effect':effect})
    return result


def native_config(legacy,work):
    """Explicit V2 config, including primary's own scoped permissions.

    Custom child permissions are independent. Default deny precedes owner rules.
    Do not carry credentials except the existing environment reference.
    """
    model=legacy['model']
    providers={}
    for pid,original in legacy['provider'].items():
        provider=copy.deepcopy(original)
        if 'npm' in provider:provider['package']='aisdk:'+provider.pop('npm')
        elif pid!='deepseek':raise ValueError('Custom provider requires an explicit AI SDK package')
        provider['settings']=provider.pop('options')
        if not provider['settings'].get('apiKey','').startswith('{env:'):
            raise ValueError('Only environment credential references may enter isolated config')
        for mid,entry in list(provider['models'].items()):
            provider['models'][mid]={'name':entry.get('name',mid),'limit':entry['limit'],
                'capabilities':{'tools':True,'input':['text'],'output':['text']}}
        providers[pid]=provider
    agents={}
    for name,old in legacy['agent'].items():
        agent=copy.deepcopy(old)
        if 'prompt' in agent:agent['system']=agent.pop('prompt')
        agent['permissions']=permission_rules(agent.pop('permission'),work)
        agents[name]=agent
    agents['build']={'mode':'primary','model':model,'permissions':permission_rules(legacy['permission'],work)}
    agents['title']={'model':model}
    return {'$schema':legacy['$schema'],'model':model,'default_agent':'build',
        'providers':providers,'agents':agents,'skills':legacy['skills']['paths'],
        'permissions':[{'action':'*','resource':'*','effect':'deny'}],'plugins':[]}
