const { test, expect } = require('@playwright/test');

test.use({ baseURL: 'http://127.0.0.1:8013' });

test('Betting Intelligence affiche les verdicts et les rencontres à éviter', async ({ page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await page.locator('[data-page="betting"]').first().click();
  await expect(page.locator('#page-betting')).toHaveClass(/active/);
  await expect(page.locator('[data-testid="bi-card"]').first()).toBeVisible({ timeout: 45000 });
  await expect(page.locator('[data-testid="bi-market-table"]').first()).toBeVisible();
  const cards = page.locator('[data-testid="bi-card"]');
  expect(await cards.count()).toBeGreaterThan(0);
  const text = await page.locator('#page-betting').innerText();
  expect(text).toMatch(/VALUE CANDIDATE|VALUE UNCONFIRMED|WATCH|NO VALUE|NO ODDS|AVOID|NO BET/);
  expect(text).toContain('Sans marge');
  expect(text).toContain('Bookmaker');
  expect(text).toContain('Calibration');
  await expect(page.locator('#bi-avoid')).toBeVisible();
  expect(errors).toEqual([]);
});
