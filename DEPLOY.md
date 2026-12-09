# CentOS 7.9 x86_64 完整部署

在 CentOS 7.9 的目标账号下，从构建结果目录运行 `bash install.sh`。脚本会校验本地文件并部署 Neovim、LazyVim、工具、Rime、四种 JetBrainsMono NL Nerd Font Mono 字形和 AI／CCR。部署无需联网。

已有 Rime 注册时，可加 `--keep-rime-registration` 继续使用旧的 IBus 注册和现有词库。若明确要切换已有 nvim 启动链接，可加 `--replace-nvim`，安装器会记录原链接。安装完整环境会创建一个新环境目录。在 GNOME 桌面会话中运行时，原安装器会将默认终端配置切到 NL 字体并保留字号。

这套部署需要 IBus、GTK 3 和 Fontconfig。SSH 终端的字体由客户端设置。使用 AI 功能时需要另外配置可访问的模型端点。纯 AI 插件升级可单独运行 `bash ai-addon/install.sh --upgrade /path/to/centos7-lazyvim`。
