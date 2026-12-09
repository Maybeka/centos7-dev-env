# CentOS 7 开发环境构建、部署和打包

仓库提供流水线和完整的 AI／CCR v0.1.7 插件目录。基础环境沿用已验收的 CentOS 7.9 整包，构建时在本地组合并将字体切换到 JetBrainsMono NL Nerd Font Mono 3.4.0。构建脚本使用 Python 3.12 或更新版本。

## 构建

首次构建时，把已验收基础包的下载地址传给脚本。脚本会下载基础环境和 Nerd Fonts 官方字体归档，按固定 SHA-256 校验，再生成本地构建目录。可用环境变量 `CENTOS7_BASELINE_URL` 配置固定地址。

```sh
python3 release.py build build/v1 --baseline-url 'https://your-artifact-host/path/to/base.tar'
```

基础整包包含编辑器、工具、输入法及其定制配置，目前需要提供可访问的托管地址。已经有本地基础包时，也可用 `--baseline /path/to/base.tar` 导入。

缓存默认在项目的 `.cache/`，也可用 `--cache /path/to/cache` 指定持久路径。命中且校验通过的文件直接复用。后续构建可以完全离线。

```sh
git pull --ff-only
python3 release.py build build/v2 --offline
```

需要切换 AI 版本时，可使用 `--ai /path/to/unpacked-ai-release`。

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
