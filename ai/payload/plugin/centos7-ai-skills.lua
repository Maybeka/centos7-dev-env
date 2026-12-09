if vim.g.loaded_centos7_ai_skills then return end
vim.g.loaded_centos7_ai_skills = true

vim.api.nvim_create_user_command("AISkills", function()
  require("centos7_ai_skills").select()
end, {})
