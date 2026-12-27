/** Process a complete PNG; the server returns exactly the input dimensions. */
export async function postprocessPng(blob, { signal, model = 'realesr-animevideov3-x2' } = {}) {
  const response = await fetch(
    `/api/ai-upscale?preserve_size=1&model=${encodeURIComponent(model)}`,
    { method: 'POST', headers: { 'Content-Type': 'image/png' }, body: blob, signal }
  );
  if (!response.ok) {
    let message = `KI-Nachbearbeitung nicht verfügbar (HTTP ${response.status}). Original-PNG ist weiterhin verfügbar.`;
    if (response.headers.get('Content-Type')?.includes('application/json')) {
      const error = await response.json();
      if (typeof error.error === 'string') message = error.error;
    }
    throw new Error(message);
  }
  if (!response.headers.get('Content-Type')?.startsWith('image/png')) {
    throw new Error('Die KI-Nachbearbeitung lieferte kein PNG.');
  }
  return { blob: await response.blob(), cached: response.headers.get('X-Terra-Cache') === 'hit' };
}

export function downloadPng(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
