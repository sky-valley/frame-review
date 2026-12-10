export const probes = [{ selector: '[role="status"]', read: 'text' }];

export default async function ({ frame, chapter, hold, drag, until }) {
  await chapter('Moon at rest', async () => {
    await hold(.75);
  });
  await chapter('Drag the moon across the sky', async () => {
    await drag('#sky', [.22, .5], [.78, .5], .7);
    await until(async () => (await frame.locator('[role="status"]').textContent()) === 'Moon moved',
      'the Moon moved status');
    await hold(1);
  });
}
