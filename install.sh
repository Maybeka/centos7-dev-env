#!/usr/bin/env bash
set -euo pipefail

bundle=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
keep_rime=false
replace_nvim=false
set_terminal_font=false
while (( $# )); do
    case "$1" in
        --keep-rime-registration) keep_rime=true ;;
        --replace-nvim) replace_nvim=true ;;
        --set-terminal-font) set_terminal_font=true ;;
        *) printf 'Usage: %s [--keep-rime-registration] [--replace-nvim] [--set-terminal-font]\n' "$0" >&2; exit 2 ;;
    esac
    shift
done

for required in fc-cache fc-match ibus; do
    command -v "$required" >/dev/null || { printf 'Required system command: %s\n' "$required" >&2; exit 1; }
done

entry="$HOME/.local/bin/nvim"
if [[ -e $entry || -L $entry ]]; then
    if ! "$replace_nvim" || [[ ! -L $entry ]]; then
        printf 'Existing launcher: %s. Use --replace-nvim to replace a symlink.\n' "$entry" >&2
        exit 1
    fi
fi
if ! "$keep_rime" && [[ -e $HOME/.local/share/rime-ice/ibus-component/rime.xml ]]; then
    printf 'Existing Rime registration. Use --keep-rime-registration to retain it.\n' >&2
    exit 1
fi

(cd -- "$bundle" && sha256sum -c SHA256SUMS)
mkdir -p -- "$HOME/.local/opt" "$HOME/.local/bin"
release=$(mktemp -d "$HOME/.local/opt/centos7-dev-complete.XXXXXX")
printf 'Installing in %s\n' "$release"
tar -xzf "$bundle/payload/centos7-dev-project-acceptance-r3-sv-ad3921ba.tar.gz" -C "$release"
tar -xzf "$bundle/payload/centos7-dev-lazyvim-profile-acceptance-r3.tar.gz" -C "$release"
installer="$release/centos7-dev/bin/centos7-dev"
"$installer" nvim-install "$bundle/payload/centos7-dev-neovim-v0.12.7-x86_64.tar.gz" "$release/neovim"
"$installer" nvim-tools-install "$bundle/payload/centos7-dev-editor-tools-x86_64-no-nim-sv-ad3921ba.tar.gz" "$release/centos7-lazyvim/tools"
"$installer" rime-install "$bundle/payload/centos7-dev-rime-x86_64.tar.gz" "$release/rime"

if [[ -f $bundle/ai-addon.tar.gz ]]; then
    mkdir -p "$release/.addon-stage"
    tar -xzf "$bundle/ai-addon.tar.gz" -C "$release/.addon-stage"
    bash "$release/.addon-stage/ai/install.sh" "$release/centos7-lazyvim"
    rm -rf -- "$release/.addon-stage"
else
    bash "$bundle/ai-addon/install.sh" "$release/centos7-lazyvim"
fi

font_dir="$HOME/.local/share/fonts/centos7-dev-jetbrains-mono-nl-nf-3.4.0"
install -d -- "$font_dir"
install -m 644 -- "$bundle"/fonts/*.ttf "$bundle/fonts/OFL.txt" "$font_dir"
fc-cache -f "$font_dir"
family='JetBrainsMonoNL Nerd Font Mono'
match=$(fc-match -f '%{file}' "$family")
[[ $match == "$font_dir/"* ]] || { printf 'Fontconfig selected %s\n' "$match" >&2; exit 1; }

cat > "$release/nvim" <<'WRAPPER'
#!/usr/bin/env bash
set -euo pipefail
entry=$(readlink -f -- "${BASH_SOURCE[0]}")
release=${entry%/*}
export CENTOS7_DEV_NVIM="$release/neovim/bin/nvim"
exec "$release/centos7-dev/bin/centos7-dev" nvim-lazyvim "$release/centos7-lazyvim" "$@"
WRAPPER
chmod 755 "$release/nvim"
"$release/nvim" --version | head -1

if "$keep_rime"; then
    printf 'Retained the existing IBus registration. Packaged engine: %s/rime\n' "$release"
else
    "$release/rime/configure-ibus.sh"
    printf 'Reopen the desktop session and select Rime in the IBus input sources.\n'
fi

if ! bash -lc 'case ":$PATH:" in *":$HOME/.local/bin:"*) exit 0;; *) exit 1;; esac'; then
    bash_profile="$HOME/.bash_profile"
    for candidate in "$HOME/.bash_profile" "$HOME/.bash_login" "$HOME/.profile"; do
        if [[ -r $candidate ]]; then bash_profile=$candidate; break; fi
    done
    cat >> "$bash_profile" <<'BASH_PROFILE'

# CentOS 7 development tools
export PATH="$PATH:$HOME/.local/bin"
BASH_PROFILE
fi

if command -v tcsh >/dev/null && ! tcsh -c 'if ( ":${PATH}:" !~ *":$HOME/.local/bin:"* ) exit 1'; then
    csh_profile="$HOME/.cshrc"
    if [[ -f $HOME/.tcshrc ]]; then csh_profile="$HOME/.tcshrc"; fi
    cat >> "$csh_profile" <<'CSH_PROFILE'

# CentOS 7 development tools
if ( ":${PATH}:" !~ *":$HOME/.local/bin:"* ) set path = ( $path "$HOME/.local/bin" )
CSH_PROFILE
fi

if [[ -L $entry ]]; then
    ln -sT -- "$(readlink -- "$entry")" "$release/previous-nvim"
    ln -sT -- "$release/nvim" "$release/nvim.link"
    mv -Tf -- "$release/nvim.link" "$entry"
else
    ln -sT -- "$release/nvim" "$entry"
fi
printf 'Launcher: %s\nFont: %s\n' "$entry" "$match"

if "$set_terminal_font" && [[ -n ${DBUS_SESSION_BUS_ADDRESS:-} ]] && command -v gsettings >/dev/null &&
    gsettings list-schemas | grep -Fx 'org.gnome.Terminal.ProfilesList' >/dev/null; then
    uuid=$(gsettings get org.gnome.Terminal.ProfilesList default | tr -d "'")
    if [[ $uuid =~ ^[[:xdigit:]-]{36}$ ]]; then
        terminal_profile="org.gnome.Terminal.Legacy.Profile:/org/gnome/terminal/legacy/profiles:/:${uuid}/"
        current_font=$(gsettings get "$terminal_profile" font | tr -d "'")
        font_size=${current_font##* }
        if [[ ! $font_size =~ ^[0-9]+([.][0-9]+)?$ ]]; then font_size=11; fi
        gsettings set "$terminal_profile" font "$family $font_size"
        gsettings set "$terminal_profile" use-system-font false
        printf 'GNOME Terminal font: %s\n' "$(gsettings get "$terminal_profile" font)"
    fi
else
    printf 'For a local terminal profile, select %s. SSH uses the client terminal font.\n' "$family"
fi
