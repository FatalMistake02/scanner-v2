import { copyFile, mkdir } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
await Promise.all(['dist/server/', 'dist/.openai/'].map(path => mkdir(new URL(path, root), { recursive: true })));
await copyFile(new URL('worker/index.js', root), new URL('dist/server/index.js', root));
await copyFile(new URL('.openai/hosting.json', root), new URL('dist/.openai/hosting.json', root));
