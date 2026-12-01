import { realpathSync, statSync } from 'node:fs';
import path from 'node:path';

/**
 * Concept bodies link to peers with markdown `.md` paths — relative
 * (`../glossary/active-user.md`) or bundle-root-absolute
 * (`/tables/user-events.md`, the form the author-concept skill teaches).
 * Rewrite them to the concept's site route, prefixed with the site's base so
 * they work on a GitHub *project* page under `/<repo>/`. External, mailto, and
 * anchor links are left alone; links outside `knowledge/` are left alone.
 *
 * Raw HTML and active URL schemes are escaped so imported knowledge cannot
 * insert browser scripts. `base` is Astro's base, injected from the config.
 */
const KNOWLEDGE_ROOT = path.join(process.cwd(), 'knowledge');

function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  if (Array.isArray(node.children)) for (const c of node.children) walk(c, fn);
}

const textOf = (node) => node.value ?? node.alt ??
  (node.children ?? []).map(textOf).join('');

function asText(node) {
  node.value = textOf(node);
  node.type = 'text';
  delete node.url;
  delete node.children;
}

// Astro imports local Markdown images during the build. Resolve bundle-root
// paths from knowledge/ and pass only an existing, visible bundle image to it.
function localImage(url, dir, root) {
  try {
    const name = decodeURIComponent(url.split(/[?#]/, 1)[0]);
    if (!name || name.includes('\\')) return null;
    const file = name.startsWith('/') ? path.join(root, name) : path.resolve(dir, name);
    const visible = (ref) => !path.isAbsolute(ref) && ref.split(path.sep).every(part => !part.startsWith('.'));
    if (!visible(path.relative(root, file))) return null;
    const real = realpathSync(file);
    if (!visible(path.relative(realpathSync(root), real)) || !statSync(real).isFile()) return null;
    if (!/\.(?:avif|gif|jpe?g|png|svg|tiff?|webp)$/i.test(real)) return null;
    // Send the plain relative image path to Astro, without a query or fragment.
    return './' + path.relative(dir, file).split(path.sep).map(encodeURIComponent).join('/');
  } catch {
    return null;
  }
}

export default function remarkLokfLinks({ base = '/', bundleRoot = KNOWLEDGE_ROOT } = {}) {
  const prefix = base === '/' ? '' : base.replace(/\/$/, '');
  return (tree, file) => {
    const filePath = file.path || (file.history && file.history[0]);
    const dir = filePath ? path.dirname(filePath) : bundleRoot;
    const imageRefs = new Set();
    walk(tree, node => {
      if (node.type === 'imageReference') imageRefs.add(node.identifier);
    });
    walk(tree, (node) => {
      if (!['html', 'link', 'definition', 'image'].includes(node.type)) return;
      if (node.type === 'html') {
        node.type = 'text';
        return;
      }
      const rawUrl = String(node.url || '');
      if (/[\x00-\x1f\x7f]/.test(rawUrl)) {
        asText(node);
        return;
      }
      const url = rawUrl.trim();
      node.url = url;
      // Do not publish active schemes from a bundle's Markdown as browser
      // links. The content may have been imported from an external source.
      if (/^[a-z][a-z0-9+.-]*:/i.test(url) && !/^(https?:|mailto:)/i.test(url)) {
        asText(node);
        return;
      }
      if (/^(https?:|mailto:|#)/i.test(url) || url.startsWith('//')) return;
      if (node.type === 'image' || (node.type === 'definition' && imageRefs.has(node.identifier))) {
        const image = localImage(url, dir, bundleRoot);
        if (image) node.url = image;
        else asText(node);
        return;
      }
      const match = /^([^?#]+\.md)([?#].*)?$/.exec(url);
      if (!match) return;
      const [, markdownPath, suffix = ''] = match;
      const abs = markdownPath.startsWith('/')
        ? path.join(bundleRoot, markdownPath.replace(/^\//, ''))
        : path.resolve(dir, markdownPath);
      const rel = path.relative(bundleRoot, abs).replace(/\.md$/, '');
      if (rel.startsWith('..')) return;
      // A directory's index.md is its section page; the root's is the home page.
      const route = rel === 'index' ? ''
        : rel.endsWith(path.sep + 'index') ? rel.slice(0, -'index'.length)
        : rel;
      node.url = prefix + '/' + route.split(path.sep).join('/') + suffix;
    });
  };
}
