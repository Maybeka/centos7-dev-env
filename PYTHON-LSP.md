# Python 语言服务切换

直接运行 `nvim` 默认使用 Pyright。要在当前项目的这一次会话里使用随包提供的 ty 1.1.0，在 Bash、csh 或 tcsh 中执行：

```sh
env CENTOS7_DEV_PYTHON_LSP=ty nvim .
```

打开 Python 文件后用 `:LspInfo` 确认当前服务器。普通启动会恢复 Pyright。如果已把变量写入 shell 配置，可以用 `env -u CENTOS7_DEV_PYTHON_LSP nvim .` 临时恢复。每个会话只运行一个 Python 类型语言服务器。现有格式化设置继续生效。

## 适配项目

- 虚拟环境放在项目的 `.venv`，或用 `:VenvSelect` 选已有环境。项目若固定使用某个环境，可在配置中设置 `python = ".venv"`。
- ty 使用 `pyproject.toml` 的 `[tool.ty.*]` 或独立的 `ty.toml`。把 Python 版本、额外导入路径和规则按需迁移，原有 Pyright 配置和 CI 可以保留。
- `# pyright: ignore[...]` 里的规则名需要换成对应的 `# ty: ignore[规则名]`。第三方库缺少类型信息时，把对应类型桩按项目依赖装到所选虚拟环境，例如 PyYAML 对应 `types-PyYAML`。

```toml
# pyproject.toml 示例，版本和导入路径按项目填写
[tool.ty.environment]
python-version = "3.12"
extra-paths = ["./shared"]
```

[配置参考](https://docs.astral.sh/ty/reference/configuration/) · [从 Pyright 迁移](https://docs.astral.sh/ty/coming-from-mypy-or-pyright/)
