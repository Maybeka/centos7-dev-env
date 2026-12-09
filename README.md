# CentOS 7 开发环境构建、部署和打包

仓库提供完整的 CentOS 7.9 构建流程和 AI／CCR v0.1.7 插件。构建把锁定的依赖和项目产物组合到可直接部署的目录，终端字体使用 JetBrainsMono NL Nerd Font Mono 3.4.0。Windows 本机使用 Git 和 Python 3.14+ 构建。Linux 原有构建入口可继续使用 Python 3.12+。

## 在 Windows 本机运行

在 PowerShell 中执行：

```powershell
git pull --ff-only
py -3.14 release.py build .\build\v1
py -3.14 release.py pack .\build\v1 .\centos7-dev-v1.tar.gz
```

Windows 构建使用 Python 直接读取已校验的 Conda 和 npm 归档，保留 Linux 文件模式、符号链接和重定位记录。Windows 无需安装 Docker、WSL、Micromamba 或 Node.js，无需连接构建服务器。普通构建会校验本地缓存并补齐缺项，无需另外执行 `fetch`。若明确要断网构建，加 `--offline`。

将生成的完整包和 SHA-256 文件传给 CentOS 7.9 目标机，校验、解压后执行其中的 `install.sh`。工具环境的路径重定位由目标机安装脚本完成。

## 下载和构建

```sh
git pull --ff-only
python3 release.py build build/v1
```

- Neovim、ty、Micromamba 和字体从各自的固定发行地址下载。
- Conda 依赖从 `locks/conda.json` 中的精确 URL 下载，随后用 Micromamba 从本地缓存装配。npm 依赖从 `locks/package-lock.json` 的地址下载，再用 npm 离线安装。
- LazyVim 依赖从 `locks/plugins.json` 指定的 GitHub 仓库获取，缓存固定提交。
- `vendor/` 随 Git 检出提供四份自有产物，包含定制 Rime、配置和 SlangServer、编译后的解析器及包装脚本。构建按 `locks/custom.json` 校验这些文件。
- 默认缓存目录为 `.cache/`。校验通过的缓存会直接复用。下载阶段可以先单独执行 `python3 release.py fetch`，复制缓存到构建机后执行 `python3 release.py build build/v1 --offline`。

## 部署

在 CentOS 7.9 上直接从构建目录运行 `bash build/v2/install.sh`。已有 IBus 注册时加 `--keep-rime-registration`。从已存在的 nvim 启动链接切换到新环境时，明确加 `--replace-nvim`。完整部署的行为见 [DEPLOY.md](DEPLOY.md)。

## 打包

打包阶段只读已构建目录。省略 `--base` 会生成可独立解压部署的完整包；指定基准目录会生成文件级增量。两种包都带 SHA-256。

```sh
python3 release.py pack build/v2 centos7-dev-v2.tar.gz
python3 release.py pack build/v2 centos7-dev-v1-to-v2.tar.gz --base build/v1
```

接收方先验证增量包 SHA-256，再用同一基准构建目录重建。重建到新目录，基准目录保留。

```sh
sha256sum -c centos7-dev-v1-to-v2.tar.gz.sha256
python3 release.py apply build/v1 centos7-dev-v1-to-v2.tar.gz build/reconstructed-v2
```

增量的比较单位为文件。若底层某个现存工具归档发生变化，会包含整个归档文件。
