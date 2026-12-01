import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { mkdtempSync, mkdirSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import rewriteLinks from '../remark-lokf-links.mjs';

const file = { path: path.join(process.cwd(), 'knowledge', 'index.md') };

test('rewrites concept links with fragments under a project subpath', () => {
  const link = { type: 'link', url: 'glossary/active-user.md#definition', children: [{ type: 'text', value: 'Active User' }] };
  rewriteLinks({ base: '/my-kb' })({ children: [link] }, file);
  assert.equal(link.url, '/my-kb/glossary/active-user#definition');
});

test('turns active Markdown link and image schemes into plain text', () => {
  const link = { type: 'link', url: '  javascript:alert(1)', children: [{ type: 'text', value: 'Click me' }] };
  const obfuscated = { type: 'link', url: 'java\nscript:alert(1)', children: [{ type: 'text', value: 'Unsafe' }] };
  const image = { type: 'image', url: 'data:text/html,<script>alert(1)</script>', alt: 'Preview' };
  rewriteLinks()({ children: [link, obfuscated, image] }, file);
  assert.equal(link.type, 'text');
  assert.equal(link.value, 'Click me');
  assert.equal(link.url, undefined);
  assert.equal(obfuscated.type, 'text');
  assert.equal(obfuscated.value, 'Unsafe');
  assert.equal(image.type, 'text');
  assert.equal(image.value, 'Preview');
  assert.equal(image.url, undefined);
});

test('turns raw HTML into a text node for escaped rendering', () => {
  const html = { type: 'html', value: '<script>alert(1)</script>' };
  rewriteLinks()({ children: [html] }, file);
  assert.equal(html.type, 'text');
  assert.equal(html.value, '<script>alert(1)</script>');
});

test("sends a link to a section's index.md to its section page, and the root's home", () => {
  const nested = path.join(process.cwd(), 'knowledge', 'metrics', 'weekly-active-users.md');
  const section = { type: 'link', url: '../glossary/index.md#terms', children: [] };
  const sibling = { type: 'link', url: 'index.md', children: [] };
  const root = { type: 'link', url: '../index.md', children: [] };
  rewriteLinks({ base: '/my-kb' })({ children: [section, sibling, root] }, { path: nested });
  assert.equal(section.url, '/my-kb/glossary/#terms');
  assert.equal(sibling.url, '/my-kb/metrics/');
  assert.equal(root.url, '/my-kb/');
});

test('rewrites reference-style link definitions to concept routes', () => {
  const definition = { type: 'definition', identifier: 'term', url: '/terms/new.md#usage' };
  rewriteLinks({ base: '/my-kb' })({ children: [definition] }, file);
  assert.equal(definition.url, '/my-kb/terms/new#usage');
});


test('imports visible bundle images from either path form and keeps missing images readable', t => {
  const parent = mkdtempSync(path.join(tmpdir(), 'lokf-images-'));
  t.after(() => rmSync(parent, { recursive: true, force: true }));
  const root = path.join(parent, 'knowledge');
  mkdirSync(path.join(root, 'topics'), { recursive: true });
  writeFileSync(path.join(root, 'diagram one.png'), '');
  writeFileSync(path.join(parent, 'other.png'), '');
  symlinkSync(path.join(parent, 'other.png'), path.join(root, 'linked.png'));
  const image = url => ({ type: 'image', url, alt: 'Diagram' });
  const rootImage = image('/diagram%20one.png');
  const relative = image('../diagram%20one.png');
  const missing = image('missing.png');
  const definition = { type: 'definition', identifier: 'diagram', url: '/linked.png' };
  rewriteLinks({ bundleRoot: root })({ children: [
    rootImage, relative, missing, definition, { type: 'imageReference', identifier: 'diagram' },
  ] }, { path: path.join(root, 'topics', 'overview.md') });
  assert.equal(rootImage.url, './../diagram%20one.png');
  assert.equal(relative.url, rootImage.url);
  assert.equal(missing.type, 'text');
  assert.equal(missing.value, 'Diagram');
  assert.equal(definition.url, undefined);
});
