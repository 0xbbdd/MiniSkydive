# Mini-Skydive Computer Use — Portable Plugin & Universal Skill

Package of **Mini-Skydive**'s native macOS desktop control capabilities as a standard **MCP Stdio Server (`skydive-agent-mcp`)** + **Universal Agent Skill (`SKILL.md`)** + **Antigravity Plugin (`plugin.json`)**.

Works across **Antigravity**, **Codex CLI**, **Claude Code**, and **any MCP-compatible agent harness**.

## Quick Install

From the repository root (after running `./install.sh` once):

```bash
# Install into Antigravity (~/.gemini/config/plugins/skydive-computer-use)
./plugin/install_plugin.sh --antigravity

# Install universal skill for Codex (~/.codex/skills/skydive-computer-use)
./plugin/install_plugin.sh --codex

# Install universal skill for Claude Code / generic harness (~/.claude/skills/skydive-computer-use)
./plugin/install_plugin.sh --claude

# Install everywhere at once
./plugin/install_plugin.sh --all
```

## Generic MCP Server Config (Codex / Claude Code / Any MCP Harness)

**JSON (`mcp_config.json` / Claude Code / Any MCP Harness):**
```json
{
  "mcpServers": {
    "skydive-computer-use": {
      "command": "/path/to/MiniSkydive/.venv/bin/skydive-agent-mcp",
      "args": []
    }
  }
}
```

**TOML (`~/.codex/config.toml`):**
```toml
[mcp_servers.skydive-computer-use]
command = "/path/to/MiniSkydive/.venv/bin/skydive-agent-mcp"
args = []
```
