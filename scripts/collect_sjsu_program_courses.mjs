import fs from 'node:fs';
import path from 'node:path';
import { chromium } from 'playwright';
import { catalog, collectPages, directory } from './sjsu-catalog-collection.mjs';

const ids = new Set();
for (const file of fs.readdirSync(path.join(directory, 'sources'))) {
  if (!file.endsWith('.html')) continue;
  const html = fs.readFileSync(path.join(directory, 'sources', file), 'utf8');
  for (const match of html.matchAll(/showCourse\(['"]23['"],\s*['"](\d+)/g)) ids.add(match[1]);
  for (const match of html.matchAll(/coid=(\d+)/g)) ids.add(match[1]);
}
const jobs = [...ids].map(id => ({
  url: `${catalog}/preview_course_nopop.php?catoid=23&coid=${id}`,
  file: `courses/${id}.html`
}));
const browser = await chromium.launch({ headless: true });
try {
  await collectPages(await browser.newContext(), jobs, 'course-fetch-report.json', 5);
} finally {
  await browser.close();
}
