# CentOS 7 开发环境构建、部署和打包

仓库提供完整的 CentOS 7.9 构建流程和 AI／CCR v0.1.7 插件。构建把锁定的依赖和项目产物组合到可直接部署的目录，终端字体使用 JetBrainsMono NL Nerd Font Mono 3.4.0。构建需要 Linux x86_64 和 Python 3.12 或更新版本。依赖下载也可在其他平台提前执行。

## 下载和构建

```sh
git pull --ff-only
python3 release.py build build/v1 --custom-url 'https://your-artifact-host/path'
```

- Neovim、ty、Micromamba 和字体从各自的固定发行地址下载。
- Conda 依赖从 `locks/conda.json` 中的精确 URL 下载，随后用 Micromamba 从本地缓存装配。npm 依赖从 `locks/package-lock.json` 的地址下载，再用 npm 离线安装。
- LazyVim 依赖从 `locks/plugins.json` 指定的 GitHub 仓库获取，缓存固定提交。
- `locks/custom.json` 列出四项项目产物，包括 Rime、配置和 SlangServer、编译后的解析器及包装脚本。首次使用可把该目录的托管地址配置成 `--custom-url` 或 `CENTOS7_CUSTOM_URL`。也可直接复用现有的 `.cache/custom/`。四项资产对应独立文件。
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
