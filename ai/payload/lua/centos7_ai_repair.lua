local M = {}
local active

local function notify(message, level)
  vim.notify(message, level, { title = "AI repair" })
end

local function preview(source, version, row, before, after)
  vim.cmd("botright new")
  local window = vim.api.nvim_get_current_win()
  local buffer = vim.api.nvim_get_current_buf()
  vim.bo[buffer].buftype = "nofile"
  vim.bo[buffer].bufhidden = "wipe"
  vim.bo[buffer].swapfile = false
  vim.bo[buffer].filetype = "diff"
  vim.api.nvim_buf_set_lines(buffer, 0, -1, false, {
    "Enter: apply    q: discard",
    ("@@ -%d,1 +%d,1 @@"):format(row + 1, row + 1),
    "-" .. before,
    "+" .. after,
  })
  vim.bo[buffer].modifiable = false
  vim.keymap.set("n", "q", function()
    vim.api.nvim_win_close(window, true)
  end, { buffer = buffer })
  vim.keymap.set("n", "<CR>", function()
    if not vim.api.nvim_buf_is_valid(source) or not vim.bo[source].modifiable
        or vim.api.nvim_buf_get_changedtick(source) ~= version then
      notify("Source changed or is unavailable. Request a new repair.", vim.log.levels.WARN)
      return
    end
    vim.api.nvim_buf_set_lines(source, row, row + 1, false, { after })
    vim.api.nvim_win_close(window, true)
  end, { buffer = buffer })
end

function M.cancel()
  if active then
    local pending = active
    active = nil
    pending.cancel()
    notify("Request cancelled.")
  end
end

function M.repair_line()
  if active then
    notify("A repair is already running. Cancel it first.", vim.log.levels.WARN)
    return
  end
  local source = vim.api.nvim_get_current_buf()
  local row = vim.api.nvim_win_get_cursor(0)[1] - 1
  local messages = {}
  for _, diagnostic in ipairs(vim.diagnostic.get(source, { lnum = row })) do
    messages[#messages + 1] = diagnostic.message
  end
  if #messages == 0 then
    notify("No diagnostics on this line.", vim.log.levels.INFO)
    return
  end

  local version = vim.api.nvim_buf_get_changedtick(source)
  local before = vim.api.nvim_get_current_line()
  local context = vim.api.nvim_buf_get_lines(source, math.max(0, row - 3), row + 4, false)
  local adapters = require("codecompanion.adapters")
  local adapter = assert(adapters.resolve("project_model")):map_schema_to_params()
  adapter.opts.stream = false
  local request
  request = require("codecompanion.http").new({ adapter = adapter }):send({
    messages = {
      { role = "system", content = "Repair only the designated line. Return a JSON object with a replacement string containing exactly one line, or null if one line cannot fix it." },
      { role = "user", content = vim.json.encode({
        language = vim.bo[source].filetype,
        diagnostics = messages,
        line = before,
        nearby_source = context,
      }) },
    },
  }, {
    silent = true,
    timeout = 30000,
    on_done = vim.schedule_wrap(function(response)
      if active ~= request then return end
      active = nil
      local ok, result = pcall(function()
        local body = vim.json.decode(response.body)
        return vim.json.decode(body.choices[1].message.content)
      end)
      local replacement = ok and type(result) == "table" and result.replacement
      if type(replacement) ~= "string" or replacement:find("[\r\n%z]") or replacement == before then
        notify("No usable one-line repair returned.", vim.log.levels.WARN)
        return
      end
      if not vim.api.nvim_buf_is_valid(source) or vim.api.nvim_buf_get_changedtick(source) ~= version then
        notify("Source changed. Request a new repair.", vim.log.levels.WARN)
        return
      end
      preview(source, version, row, before, replacement)
    end),
    on_error = vim.schedule_wrap(function()
      if active ~= request then return end
      active = nil
      notify("Model request failed. Check the endpoint and model configuration.", vim.log.levels.ERROR)
    end),
  })
  active = request
end

return M
