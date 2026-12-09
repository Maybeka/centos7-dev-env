local M = {}
local skills = {}
local registered = {}

function M.register(skill)
  assert(type(skill.id) == "string" and skill.id ~= "", "Skill id is required")
  assert(type(skill.label) == "string" and type(skill.run) == "function", "Skill label and run are required")
  assert(not registered[skill.id], "Duplicate Skill: " .. skill.id)
  registered[skill.id] = skill
  skills[#skills + 1] = skill
end

function M.select()
  if #skills == 0 then
    vim.notify("No AI skills registered.", vim.log.levels.INFO)
    return
  end
  vim.ui.select(skills, {
    prompt = "AI Skills",
    format_item = function(skill) return skill.label end,
  }, function(skill)
    if skill then skill.run() end
  end)
end

return M
