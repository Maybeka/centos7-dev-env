local profile = vim.env.XDG_CONFIG_HOME and vim.fs.dirname(vim.env.XDG_CONFIG_HOME)
if not profile then return {} end
local root = vim.fs.joinpath(profile, "ai-addon")
if vim.fn.isdirectory(root) ~= 1 then return {} end
vim.env.CENTOS7_AI_ADDON_ROOT = root
vim.env.CENTOS7_AI_CCR_RUNNER = vim.env.CENTOS7_AI_CCR_RUNNER or vim.fs.joinpath(root, "ccr", "review.py")
vim.env.CENTOS7_AI_SLANG_SERVER = vim.env.CENTOS7_AI_SLANG_SERVER or vim.env.SLANG_SERVER_FORK_BIN
local python = vim.fs.joinpath(profile, "tools", "bin", "python3")
if not vim.env.CENTOS7_AI_PYTHON and vim.fn.executable(python) == 1 then
  vim.env.CENTOS7_AI_PYTHON = python
end
vim.opt.rtp:prepend(root)
dofile(vim.fs.joinpath(root, "plugin", "centos7-ai-skills.lua"))
dofile(vim.fs.joinpath(root, "plugin", "centos7-ccr.lua"))
return dofile(vim.fs.joinpath(root, "lua", "plugins", "centos7-ai.lua"))
