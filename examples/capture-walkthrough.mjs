export default async function ({ page, chapter, hold, until, drag }) {
  const sky = page.getByLabel('Moon in the night sky');
  await chapter('Before the drag', async () => {
    await until(() => sky.isVisible(), 'the night sky');
    await hold(.6);
  });
  await chapter('Move the moon', async () => {
    await drag(sky, [.23, .5], [.77, .5], .6);
    await until(() => page.getByText('Moon moved', { exact: true }).isVisible(), 'the confirmation');
    await hold(.8);
  });
}
