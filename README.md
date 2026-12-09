# CentOS 7 开发环境构建、部署和打包

仓库提供完整的 CentOS 7.9 构建流程和 AI／CCR v0.1.7 插件。构建把锁定的依赖和项目产物组合到可直接部署的目录，终端字体使用 JetBrainsMono NL Nerd Font Mono 3.4.0。组装步骤需要 Linux x86_64 和 Python 3.12 或更新版本。Windows 可以通过 SSH 从本地发起构建。

## 从 Windows 发起构建

在 PowerShell 中运行以下命令。Windows 端需要 Git、Python 3.12+ 和 OpenSSH 客户端。构建机需要 Linux x86_64、Git 和 Python 3.12+，并已配置可用的 SSH 密钥或 SSH Agent。可在 SSH 配置里设置构建机别名、用户名、端口和密钥路径。

```powershell
git pull --ff-only
py -3.12 release.py remote-build .\centos7-dev-v1.tar.gz --ssh centos-build
```

脚本以本地已提交的 Git 版本为准，将源码和随仓库提供的定制产物发给构建机。构建机自行校验并补齐缓存，组装完成后将完整包返回 Windows，脚本同时写出 SHA-256。远端默认复用 `~/.cache/centos7-dev-build`，临时构建目录会清理。无需 Docker。Linux 组装仍在构建机执行。

如果构建机的 Python 3.12 使用独立路径，加 `--remote-python /path/to/bin/python3`。构建机没有外网、且缓存已经准备好时可加 `--offline`。接着将完整包传到目标机解压，再运行其中的 `install.sh`。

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
