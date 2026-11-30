// Read only pinned upstream blobs. The TypeScript parser never executes upstream source.
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [repository, optionalCompiler] = process.argv.slice(2);
if (!repository) {
  console.error('Usage: node discover.mjs GIT_REPO [PATH_TO_TYPESCRIPT_JS]');
  process.exit(2);
}
const localRequire = createRequire(pathToFileURL(resolve(repository, 'apps/desktop/package.json')));
const ts = localRequire(optionalCompiler ? resolve(optionalCompiler) : 'typescript');
if (ts.version !== '5.9.3') throw new Error('Use TypeScript 5.9.3 for reproducible output');
const revision = '49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815';

// Each row defines a reviewed wire adapter plus its transport-specific argument order.
// Only these callees count. A string in a comment, type annotation or log is never an HTTP call.
const modules = [
  ['chat-desktop', 'apps/desktop/src/main/maker-ipc/chatServer.ts', 'path-method', ['api']],
  ['chat-mobile', 'apps/mobile/src/chat/chatServerClient.ts', 'path-method', ['request']],
  ['chat-media', 'apps/mobile/src/chat/chatServerUpload.ts', 'path-method', ['deps.request']],
  ['identity', 'packages/auth-client/src/client.ts', 'auth', ['this.request']],
  ['github-external', 'packages/github-client/src/client.ts', 'vcs', ['this.get','this.post','this.put','this.request','this.requestRedirectUrl']],
  ['gitlab-external', 'packages/gitlab-client/src/client.ts', 'vcs', ['this.get','this.post','this.put','this.request','this.requestRaw']],
  ['agent-net', 'packages/agent-net/src/portableClient.ts', 'vcs', ['this.request']],
  ['plugins', 'apps/desktop/src/main/plugin-market/api.ts', 'fetch', ['this.fetcher']],
  ['skills', 'apps/desktop/src/main/skillhub/marketService.ts', 'fetch', ['this.fetch']],
  ['skills', 'apps/desktop/src/main/skillhub/publishService.ts', 'fetch', ['skillhubApiFetch']],
  ['cloud-instance', 'apps/desktop/src/main/cloud-settings-client/instanceControl.ts', 'path-method', ['call']],
  ['storage', 'apps/desktop/src/main/ossPublicUpload.ts', 'fetch-with-timeout', ['fetchWithTimeout']],
  ['presence', 'packages/heartbeat-client/src/client.ts', 'fetch', ['fetchImpl']],
  ['chat-events', 'apps/mobile/src/chat/chatServerSubscription.ts', 'socket', []],
  ['device-link-frames', 'packages/device-link-protocol/src/protocol.ts', 'union', []],
  ['im-hook-frames', 'packages/slack-hook-protocol/src/types.ts', 'array', []],
];

function methodLiteral(node) {
  if (!node || !ts.isStringLiteralLike(node)) return '?';
  return /^(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS)$/.test(node.text) ? node.text : '?';
}

function fetchMethod(options) {
  if (!options) return 'GET';
  if (!ts.isObjectLiteralExpression(options)) return '?';
  let method = 'GET';
  for (const property of options.properties) {
    if (ts.isSpreadAssignment(property) || (property.name && ts.isComputedPropertyName(property.name))) method = '?';
    else if (property.name?.getText().replace(/['"]/g,'') === 'method') method = methodLiteral(property.initializer);
  }
  return method;
}

function httpArguments(call, name, style) {
  const [first, second, third] = call.arguments;
  if (style === 'vcs') {
    const short = name.split('.').at(-1);
    if (['get','post','put'].includes(short)) return [first, short.toUpperCase()];
    return [second, methodLiteral(first)];
  }
  if (style === 'auth') {
    // This transport selects GET for an undefined body and POST otherwise.
    if (!third || third.getText() === 'undefined') return [first, 'GET'];
    return [first, ts.isObjectLiteralExpression(third) ? 'POST' : '?'];
  }
  if (style === 'fetch') return [first, fetchMethod(second)];
  if (style === 'fetch-with-timeout') return [second, fetchMethod(third)];
  return [first, second ? methodLiteral(second) : 'GET'];
}

const output = [['subsystem','signal','method','shape','path_or_discriminator','source','line']];
for (const [group, filename, style, names] of modules) {
  const source = execFileSync('git', ['-C', repository, 'show', revision + ':' + filename], {encoding:'utf8'});
  const file = ts.createSourceFile(filename, source, ts.ScriptTarget.Latest, true);
  if (file.parseDiagnostics.length) throw new Error('Parse error: ' + filename);
  const previousRows = output.length;
  function add(node, signal, method, shape, value) {
    const line = 1 + file.getLineAndCharacterOfPosition(node.getStart(file)).line;
    output.push([group,signal,method,shape,value.replace(/\s+/g,' ').trim(),filename,String(line)]);
  }
  function visit(node) {
    if (ts.isCallExpression(node) && names.includes(node.expression.getText(file))) {
      const [path, method] = httpArguments(node, node.expression.getText(file), style);
      if (!path) throw new Error('Unexpected call without path in ' + filename);
      const literal = ts.isStringLiteralLike(path);
      const shape = literal ? 'literal' : ts.isTemplateExpression(path) ? 'template' : 'expression';
      add(node, 'HTTP', method, shape, literal ? path.text : path.getText(file));
    }
    if (style === 'socket' && ts.isPropertyAssignment(node) && node.name.getText() === 'type' && ts.isStringLiteralLike(node.initializer))
      add(node, 'WS-discriminator', '-', 'outgoing', node.initializer.text);
    if (style === 'socket' && ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsEqualsEqualsToken &&
        ts.isPropertyAccessExpression(node.left) && node.left.name.text === 'type' && ts.isStringLiteralLike(node.right))
      add(node, 'WS-discriminator', '-', 'matched', node.right.text);
    if (style === 'union' && ts.isTypeAliasDeclaration(node) && node.name.text === 'EnvelopeKind') {
      for (const member of node.type.types) {
        if (ts.isLiteralTypeNode(member) && ts.isStringLiteralLike(member.literal)) add(member, 'envelope-kind', '-', 'declared', member.literal.text);
      }
    }
    if (style === 'array' && ts.isVariableDeclaration(node) && node.name.getText() === 'HOOK_MESSAGE_TYPES') {
      let value = node.initializer;
      if (ts.isAsExpression(value)) value = value.expression;
      if (!ts.isArrayLiteralExpression(value)) throw new Error('Unrecognized hook declaration');
      for (const member of value.elements) {
        if (ts.isStringLiteralLike(member)) add(member, 'hook-type', '-', 'declared', member.text);
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  if (output.length === previousRows) throw new Error('No observations in reviewed adapter: ' + filename);
}
process.stdout.write(output.map(row => row.join('\t')).join('\n') + '\n');
