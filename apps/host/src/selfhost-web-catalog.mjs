/**
 * Operator-configured bot model catalog for the self-hosted Web preview.
 *
 * The Web client has no Desktop provider store, and the Host owner runtime in a dedicated
 * preview profile is deliberately not signed in, so the normal `/api/providers` projection is
 * unavailable. The operator may instead pass an explicit, non-secret catalog to the Host:
 *
 *   CINDY_SELFHOST_BOT_CATALOG='[
 *     {"harness":"claude","providerId":"deepseek","providerName":"DeepSeek",
 *      "model":"deepseek-flash","modelName":"DeepSeek Flash"}
 *   ]'
 *
 * Only the allow-listed display/routing fields are read. Endpoints, headers, tokens, keys and
 * every other field are rejected rather than silently ignored, so a credential pasted here is
 * reported and never reaches the browser. An absent, empty or malformed value makes the catalog
 * unavailable with one actionable message; no model is invented and the picker stays empty.
 */

const HARNESSES = new Set(['claude', 'codex', 'pi']);
const ALLOWED_FIELDS = new Set(['harness', 'providerId', 'providerName', 'model', 'modelName']);
const MAX_ROUTES = 64;
const MAX_TEXT = 200;

export const CATALOG_ENV = 'CINDY_SELFHOST_BOT_CATALOG';

const unavailable = (message) => ({ ok: false, errorCode: 'MODEL_CATALOG_UNAVAILABLE', message });

function cleanText(value) {
  if (typeof value !== 'string') return '';
  const text = value.trim();
  return text.length <= MAX_TEXT && !/[\u0000-\u001f\u007f]/u.test(text) ? text : '';
}

/**
 * Parse the operator value. Returns `{ok:true, routes}` with unique, validated routes, or
 * `{ok:false, errorCode, message}`. The message is stable and safe to show to a person; it
 * never includes the raw environment value.
 */
export function readSelfhostBotCatalog(raw = process.env[CATALOG_ENV]) {
  if (raw === undefined || raw === null || String(raw).trim() === '') {
    return unavailable(
      `No bot model catalog is configured. Set ${CATALOG_ENV} to a JSON array of non-secret ` +
      'routes, e.g. [{"harness":"claude","providerId":"deepseek","model":"deepseek-flash"}].',
    );
  }
  let parsed;
  try {
    parsed = JSON.parse(String(raw));
  } catch {
    return unavailable(
      `${CATALOG_ENV} is not valid JSON. Expected a JSON array of non-secret routes with ` +
      'harness, providerId, model and optional providerName/modelName.',
    );
  }
  if (!Array.isArray(parsed) || parsed.length === 0 || parsed.length > MAX_ROUTES) {
    return unavailable(
      `${CATALOG_ENV} must be a non-empty JSON array (at most ${MAX_ROUTES} routes).`,
    );
  }
  const routes = [];
  const seen = new Set();
  for (const [index, entry] of parsed.entries()) {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      return unavailable(`${CATALOG_ENV}[${index}] must be an object.`);
    }
    if (Object.keys(entry).some((key) => !ALLOWED_FIELDS.has(key))) {
      return unavailable(
        `${CATALOG_ENV}[${index}] has an unsupported field. ` +
        `Allowed fields: ${[...ALLOWED_FIELDS].join(', ')}. Endpoints and credentials belong to the operator's engine configuration, not this catalog.`,
      );
    }
    const harness = cleanText(entry.harness);
    const providerId = cleanText(entry.providerId);
    const model = cleanText(entry.model);
    if (!HARNESSES.has(harness) || !providerId || !model) {
      return unavailable(
        `${CATALOG_ENV}[${index}] needs harness (${[...HARNESSES].join('|')}), providerId and model.`,
      );
    }
    const key = `${harness}\u0000${providerId}\u0000${model}`;
    if (seen.has(key)) continue;
    seen.add(key);
    routes.push({
      harness,
      providerId,
      model,
      providerName: cleanText(entry.providerName) || providerId,
      modelName: cleanText(entry.modelName) || model,
    });
  }
  if (!routes.length) return unavailable(`${CATALOG_ENV} contains no usable routes.`);
  return { ok: true, routes };
}
