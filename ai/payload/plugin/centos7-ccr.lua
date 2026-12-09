if vim.g.loaded_centos7_ccr then return end
vim.g.loaded_centos7_ccr = true

local scenarios = {
  { id = "rtl", label = "RTL changes", diff = true },
  { id = "verification", label = "Verification changes", diff = true },
  { id = "verification_architecture", label = "Verification architecture" },
  { id = "verification_full_scan", label = "Verification full scan", scope = true },
  { id = "verification_performance", label = "Verification performance" },
  { id = "project_full_scan", label = "Project full scan" },
  { id = "traceability", label = "Traceability" },
  { id = "ticket", label = "Defect ticket", diff = true },
}

local function input(prompt, default, callback)
  vim.ui.input({ prompt = prompt, default = default }, function(value)
    if value and vim.trim(value) ~= "" then callback(vim.trim(value)) end
  end)
end

local function commission(review, scenario, svn, trace_scope)
  local options = { scenario = scenario.id, trace_scope = trace_scope }
  local function collect(base, revision)
    local fields = {
      { "includes", "Scope (repository-relative globs, separated by |): " },
      { "background", "Background or ticket text file (optional): " },
      { "artifacts", "Evidence files (separated by |, optional): " },
      { "brief", "Existing CCR review brief JSON (optional): " },
    }
    if scenario.id == "traceability" then
      fields[#fields + 1] = { "authority", "Authority selection JSON (optional for local associations): " }
    end
    local function next_field(index)
      local field = fields[index]
      if not field then
        if options.brief then
          review.run(base, revision, options)
          return
        end
        vim.ui.select({ "仅关键缺口提问", "静默执行", "审查加规划" }, {
          prompt = "CCR interaction",
        }, function(mode)
          if not mode then return end
          options.interaction = mode
          review.run(base, revision, options)
        end)
        return
      end
      vim.ui.input({ prompt = field[2] }, function(value)
        if value == nil then return end
        value = vim.trim(value)
        if field[1] == "includes" or field[1] == "artifacts" then
          options[field[1]] = vim.tbl_map(vim.trim, vim.split(value, "|", { plain = true, trimempty = true }))
        elseif value ~= "" then
          options[field[1]] = value
        end
        if field[1] == "includes" and scenario.scope and #options.includes == 0 then
          next_field(index)
        else
          next_field(index + 1)
        end
      end)
    end
    next_field(1)
  end
  local function target(base)
    input("CCR target revision: ", svn and "WORKING" or "HEAD", function(revision)
      collect(base, revision)
    end)
  end
  if scenario.diff or trace_scope == "diff" then
    input("CCR base revision: ", svn and "BASE" or "HEAD^", target)
  else
    target(nil)
  end
end

require("centos7_ai_skills").register({
  id = "ccr",
  label = "CCR · Review",
  run = function()
    local review = require("centos7_ai_review")
    local root, svn = review.repository()
    if not root then
      vim.notify("No SVN or Git working copy found.", vim.log.levels.WARN)
      return
    end
    vim.ui.select(scenarios, {
      prompt = "CCR scenario",
      format_item = function(scenario)
        return scenario.label
      end,
    }, function(scenario)
      if not scenario then return end
      if scenario.id == "traceability" then
        vim.ui.select({ "full", "diff" }, { prompt = "Traceability scope" }, function(scope)
          if scope then commission(review, scenario, svn, scope) end
        end)
      else
        commission(review, scenario, svn)
      end
    end)
  end,
})

vim.api.nvim_create_user_command("CCRReview", function(command)
  if #command.fargs > 2 then
    vim.notify("Usage: CCRReview <base> [target]", vim.log.levels.ERROR)
    return
  end
  require("centos7_ai_review").run(command.fargs[1], command.fargs[2])
end, { nargs = "+" })

vim.api.nvim_create_user_command("CCRCancel", function()
  require("centos7_ai_review").cancel()
end, {})

vim.api.nvim_create_user_command("CCRReport", function()
  require("centos7_ai_review").report()
end, {})


vim.api.nvim_create_user_command("CCRResume", function()
  require("centos7_ai_review").resume()
end, {})

vim.api.nvim_create_user_command("CCRQuestions", function()
  require("centos7_ai_review").questions()
end, {})
