"""Explicit project-only filelist configuration, resolved inside a snapshot."""
from pathlib import Path
import re


class ConfigurationError(RuntimeError):
    pass


def valid_name(name,suffix):
    return bool(re.fullmatch(r'[A-Z][A-Z0-9_]*_'+suffix,name)) and not name.startswith(('CCR_','PYSLANG_','LD_','PYTHON','CODEX_'))


def root_environment(entries):
    if not isinstance(entries,list):raise ConfigurationError('项目根变量必须为列表')
    keys=[]
    for entry in entries:
        if not isinstance(entry,str):raise ConfigurationError('项目根变量必须为字符串')
        name,separator,relative=entry.partition('=')
        if not valid_name(name,'ROOT'):raise ConfigurationError('仅显式批准的项目 *_ROOT 变量可绑定快照')
        if separator and (not relative or Path(relative).is_absolute() or '..' in Path(relative).parts or '$' in relative):
            raise ConfigurationError('项目根映射必须为快照内的相对目录')
        keys.append(name)
    if len(set(keys))!=len(keys):raise ConfigurationError('项目根变量不能重复')
    return entries


def prefix_environment(entries):
    if not isinstance(entries,list):raise ConfigurationError('文件名前缀配置必须为列表')
    values={}
    for entry in entries:
        if not isinstance(entry,str):raise ConfigurationError('文件名前缀配置必须为字符串')
        name,separator,value=entry.partition('=')
        if not separator or not valid_name(name,'PREFIX') or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*',value) or name in values:
            raise ConfigurationError('仅允许显式项目 *_PREFIX=标识符，不允许路径或 shell 语法')
        values[name]=value
    return values


def project_environment(snapshot_root,roots,prefixes):
    root=Path(snapshot_root).resolve()
    values=prefix_environment(prefixes)
    for entry in root_environment(roots):
        name,separator,relative=entry.partition('=')
        path=(root/(relative if separator else '.')).resolve()
        if not path.is_relative_to(root) or not path.is_dir():
            raise ConfigurationError('项目根映射不在快照内或目录不存在：'+name)
        values[name]=str(path)
    return values
