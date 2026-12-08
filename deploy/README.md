# Deploying IF/GO and producing the submission MCP config

1. Deploy the Docker image on an always-on instance (no sleeping free tier):
   `PORT` (set by the platform), `IFGO_ALLOWED_HOSTS=<your domain>`, `IFGO_SCENARIO=empty`, `IFGO_DB=/data/ifgo.db` on a volume.
2. From the repo, verify the live endpoint and write the config the judges paste:

   ```
   python scripts/make_mcp_config.py <your domain>
   ```

   It speaks real MCP to `https://<domain>/mcp`, checks every required tool is listed and that
   `get_status` and `reconcile` answer, and only then writes `mcp-config.json` at the repo root:

   ```json
   {"mcpServers": {"ifgo": {"type": "http", "url": "https://<domain>/mcp"}}}
   ```

3. Connect real Claude and run the finale: `claude mcp add --transport http ifgo https://<domain>/mcp`.

`mcp-config.json` in this folder is the template with a placeholder; the verified file is the repo-root one.
