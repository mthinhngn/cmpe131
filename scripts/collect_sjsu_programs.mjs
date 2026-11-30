import { chromium } from 'playwright';
import { collectPages, readDirectory, saveJson } from './sjsu-catalog-collection.mjs';

const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext();
  const links = await readDirectory(context, '8470');
  saveJson('directory-raw.json', links);
  const jobs = links.map(({ url }) => ({
    url,
    file: `sources/${new URL(url).searchParams.get('poid')}.html`
  }));
  await collectPages(context, jobs, 'fetch-report.json', 4);
} finally {
  await browser.close();
}
