#!/usr/bin/env bash
set -euo pipefail

upgrade=false
if [[ ${1:-} == --upgrade ]]; then
    upgrade=true
    shift
fi
if [[ $# != 1 ]]; then
    printf 'Usage: %s [--upgrade] /path/to/centos7-lazyvim\n' "$0" >&2
    exit 2
fi
bundle=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
profile=$(cd -P -- "$1" && pwd)
config="$profile/config/centos7-dev-nvim"
destination="$profile/ai-addon"
loader="$config/lua/plugins/centos7-ai.lua"
[[ -f $config/init.lua && -d $profile/lazy/lazy.nvim && -d ${loader%/*} ]] ||
    { printf 'Expected an installed CentOS 7 LazyVim profile.\n' >&2; exit 1; }
exec 9>"$profile/.ai-install.lock"
flock -n 9 || { printf 'An AI addon installation is already running.\n' >&2; exit 1; }
if "$upgrade"; then
    [[ -d $destination && ! -L $destination && -f $loader && ! -L $loader ]] &&
        cmp -s -- "$loader" "$bundle/loader.lua" ||
        { printf 'Expected an existing AI addon and an unmodified compatible loader.\n' >&2; exit 1; }
else
    [[ ! -e $destination && ! -L $destination && ! -e $loader && ! -L $loader ]] ||
        { printf 'AI addon already exists in the selected profile.\n' >&2; exit 1; }
fi
(cd -- "$bundle" && sha256sum -c SHA256SUMS)
staging=$(mktemp -d "$profile/.ai-install.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
cp -R -- "$bundle/payload" "$staging/payload"
if "$upgrade"; then
    backup=$(mktemp -d "$profile/.ai-backup.XXXXXX")
    restore() {
        if [[ ! -e $destination && -d $backup/ai-addon ]]; then
            mv -T -- "$backup/ai-addon" "$destination"
        fi
        rm -rf -- "$staging"
    }
    trap restore EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    mv -T -- "$destination" "$backup/ai-addon"
    mv -T -- "$staging/payload" "$destination"
    printf 'Upgraded Neovim AI addon in %s\nPrevious version: %s\n' "$destination" "$backup/ai-addon"
    exit 0
fi
mv -T -- "$staging/payload" "$destination"
if ! (set -o noclobber; cat "$bundle/loader.lua" > "$loader"); then
    mv -T -- "$destination" "$staging/payload"
    exit 1
fi
printf 'Installed Neovim AI addon in %s\n' "$destination"
