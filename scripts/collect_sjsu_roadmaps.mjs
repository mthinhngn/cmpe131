import { chromium } from 'playwright';
import { collectPages, readDirectory, saveJson } from './sjsu-catalog-collection.mjs';

const browser = await chromium.launch({ headless: true });
try {
  const context = await browser.newContext();
  const links = await readDirectory(context, '8647');
  saveJson('roadmaps-raw.json', links);
  const jobs = links.map(({ url }) => ({
    url,
    file: `sources/roadmap-${new URL(url).searchParams.get('poid')}.html`
  }));
  await collectPages(context, jobs, 'roadmap-fetch-report.json', 3);
} finally {
  await browser.close();
}
