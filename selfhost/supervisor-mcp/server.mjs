import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { grantFromFile, projectServer } from './project.mjs';

const server = projectServer({
  origin: process.env.CINDY_SELFHOST_ORIGIN,
  project: process.env.CINDY_SELFHOST_PROJECT,
  credential: await grantFromFile(process.env.CINDY_SELFHOST_GRANT_FILE),
});
await server.connect(new StdioServerTransport());
