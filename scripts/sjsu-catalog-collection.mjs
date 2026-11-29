import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';

export const catalog = 'https://catalog.sjsu.edu';
export const directory = 'data/sjsu/2026-2027/programs';

function save(file, contents) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temporary = `${file}.${randomUUID()}.tmp`;
  try {
    fs.writeFileSync(temporary, contents);
    fs.renameSync(temporary, file);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

export function saveJson(file, data) {
  save(path.join(directory, file), JSON.stringify(data, null, 2));
}

export async function readDirectory(context, navoid) {
  const page = await context.newPage();
  try {
    const response = await page.goto(`${catalog}/content.php?catoid=23&navoid=${navoid}`, {
      waitUntil: 'domcontentloaded'
    });
    if (!response?.ok()) throw new Error(`Catalog directory returned HTTP ${response?.status()}.`);
    const anchors = page.locator('.block_content a[href*="preview_program"]');
    await anchors.first().waitFor({ state: 'attached' });
    const candidates = await anchors.evaluateAll(elements =>
      elements.map(a => ({ title: a.textContent.trim(), url: a.href }))
    );
    const programs = new Map();
    for (const item of candidates) {
      const url = new URL(item.url);
      const id = url.searchParams.get('poid');
      if (item.title && url.origin === catalog && url.searchParams.get('catoid') === '23'
          && /^\d+$/.test(id ?? '') && !programs.has(id)) {
        programs.set(id, item);
      }
    }
    if (!programs.size) throw new Error('No program links found for the 2026–2027 catalog.');
    return [...programs.values()];
  } finally {
    await page.close();
  }
}

// Catalog home and error pages can return HTTP 200 with the same layout as a record.
// The print link on each detail page identifies the actual program or course.
export function matchesRecord(html, source) {
  const expected = new URL(source);
  const key = expected.searchParams.has('poid') ? 'poid' : 'coid';
  for (const match of html.matchAll(/\bhref=["']([^"']*\bprint(?:=[^"'&]*)?)["']/gi)) {
    const link = new URL(match[1].replaceAll('&amp;', '&'), expected);
    if (link.origin === expected.origin && link.pathname === expected.pathname
        && link.searchParams.get('catoid') === expected.searchParams.get('catoid')
        && link.searchParams.get(key) === expected.searchParams.get(key)) return true;
  }
  return false;
}

export async function collectPages(context, jobs, reportFile, concurrency) {
  if (!jobs.length) throw new Error('No source pages found to collect.');
  const remaining = jobs.values();
  const failed = [];
  let saved = 0;

  async function worker() {
    const page = await context.newPage();
    try {
      for (const { url, file } of remaining) {
        const target = path.join(directory, file);
        if (fs.existsSync(target) && matchesRecord(fs.readFileSync(target, 'utf8'), url)) {
          saved++;
          continue;
        }
        try {
          const response = await context.request.get(url, { timeout: 30000 });
          let html;
          try {
            if (response.ok()) html = await response.text();
          } finally {
            await response.dispose();
          }
          if (!html || !matchesRecord(html, url)) {
            const navigation = await page.goto(url, { waitUntil: 'domcontentloaded' });
            if (!navigation?.ok()) throw new Error(`HTTP ${navigation?.status()}`);
            await page.locator('.block_content h1').first().waitFor({ state: 'attached' });
            html = await page.content();
            if (!matchesRecord(html, url)) throw new Error('Catalog returned a different page.');
          }
          save(target, html);
          saved++;
        } catch (error) {
          failed.push({ url, error: error.message.split('\n')[0] });
        }
        await new Promise(resolve => setTimeout(resolve, 200));
      }
    } finally {
      await page.close();
    }
  }

  await Promise.all(Array.from({ length: Math.min(concurrency, jobs.length) }, worker));
  saveJson(reportFile, { total: jobs.length, saved, failed });
  console.log(`${reportFile}: ${saved}/${jobs.length} pages saved.`);
  if (failed.length) throw new Error(`See ${reportFile} for ${failed.length} failed pages. Rerun to resume.`);
}
