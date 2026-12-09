# CentOS 7.9 x86_64 完整部署

在 CentOS 7.9 的目标账号下，从构建结果目录运行 `bash install.sh`。脚本会校验本地文件并部署 Neovim、LazyVim、工具、Rime、四种 JetBrainsMono NL Nerd Font Mono 字形和 AI／CCR。部署无需联网。

已有 Rime 注册时，可加 `--keep-rime-registration` 继续使用旧的 IBus 注册和现有词库。若明确要切换已有 nvim 启动链接，可加 `--replace-nvim`，安装器会记录原链接。安装完整环境会创建一个新环境目录。在 GNOME 桌面会话中加 `--set-terminal-font` 可将默认终端配置切到 NL 字体并保留字号。安装器在启动路径缺少 `~/.local/bin` 时会追加对应的 shell 配置。

这套部署需要 IBus、GTK 3 和 Fontconfig。SSH 终端的字体由客户端设置。使用 AI 功能时需要另外配置可访问的模型端点。纯 AI 插件升级可以使用单独的 AI 发行目录。Windows 构建结果中的 AI 发行目录以 `ai-addon.tar.gz` 提供，解压后运行 `bash ai/install.sh --upgrade /path/to/centos7-lazyvim`。
