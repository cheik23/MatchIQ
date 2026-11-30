/* Test navigateur autonome — MatchIQ 3.2.
 *
 * Exécution :
 *   node frontend/tests/betting-intelligence.browser.js
 *
 * Le script découvre Playwright dans le cache npx local et lance Chromium.
 * Il vérifie le rendu réel, les verdicts, la section « à éviter » et les
 * erreurs JavaScript de la page.
 */
const fs = require('fs');
const os = require('os');
const path = require('path');
const payload = require('./decisions-sample.json');

function loadPlaywright() {
  const roots = [process.env.PLAYWRIGHT_MODULE, path.join(os.homedir(), '.npm', '_npx')]
    .filter(Boolean);
  for (const root of roots) {
    if (!fs.existsSync(root)) continue;
    const candidates = fs.statSync(root).isDirectory()
      ? fs.readdirSync(root).map(name => path.join(root, name, 'node_modules', 'playwright'))
      : [root];
    for (const candidate of candidates) {
      if (fs.existsSync(candidate)) return require(candidate);
    }
  }
  try { return require('playwright'); } catch (_) { /* continue */ }
  throw new Error('Playwright introuvable. Installez-le ou définissez PLAYWRIGHT_MODULE.');
}

(async () => {
  const { chromium } = loadPlaywright();
  const fallback = path.join(os.homedir(), '.cache', 'ms-playwright',
    'chromium-1254', 'chrome-linux64', 'chrome');
  const browser = await chromium.launch({
    headless: true,
    ...(fs.existsSync(fallback) ? { executablePath: fallback } : {}),
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 }, serviceWorkers: 'block',
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await page.route('**/api/v3/decisions/upcoming**', route => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(payload),
  }));
  const base = process.env.MATCHIQ_URL || 'http://127.0.0.1:8013';
  await page.goto(base + '/', { waitUntil: 'domcontentloaded' });
  console.log('page_loaded');
  await page.waitForTimeout(1500);
  await page.locator('[data-page="betting"]').first().click();
  await page.waitForSelector('#page-betting.active', { timeout: 10000 });
  console.log('page_active');
  await page.evaluate(() => window.MatchIQBetting && window.MatchIQBetting.load(true));
  console.log('load_requested');
  await page.waitForSelector('[data-testid="bi-card"]', { timeout: 15000 });
  const cards = await page.locator('[data-testid="bi-card"]').count();
  const text = await page.locator('#page-betting').innerText();
  const verdicts = await page.locator('[data-testid="bi-card"]').evaluateAll(nodes =>
    nodes.map(node => node.getAttribute('data-verdict')));
  const required = ['VALUE CANDIDATE', 'VALUE UNCONFIRMED', 'WATCH', 'NO VALUE', 'NO ODDS', 'AVOID', 'NO BET'];
  if (!cards) throw new Error('Aucune carte de décision rendue.');
  if (!verdicts.length) throw new Error('Aucun verdict rendu.');
  if (!/sans marge/i.test(text) || !/bookmaker/i.test(text) || !/calibration/i.test(text)) {
    throw new Error('Colonnes explicatives absentes (sans marge / bookmaker / calibration).');
  }
  if (!text.match(new RegExp(required.join('|')))) {
    throw new Error('Aucun libellé de verdict attendu.');
  }
  if (!(await page.locator('#bi-avoid').isVisible())) throw new Error('Section à éviter absente.');
  if (errors.length) throw new Error('Erreurs navigateur : ' + errors.join(' | '));
  console.log(JSON.stringify({
    status: 'ok', cards, verdicts, avoid_rows: await page.locator('[data-testid="bi-avoid-row"]').count(),
    url: page.url(), checks: required,
  }, null, 2));
  await browser.close();
})().catch(async error => {
  console.error(JSON.stringify({status: 'failed', error: error.message}, null, 2));
  process.exitCode = 1;
});
