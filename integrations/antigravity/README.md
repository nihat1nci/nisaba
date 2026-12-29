# Nisaba for Antigravity CLI · source preview

Connect `agy` to a trusted local [source build](../../docs/rust-core.md#build-and-run). This adapter is not part of the signed v2.0.0-rc.2 kit, so `Connect-Nisaba.ps1` and `Install-Nisaba.ps1` do not manage it. Add and remove the two items below yourself.

## Connect one project

Create `.agents/mcp_config.json` in the project. Use absolute paths and keep the file out of Git, because it is specific to your machine. If the file exists, add only the `nisaba_v2` entry.

```json
{
  "mcpServers": {
    "nisaba_v2": {
      "command": "D:/Tools/nisaba/nisaba.exe",
      "args": ["mcp", "--stdio", "--workspace", "D:/Work/Example", "--context", "--repo"]
    }
  }
}
```

`--repo` allows workspace scans. Omit it to withhold that permission. Add `--memory-host antigravity-local` to allow note reads. This needs the memory runtime from the Windows kit. Avoid `agy mcp add` for a single project: it writes to `~/.gemini/config/mcp_config.json`, which applies to every project.

The optional skill tells the client how to use the server. Review it, then install it for your user account.

```powershell
agy plugin validate .\integrations\antigravity\nisaba-v2 --strict
agy plugin install .\integrations\antigravity\nisaba-v2
```

Open `agy` in the project and check `/mcp`. Approve tool calls there. In Auto mode the client can approve tools that declare themselves read-only, as all Nisaba tools do. Set an explicit rule if you want to be asked.

## Remove

Delete the `nisaba_v2` entry from `.agents/mcp_config.json` and run `agy plugin uninstall nisaba-v2`.

## Evidence and limits

Checked with Antigravity CLI 1.6.4 on one Windows machine. The plugin passes strict validation. In a synthetic project one live turn listed the seven tools exposed by the configuration above. Live tool calls, the installed skill, note reads, remote agents and the desktop app were not tested.

To have `agy` and Claude Code check the same files, see [cross review](../cross-review/README.md).
