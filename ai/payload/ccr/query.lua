local path, output = arg[1], arg[2]
local job = vim.json.decode(table.concat(vim.fn.readfile(path), "\n"))
local replies = {}
local client
local buffers = {}

local function request(query)
  local full_path = vim.fs.joinpath(job.root, query.path)
  local buf = buffers[full_path]
  if not buf then
    buf = vim.fn.bufadd(full_path)
    vim.fn.bufload(buf)
    vim.bo[buf].filetype = "systemverilog"
    buffers[full_path] = buf
  end
  if not client then
    local capabilities = vim.lsp.protocol.make_client_capabilities()
    capabilities.general.positionEncodings = { "utf-16" }
    local id = assert(vim.lsp.start({
      capabilities = capabilities,
      name = "ccr-snapshot", cmd = { job.server }, cmd_cwd = job.root, root_dir = job.root,
    }, { bufnr = buf }))
    client = assert(vim.lsp.get_client_by_id(id))
    assert(vim.wait(10000, function() return client.initialized end), "SlangServer initialization timed out")
    assert(client.offset_encoding == "utf-16", "SlangServer did not negotiate UTF-16")
  else
    vim.lsp.buf_attach_client(buf, client.id)
  end
  local method = "textDocument/definition"
  local params = {
    textDocument = { uri = vim.uri_from_fname(full_path) },
    position = { line = query.line, character = query.character },
  }
  local response = assert(client:request_sync(method, params, 8000, buf), "SlangServer request timed out")
  assert(not response.err, vim.inspect(response.err))
  local result = response.result
  if type(result) == "table" and next(result) then
    if result.uri or result.targetUri then result = { result } end
    replies[#replies + 1] = { method = method, params = params, result = result, task = query.task }
  end
end

local ok, err = xpcall(function()
  for _, query in ipairs(job.queries) do request(query) end
end, debug.traceback)
if client then
  client:stop()
  assert(vim.wait(5000, function() return not vim.lsp.get_client_by_id(client.id) end))
end
assert(ok, err)
vim.fn.writefile({ vim.json.encode(replies) }, output)
