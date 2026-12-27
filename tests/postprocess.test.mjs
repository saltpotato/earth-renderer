import test from 'node:test';
import assert from 'node:assert/strict';
import { postprocessPng } from '../imagePostprocessor.js';

test('sends the original blob unchanged and requests native dimensions', async (t) => {
  const original = new Blob(['original PNG pixels'], { type: 'image/png' });
  const controller = new AbortController();
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.body, original);
    assert.equal(options.signal, controller.signal);
    assert.equal(options.headers['Content-Type'], 'image/png');
    const query = new URL(url, 'http://localhost').searchParams;
    assert.equal(query.get('preserve_size'), '1');
    assert.equal(query.get('model'), 'realesr-animevideov3-x2');
    return new Response('processed', { headers: { 'Content-Type': 'image/png', 'X-Terra-Cache': 'hit' } });
  });
  const result = await postprocessPng(original, { signal: controller.signal });
  assert.equal(result.cached, true);
  assert.equal(await result.blob.text(), 'processed');
  assert.equal(await original.text(), 'original PNG pixels');
});

test('reports backend errors without modifying the original', async (t) => {
  const original = new Blob(['original']);
  t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify({ error: 'Modell fehlt' }), {
    status: 503, headers: { 'Content-Type': 'application/json' },
  }));
  await assert.rejects(postprocessPng(original), /Modell fehlt/);
  assert.equal(await original.text(), 'original');
});

test('a static server or invalid success response cannot become a PNG download', async (t) => {
  const mock = t.mock.method(globalThis, 'fetch', async () => new Response('unsupported', { status: 501 }));
  await assert.rejects(postprocessPng(new Blob()), /Original-PNG/);
  mock.mock.mockImplementation(async () => new Response('<html>page</html>', { headers: { 'Content-Type': 'text/html' } }));
  await assert.rejects(postprocessPng(new Blob()), /kein PNG/);
});

test('cancellation is passed through to the caller', async (t) => {
  const controller = new AbortController();
  controller.abort();
  t.mock.method(globalThis, 'fetch', async (_, options) => { options.signal.throwIfAborted(); });
  await assert.rejects(postprocessPng(new Blob(), { signal: controller.signal }), { name: 'AbortError' });
});
