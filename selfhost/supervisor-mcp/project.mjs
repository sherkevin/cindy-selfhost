import { readFile } from 'node:fs/promises';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { z } from 'zod';

export const READ = 'project.read';
export const WRITE = 'project.manage';
export const REVIEW = 'project.review';

export function scopeForTool(name) {
  if (name === 'create_group' || name === 'dispatch_task') return WRITE;
  if (name === 'record_review') return REVIEW;
  return READ;
}

export function serviceOrigin(value) {
  const origin = new URL(value);
  const local = ['127.0.0.1', '[::1]', 'localhost'].includes(origin.hostname);
  if (!(origin.protocol === 'https:' || (local && origin.protocol === 'http:')) ||
      origin.username || origin.password || origin.pathname !== '/' || origin.search || origin.hash) {
    throw new Error('Configure an HTTPS service origin or a loopback HTTP origin.');
  }
  return origin;
}

export async function grantFromFile(file) {
  const credential = (await readFile(file, 'utf8')).trim();
  if (!/^scp_[A-Za-z0-9_-]{32,128}$/.test(credential)) throw new Error('Expected a scoped project grant file.');
  return credential;
}

const id = z.string().uuid();
const operationId = z.string().min(1).max(200).describe('One stable identifier per write, reused if that write is retried.');
const page = { after: z.string().regex(/^\d{1,19}$/).optional(), limit: z.number().int().min(1).max(100).optional() };

export function projectServer({origin, project, credential, scopes, remote = false}) {
  const root = new URL('/selfhost/v1/projects/' + id.parse(project) + '/', serviceOrigin(origin));
  const server = new McpServer({name: 'cindy-selfhost-project', version: '0.1.0'});

  function tool(name, description, schema, method, route) {
    const scope = scopeForTool(name);
    server.registerTool(name, {
      ...(remote && {_meta: {securitySchemes: [{type: 'oauth2', scopes: scope === READ ? [READ] : [READ, scope]}]}}),
      description, inputSchema: z.object(schema).strict(),
      annotations: {readOnlyHint: method === 'GET', destructiveHint: false, idempotentHint: true, openWorldHint: false},
    }, async (args) => {
      if (scopes && !scopes.has(scope)) throw new Error('Insufficient project scope');
      const {roomId, taskId, ...params} = args;
      const url = new URL(route(roomId, taskId), root);
      const headers = {authorization: 'Bearer ' + credential, accept: 'application/json'};
      const options = {method, headers, redirect: 'error', signal: AbortSignal.timeout(15000)};
      if (method === 'GET') {
        for (const [key, value] of Object.entries(params)) url.searchParams.set(key, String(value));
      } else {
        headers['content-type'] = 'application/json';
        options.body = JSON.stringify(params);
      }
      try {
        const response = await fetch(url, options);
        const result = await response.json();
        if (!response.ok) {
          return {isError: true, content: [{type: 'text', text: JSON.stringify({status: response.status, code: result.error?.code ?? 'REQUEST_FAILED'})}]};
        }
        return {content: [{type: 'text', text: JSON.stringify(result)}]};
      } catch {
        return {isError: true, content: [{type: 'text', text: 'Project service unavailable. Retry writes with the same operationId.'}]};
      }
    });
  }

  tool('list_partners', 'List the partners explicitly allowed in this project.', {}, 'GET', () => 'actors');
  tool('list_groups', 'List project groups. Use the returned after cursor to continue.', page, 'GET', () => 'rooms');
  tool('create_group', 'Create a group with a designated leader and allowed partners.', {
    operationId, name: z.string().min(1).max(40), leaderId: id, memberIds: z.array(id).min(1).max(6),
  }, 'POST', () => 'rooms');
  tool('get_group', 'Read group details, members and leader.', {roomId: id}, 'GET', room => 'rooms/'+room);
  tool('read_messages', 'Read group and thread messages in order, one page at a time.', {roomId: id, ...page}, 'GET', room => 'rooms/'+room+'/messages');
  tool('list_tasks', 'Read tasks dispatched from outside this group.', {roomId: id, ...page}, 'GET', room => 'rooms/'+room+'/tasks');
  tool('list_executions', 'Read both group-originated and externally dispatched executions.', {roomId: id, ...page}, 'GET', room => 'rooms/'+room+'/executions');
  tool('dispatch_task', 'Dispatch a task to a specific group member without joining the group.', {
    roomId: id, operationId, targetId: id, text: z.string().min(1).max(8000), threadRootId: id.optional(),
  }, 'POST', room => 'rooms/'+room+'/tasks');
  tool('get_task', 'Read the state of a specified task or execution.', {roomId: id, taskId: id}, 'GET', (r,t) => 'rooms/'+r+'/tasks/'+t);
  tool('list_reviews', 'Read the audit trail for one task.', {roomId: id, taskId: id, ...page}, 'GET', (r,t) => 'rooms/'+r+'/tasks/'+t+'/reviews');
  tool('record_review', 'Record an independent service review, optionally referring to a message in this group.', {
    roomId: id, taskId: id, operationId, decision: z.enum(['accepted','needs_changes','rejected']),
    note: z.string().min(1).max(8000), evidenceMessageId: id.optional(),
  }, 'POST', (r,t) => 'rooms/'+r+'/tasks/'+t+'/reviews');
  return server;
}
