import assert from 'node:assert/strict';
import test from 'node:test';
import { matchesRecord } from '../scripts/sjsu-catalog-collection.mjs';

test('identify a program by its catalog print link, including escaped parameters', () => {
  const url = 'https://catalog.sjsu.edu/preview_program.php?catoid=23&poid=18918&returnto=8470';
  const html = '<a href="/preview_program.php?catoid=23&amp;poid=18918&amp;print">Print</a>';
  assert.equal(matchesRecord(html, url), true);
  assert.equal(matchesRecord(html.replace('18918', '18916'), url), false);
  assert.equal(matchesRecord(html.replace('catoid=23', 'catoid=22'), url), false);
  assert.equal(matchesRecord('<h1>2026-2027 Academic Catalog</h1>', url), false);
});

test('identify a course by its own print link even when the page mentions other courses', () => {
  const url = 'https://catalog.sjsu.edu/preview_course_nopop.php?catoid=23&coid=197499';
  const html = '<a href="?catoid=23&amp;coid=197499&amp;print">Print</a>';
  assert.equal(matchesRecord(html, url), true);
  assert.equal(matchesRecord(html.replace('&amp;print', ''), url), false);
});
