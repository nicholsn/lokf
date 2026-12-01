import { getCollection, type CollectionEntry } from 'astro:content';
import { encodedPath } from './view-navigation';
import { loadProjectionIndex } from './graph-data';

/**
 * Helpers over the LOKF bundle: concept IRIs and base-aware site links.
 * Schema relations and JSON-LD come from `lokf export` through graph-data.ts.
 */

export type Concept = CollectionEntry<'knowledge'>;

/** Join a site-internal path onto Astro's base (works at "/" or "/<repo>"). */
export const href = (path: string) =>
  import.meta.env.BASE_URL.replace(/\/$/, '') + '/' + path.replace(/^\//, '');

export const hrefOf = (e: Concept) => href(encodedPath(e.id));
export const titleOf = (e: Concept) => e.data.title ?? e.id;

type Bundle = { concepts: Concept[]; byIri: Map<string, Concept>; iris: Map<string, string> };
let bundlePromise: Promise<Bundle> | undefined;

export function loadBundle() {
  const read = async () => {
    const [concepts, projection] = await Promise.all([getCollection('knowledge'), loadProjectionIndex()]);
    const iris = new Map<string, string>([...projection.nodes].map(([iri, node]) => [String(node.concept_id), iri]));
    const byIri = new Map<string, Concept>();
    for (const entry of concepts) {
      const iri = iris.get(entry.id);
      if (iri !== undefined) byIri.set(iri, entry);
    }
    return { concepts, byIri, iris };
  };
  // Production renders every concept page in one build. Reuse the map there;
  // development reads live content after edits.
  if (import.meta.env.DEV) return read();
  return bundlePromise ||= read();
}
