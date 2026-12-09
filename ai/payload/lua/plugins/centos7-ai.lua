local base_url = vim.env.CENTOS7_AI_URL
local addon = vim.env.CENTOS7_AI_ADDON_ROOT
local model = vim.env.CENTOS7_AI_MODEL
if not base_url or base_url == "" or not model or model == "" then
  return {}
end

local function context_code(context)
  if context.is_visual and type(context.code) == "string" then
    return context.code
  end
  local line = context.cursor_pos[1]
  return table.concat(vim.api.nvim_buf_get_lines(
    context.bufnr, math.max(0, line - 5), line + 4, false
  ), "\n")
end

local function diagnostics(context)
  local result = {}
  for _, item in ipairs(vim.diagnostic.get(context.bufnr, { lnum = context.cursor_pos[1] - 1 })) do
    result[#result + 1] = item.message
  end
  return #result > 0 and table.concat(result, "\n") or "No diagnostics on the cursor line."
end

return {
  {
    "olimorris/codecompanion.nvim",
    dir = addon and vim.fs.joinpath(addon, "vendor", "codecompanion.nvim"),
    commit = "aa3b23e01fd192f7fa61edb4e84003102645095f",
    dependencies = {
      {
        "nvim-lua/plenary.nvim",
        dir = addon and vim.fs.joinpath(addon, "vendor", "plenary.nvim"),
        commit = "74b06c6c75e4eeb3108ec01852001636d85a932b",
      },
    },
    cmd = { "CodeCompanion", "CodeCompanionChat", "CodeCompanionActions" },
    keys = {
      { "<leader>ae", "<cmd>CodeCompanion /explain-context<cr>", mode = { "n", "x" }, desc = "AI explain code" },
      { "<leader>ad", "<cmd>CodeCompanion /diagnose-line<cr>", desc = "AI explain diagnostic" },
      { "<leader>ar", function() require("centos7_ai_repair").repair_line() end, desc = "AI preview diagnostic repair" },
      { "<leader>ac", function() require("centos7_ai_repair").cancel() end, desc = "AI cancel diagnostic repair" },
      { "<leader>af", "<cmd>CodeCompanion /repair-selection<cr>", mode = "x", desc = "AI preview selection repair" },
    },
    opts = {
      adapters = {
        http = {
          project_model = function()
            return require("codecompanion.adapters").extend("openai_compatible", {
              formatted_name = "Project model",
              env = {
                url = base_url:gsub("/+$", ""),
                api_key = "CENTOS7_AI_API_KEY",
                chat_url = vim.env.CENTOS7_AI_CHAT_PATH or "/v1/chat/completions",
              },
              schema = { model = { default = model } },
            })
          end,
        },
      },
      interactions = {
        chat = { adapter = "project_model" },
        inline = { adapter = "project_model" },
      },
      prompt_library = {
        ["Explain current code"] = {
          interaction = "chat",
          description = "Explain the selection or code near the cursor",
          opts = { alias = "explain-context" },
          prompts = { {
            role = "user", opts = { contains_code = true },
            content = function(context)
              return "Explain the behavior of this " .. context.filetype .. " code.\n\n" .. context_code(context)
            end,
          } },
        },
        ["Explain current diagnostic"] = {
          interaction = "chat",
          description = "Explain current LSP diagnostics and suggest a minimal fix",
          opts = { alias = "diagnose-line" },
          prompts = { {
            role = "user", opts = { contains_code = true },
            content = function(context)
              return "Explain the diagnostics and suggest a minimal fix.\n\n"
                .. diagnostics(context) .. "\n\nSource:\n" .. context_code(context)
            end,
          } },
        },
        ["Repair selected code"] = {
          interaction = "inline",
          description = "Preview a modification to selected code",
          opts = { alias = "repair-selection", placement = "replace" },
          prompts = { {
            role = "user", opts = { contains_code = true },
            content = function(context)
              return "Fix only the selected code with the smallest valid change.\n\n"
                .. diagnostics(context) .. "\n\nSelection:\n" .. context_code(context)
            end,
          } },
        },
      },
    },
  },
}
