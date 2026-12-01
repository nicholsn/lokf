import { defineCollection, z } from 'astro:content';
import { glob } from 'astro/loaders';
import { readFileSync, realpathSync } from 'node:fs';
import { join, relative, resolve, sep } from 'node:path';
import { escapePath, globSync } from 'tinyglobby';

// The prebuild and dev exporter already discover concepts using the OKF reader.
// Literal path patterns keep untyped Markdown and ignored files out of Astro.
const root = realpathSync(resolve('knowledge'));
const graph = JSON.parse(readFileSync('src/generated/graph.json', 'utf8'));
const conceptPaths = graph.nodes.map(({ data }: { data: { concept_id: string } }) =>
  escapePath(data.concept_id + '.md'));
const indexes = globSync('**/index.md', { cwd: root, dot: false, followSymbolicLinks: false })
  .filter(path => {
    const target = realpathSync(join(root, path));
    return relative(root, target).split(sep).every(part => !part.startsWith('.'));
  }).map(path => escapePath(path));

const optionalText = z.preprocess(value => {
  if (typeof value === 'string' && value.length) return value;
  return undefined;
}, z.string().optional());

/**
 * The `knowledge/` directory at the repo root IS the content: a LOKF bundle of
 * markdown concept files. OKF requires only `type`, and consumers must
 * tolerate unknown keys — so the schema validates the common fields and
 * passes everything else through.
 */
const knowledge = defineCollection({
  loader: glob({
    pattern: conceptPaths,
    base: './knowledge',
    // Preserve the literal relative path as the entry id (Astro's default
    // slugifies it), so a concept's IRI (base_iri + id) matches the toolkit's
    // concept_id exactly — no case/underscore drift between site and graph.
    generateId: ({ entry }) => entry.replace(/\.md$/, ''),
  }),
  schema: z
    .object({
      type: z.string(),
      title: optionalText,
      description: optionalText,
      resource: optionalText,
      tags: z.preprocess(value => {
        const items = Array.isArray(value) ? value : [value];
        return items.filter(tag => typeof tag === 'string' && tag.length);
      }, z.array(z.string())),
    })
    .passthrough(),
});

// Reserved index files provide home and section guides.
const editorial = defineCollection({
  loader: glob({
    pattern: indexes,
    base: './knowledge',
    generateId: ({ entry }) => entry.replace(/\.md$/, ''),
  }),
  schema: z.object({
    title: optionalText,
    description: optionalText,
  }).passthrough(),
});

export const collections = { knowledge, editorial };
