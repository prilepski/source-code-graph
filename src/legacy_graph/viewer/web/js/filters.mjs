// Trust filters. They mirror the MCP tools' controls and start at the same safe defaults; parameters equal to the default are
// not sent at all, so the server's own defaults stay the single source of truth.

export const DEFAULT_MIN_CONFIDENCE = 0.8;

export function defaultFilters() {
  return { min_confidence: DEFAULT_MIN_CONFIDENCE, evidence_classes: null, include_vendor: false, include_likely: false, origins: null };
}

// "all classes except llm" is the default (null = not sent). `allClasses` comes from /api/meta.
export function defaultEvidenceClasses(allClasses) {
  return allClasses.filter((c) => c !== 'llm');
}

export function sameSet(a, b) {
  const sa = new Set(a);
  return sa.size === new Set(b).size && [...sa].every((x) => b.includes(x));
}

// Selecting exactly the default classes means "default" (null); anything else is an explicit list.
export function withEvidenceClasses(filters, selected, allClasses) {
  const explicit = sameSet(selected, defaultEvidenceClasses(allClasses)) ? null : [...selected].sort();
  return { ...filters, evidence_classes: explicit };
}

// "First-party code only" is the origins list ["first-party"] (it drops generated and demo code as well as vendor code); off means the default.
export function withFirstPartyOnly(filters, on) {
  return { ...filters, origins: on ? ['first-party'] : null };
}

export function isDefault(filters) {
  return Object.keys(toParams(filters)).length === 0;
}

// The query parameters to add to a request: only what differs from the default.
export function toParams(filters) {
  const p = {};
  if (typeof filters.min_confidence === 'number' && filters.min_confidence !== DEFAULT_MIN_CONFIDENCE) p.min_confidence = filters.min_confidence;
  if (Array.isArray(filters.evidence_classes)) p.evidence_classes = filters.evidence_classes;
  if (filters.include_vendor) p.include_vendor = true;
  if (filters.include_likely) p.include_likely = true;
  if (Array.isArray(filters.origins)) p.origins = filters.origins;
  return p;
}

export function clampConfidence(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return DEFAULT_MIN_CONFIDENCE;
  return Math.min(1, Math.max(0, n));
}

// One line saying what a result was filtered by, from the `filters` object the server returns.
export function describeApplied(applied) {
  if (!applied) return '';
  const parts = [`confidence >= ${applied.min_confidence}`];
  if (Array.isArray(applied.evidence_classes)) parts.push(`evidence: ${applied.evidence_classes.join(', ') || 'none'}`);
  if (Array.isArray(applied.origins)) parts.push(`origins: ${applied.origins.join(', ') || 'none'}`);
  parts.push(applied.include_likely ? 'LIKELY_* included' : 'LIKELY_* hidden');
  return parts.join('; ');
}
