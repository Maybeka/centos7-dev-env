# CentOS 7 开发环境构建、部署和打包

仓库提供流水线和完整的 AI／CCR v0.1.7 插件目录。基础环境沿用已验收的 CentOS 7.9 整包，构建时在本地组合并将字体切换到 JetBrainsMono NL Nerd Font Mono 3.4.0。构建脚本使用 Python 3.12 或更新版本。

## 构建

首次把已验收的基础包导入缓存。原版基础包包括编辑器、工具、输入法及其定制配置。

```sh
python3 release.py build build/v1 \
  --baseline /path/to/centos7-dev-complete-r3-sv-ad3921ba-slang-b30d0c7-ty1.1.0-public.tar
```

字体归档由脚本从 Nerd Fonts 官方发行下载一次。缓存默认放在项目的 `.cache/`，使用 SHA-256 核对命中的内容，命中时直接复用。下次拉取后可以完全离线构建到新的目录。

```sh
git pull --ff-only
python3 release.py build build/v2 --offline
```

可用 `--cache /path/to/cache` 指定持久缓存目录。基础整包需要首次用 `--baseline` 提供。编译器、词库及其他已验收产物从这份缓存整包取出。需要切换 AI 版本时，可使用 `--ai /path/to/unpacked-ai-release`。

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
