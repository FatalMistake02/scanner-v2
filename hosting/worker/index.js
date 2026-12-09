const prefix = 'recognition-v2';
const namePattern = '[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\\.cardly';
const assetPattern = new RegExp(`^/${prefix}/(pokemon|mtg)/(manifest\\.json|${namePattern})$`);
const packName = new RegExp(`^${namePattern}$`);
const maxPartBytes = 8 * 1024 * 1024;

const json = (value, status = 200) => Response.json(value, { status, headers: { 'Cache-Control': 'no-store' } });

async function canPublish(request, secret) {
  const token = request.headers.get('X-Cardly-Publish-Token');
  if (!secret || !token || token.length > 512) return false;
  const encode = new TextEncoder();
  const [provided, expected] = await Promise.all([
    crypto.subtle.digest('SHA-256', encode.encode(token)),
    crypto.subtle.digest('SHA-256', encode.encode(secret)),
  ]);
  return crypto.subtle.timingSafeEqual(provided, expected);
}

async function download(bucket, key, method, manifest) {
  const object = method === 'HEAD' ? await bucket.head(key) : await bucket.get(key);
  if (!object) return json({ error: 'Scanner pack has not been published.' }, 404);
  return new Response(method === 'HEAD' ? null : object.body, {
    headers: {
      'Content-Type': manifest ? 'application/json; charset=utf-8' : 'application/octet-stream',
      'Content-Length': String(object.size),
      'ETag': object.httpEtag,
      'Cache-Control': manifest ? 'no-cache' : 'public, max-age=31536000, immutable',
    },
  });
}

async function publishManifest(request, bucket, key, game) {
  const limit = 16 * 1024;
  const length = Number(request.headers.get('Content-Length'));
  if (!(length > 0 && length <= limit)) return json({ error: 'Manifest must be under 16 KiB.' }, 413);
  const data = await request.json();
  const index = data?.index;
  if (data?.schemaVersion !== 1 || data.game !== game ||
      typeof data.packVersion !== 'string' || !/^[\w.-]{1,128}$/.test(data.packVersion) ||
      !Array.isArray(data.languages) || !data.languages.includes('en') || !data.languages.includes('ja') ||
      !data.languages.every(language => /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(language)) ||
      !index || typeof index.url !== 'string' || !packName.test(index.url) ||
      !Number.isSafeInteger(index.bytes) || index.bytes <= 0 || index.bytes > 2 ** 31 ||
      typeof index.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(index.sha256)) {
    return json({ error: 'Invalid scanner manifest.' }, 400);
  }
  const uploaded = await bucket.head(`${prefix}/${game}/${index.url}`);
  if (uploaded?.size !== index.bytes) return json({ error: 'Upload the complete binary before publishing its manifest.' }, 409);
  await bucket.put(key, JSON.stringify(data) + '\n');
  return json({ published: data.packVersion });
}

async function uploadPack(request, bucket, key, search) {
  const uploadId = search.get('uploadId');
  if (request.method === 'POST' && !uploadId) {
    if (await bucket.head(key)) return json({ error: 'Use a new filename for each pack.' }, 409);
    const upload = await bucket.createMultipartUpload(key);
    return json({ uploadId: upload.uploadId });
  }
  if (!uploadId) return json({ error: 'Missing upload ID.' }, 400);
  const upload = bucket.resumeMultipartUpload(key, uploadId);
  if (request.method === 'PUT') {
    const part = Number(search.get('part'));
    const length = Number(request.headers.get('Content-Length'));
    if (!Number.isInteger(part) || part < 1 || part > 256 || !(length > 0 && length <= maxPartBytes)) {
      return json({ error: 'Invalid upload part.' }, 400);
    }
    return json(await upload.uploadPart(part, await request.arrayBuffer()));
  }
  if (request.method === 'POST') {
    const length = Number(request.headers.get('Content-Length'));
    if (!(length > 0 && length <= 64 * 1024)) return json({ error: 'Invalid part list.' }, 400);
    const { parts } = await request.json();
    if (!Array.isArray(parts) || parts.length < 1 || parts.length > 256 || parts.some((part, i) =>
      part?.partNumber !== i + 1 || typeof part.etag !== 'string')) return json({ error: 'Invalid part list.' }, 400);
    const object = await upload.complete(parts);
    return json({ bytes: object.size });
  }
  if (request.method === 'DELETE') { await upload.abort(); return new Response(null, { status: 204 }); }
  return json({ error: 'Method not allowed.' }, 405);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/' && ['GET', 'HEAD'].includes(request.method)) {
      return new Response(request.method === 'HEAD' ? null : 'Cardly scanner pack storage\n', {
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
      });
    }
    const match = assetPattern.exec(url.pathname);
    if (!match) return json({ error: 'Not found.' }, 404);
    const [, game, asset] = match;
    const key = `${prefix}/${game}/${asset}`;
    const manifest = asset === 'manifest.json';
    if (!env.BUCKET) return json({ error: 'Scanner storage is unavailable.' }, 503);
    if (request.method === 'GET' || request.method === 'HEAD') return download(env.BUCKET, key, request.method, manifest);
    if (!await canPublish(request, env.SCANNER_PUBLISH_TOKEN)) {
      return json({ error: 'Authorization required.' }, 401);
    }
    try {
      if (manifest) {
        if (request.method !== 'PUT') return json({ error: 'Method not allowed.' }, 405);
        return await publishManifest(request, env.BUCKET, key, game);
      }
      return await uploadPack(request, env.BUCKET, key, url.searchParams);
    } catch (error) {
      if (error instanceof SyntaxError) return json({ error: 'Invalid JSON.' }, 400);
      console.error('Scanner storage write failed', error instanceof Error ? error.message : String(error));
      return json({ error: 'Scanner storage write failed.' }, 500);
    }
  },
};
