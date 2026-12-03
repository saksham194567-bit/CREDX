import { describe, expect, it } from 'vitest';
describe('SANTOSH user interface setup', () => {
  it('has the correct private Khata document title', async () => {
    const html = await (await import('node:fs/promises')).readFile(new URL('../index.html', import.meta.url), 'utf8');
    expect(html).toContain('SANTOSH · Khata');
  });
});
