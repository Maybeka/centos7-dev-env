local M = {}
local current
local cancelling
local answering

local function notify(message, level)
  vim.notify(message, level, { title = "CCR" })
end

local function display(result)
  local items = {}
  local snapshot = vim.fs.normalize(result.snapshot)
  for _, finding in ipairs(result.findings) do
    local path = vim.fs.normalize(vim.fs.joinpath(snapshot, finding.path))
    if path:sub(1, #snapshot + 1) == snapshot .. "/" then
      items[#items + 1] = {
        filename = path,
        lnum = finding.line,
        text = finding.title,
      }
    end
  end
  vim.fn.setqflist({}, " ", {
    title = "CCR " .. result.status .. " (frozen snapshot)",
    items = items,
    context = { report = result.report, validation = result.validation },
  })
  notify(("Status %s; %d findings, %d rejected. :CCRReport opens the report.")
    :format(result.status, #items, result.rejected))
  if result.status == "waiting_for_input" then
    notify("Review paused. Use :CCRQuestions to answer or :CCRResume to defer and continue.")
  end
  if #(result.questions or {}) > 0 then
    notify(("%d pending questions. Use :CCRQuestions to answer."):format(#result.questions))
  end
end

function M.repository()
  local root = vim.fs.root(0, { { ".svn", ".git" } })
    or vim.fs.root(vim.uv.cwd(), { { ".svn", ".git" } })
  return root, root and vim.fn.isdirectory(vim.fs.joinpath(root, ".svn")) == 1
end

local function state_dir()
  return vim.fs.joinpath(vim.fn.stdpath("state"), "ccr")
end

local function run_index(root)
  return vim.fs.joinpath(state_dir(), vim.fn.sha256(root) .. ".json")
end

local function read_json(path)
  local ok, data = pcall(function()
    return vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
  end)
  if ok and type(data) == "table" then return data end
end

local function latest_run()
  local root = M.repository()
  if not root then return end
  local entry = read_json(run_index(root))
  if entry and entry.root == root and type(entry.run) == "string"
      and vim.fs.dirname(entry.run) == state_dir() and vim.islist(entry.args) then
    return entry
  end
end

local function remember(entry)
  local path = run_index(entry.root)
  local temporary = path .. "." .. vim.fn.getpid() .. ".tmp"
  vim.fn.writefile({ vim.json.encode(entry) }, temporary)
  local ok, err = vim.uv.fs_rename(temporary, path)
  if not ok then
    vim.uv.fs_unlink(temporary)
    error(err)
  end
end

function M.run(base, target, options)
  options = options or {}
  if current then
    notify("A review is already running.", vim.log.levels.WARN)
    return
  end
  local runner = vim.env.CENTOS7_AI_CCR_RUNNER
  if not runner or vim.fn.filereadable(runner) ~= 1 then
    notify("Set CENTOS7_AI_CCR_RUNNER to the packaged review.py.", vim.log.levels.ERROR)
    return
  end
  local root, svn = M.repository()
  if not root then
    notify("No SVN or Git working copy found.", vim.log.levels.WARN)
    return
  end
  local parent = state_dir()
  vim.fn.mkdir(parent, "p", 448)
  local run = vim.fs.joinpath(parent, tostring(vim.uv.hrtime()) .. "-" .. vim.fn.getpid())
  local args = {
    vim.env.CENTOS7_AI_PYTHON or "python3", "-B", runner, "--repo", root,
    "--target=" .. (target or (svn and "WORKING" or "HEAD")), "--run-dir", run,
    "--scenario=" .. (options.scenario or "rtl"),
  }
  if base then args[#args + 1] = "--base=" .. base end
  if options.trace_scope then args[#args + 1] = "--trace-scope=" .. options.trace_scope end
  for _, path in ipairs(options.includes or {}) do args[#args + 1] = "--include=" .. path end
  if options.brief then args[#args + 1] = "--review-brief=" .. options.brief end
  if options.background then args[#args + 1] = "--background-file=" .. options.background end
  if options.authority then args[#args + 1] = "--authority-spec=" .. options.authority end
  if options.interaction then args[#args + 1] = "--interaction=" .. options.interaction end
  for _, path in ipairs(options.artifacts or {}) do args[#args + 1] = "--artifact=" .. path end
  local entry = { args = args, root = root, run = run, prepare_only = options.prepare_only }
  M.start(entry, false)
end

function M.start(entry, resume)
  local args = vim.deepcopy(entry.args)
  if resume then
    local runner = vim.env.CENTOS7_AI_CCR_RUNNER
    if not runner or vim.fn.filereadable(runner) ~= 1 then
      notify("Set CENTOS7_AI_CCR_RUNNER to the packaged review.py.", vim.log.levels.ERROR)
      return
    end
    args[1] = vim.env.CENTOS7_AI_PYTHON or "python3"
    args[3] = runner
    args[#args + 1] = "--resume"
  end
  local server = vim.env.CENTOS7_AI_SLANG_SERVER
  if entry.prepare_only then
    args[#args + 1] = "--prepare-only"
  elseif server and server ~= "" then
    local ok_inputs, inputs = pcall(vim.json.decode, vim.env.CENTOS7_AI_COMPILER_INPUTS or "[]")
    if not ok_inputs or not vim.islist(inputs) or #inputs == 0 then
      notify("Set CENTOS7_AI_COMPILER_INPUTS to the JSON list of frozen compiler inputs.", vim.log.levels.ERROR)
      return
    end
    vim.list_extend(args, { "--slang-server", server, "--nvim", vim.v.progpath })
    for _, path in ipairs(inputs) do
      if type(path) ~= "string" or path == "" then
        notify("Compiler input paths must be nonempty strings.", vim.log.levels.ERROR)
        return
      end
      args[#args + 1] = "--compiler-input=" .. path
    end
  end
  if not resume and not entry.prepare_only then
    local saved, err = pcall(remember, entry)
    if not saved then
      notify(tostring(err), vim.log.levels.ERROR)
      return
    end
  end
  local job
  local ok, err = pcall(function()
    job = vim.system(args, { cwd = entry.root, text = true }, vim.schedule_wrap(function(result)
      if current ~= job then return end
      current = nil
      if cancelling then
        cancelling = nil
        notify("CCR stopped. Use :CCRResume to continue the frozen review.")
        return
      end
      local parsed, data = pcall(vim.json.decode, result.stdout or "")
      if parsed and type(data) == "table" and data.report and data.snapshot and data.findings then
        display(data)
      elseif result.code == 0 and entry.prepare_only and parsed
          and type(data) == "table" and data.manifest then
        notify(("Prepared %d tasks. Manifest: %s"):format(data.tasks, data.manifest))
      elseif result.code ~= 0 then
        notify(vim.trim(result.stderr or "Review failed."), vim.log.levels.ERROR)
      else
        notify("Review returned no report.", vim.log.levels.ERROR)
      end
    end))
  end)
  if not ok then
    notify(tostring(err), vim.log.levels.ERROR)
    return
  end
  current = job
  notify("Review started. Run directory " .. entry.run)
end

function M.cancel()
  if current then
    local job = current
    cancelling = true
    job:kill(15)
    notify("Review cancellation requested.")
  end
end

function M.resume()
  local last_run = latest_run()
  if answering then
    notify("An answer is being recorded.", vim.log.levels.WARN)
  elseif current then
    notify("A review is already running.", vim.log.levels.WARN)
  elseif last_run and not last_run.prepare_only and vim.uv.fs_stat(vim.fs.joinpath(last_run.run, "tasks.json")) then
    M.start(last_run, true)
  else
    notify("No frozen run to resume in this repository.", vim.log.levels.WARN)
  end
end

function M.questions()
  if current then
    notify("Wait for the current CCR step to finish before recording an answer.", vim.log.levels.WARN)
    return
  end
  if answering then
    notify("An answer is being recorded.", vim.log.levels.WARN)
    return
  end
  local entry = latest_run()
  local validation = entry and read_json(vim.fs.joinpath(entry.run, "validation.json"))
  local questions = validation and validation.questions and validation.questions.accepted or {}
  if validation and validation.decisions then
    questions = vim.tbl_filter(function(item)
      return vim.tbl_contains(validation.decisions.unanswered_question_ids, item.observation.id)
    end, questions)
  end
  if #questions == 0 then
    notify("No pending CCR questions.")
    return
  end
  vim.ui.select(questions, {
    prompt = "CCR pending questions",
    format_item = function(entry) return entry.observation.question end,
  }, function(selected)
    if not selected then return end
    local question = selected.observation
    vim.ui.input({ prompt = question.question .. " " }, function(answer)
      if not answer or vim.trim(answer) == "" then return end
      if answering then return end
      answering = true
      vim.system({
        vim.env.CENTOS7_AI_PYTHON or "python3", "-B", vim.env.CENTOS7_AI_CCR_RUNNER,
        "--run-dir", entry.run, "--answer-question", question.id,
      }, { text = true, stdin = answer }, vim.schedule_wrap(function(response)
        answering = nil
        if response.code ~= 0 then
          notify(vim.trim(response.stderr or "Could not record the answer."), vim.log.levels.ERROR)
          return
        end
        notify("CCR answer recorded in the report.")
      end))
    end)
  end)
end

function M.report()
  local entry = latest_run()
  local report = entry and vim.fs.joinpath(entry.run, "report.html")
  if report and vim.fn.filereadable(report) == 1 then
    local _, err = vim.ui.open(report)
    if err then notify(report .. "\n" .. err, vim.log.levels.WARN) end
  else
    notify("No CCR report in this repository.", vim.log.levels.INFO)
  end
end

return M
