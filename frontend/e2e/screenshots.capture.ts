// Captures README screenshots from the REAL running app (synthetic data, deterministic provider).
// Run: npx playwright test e2e/screenshots.capture.ts --config playwright.capture.config.ts
import { expect, test } from '@playwright/test'

const OUT = '../docs/assets'

test('capture README screenshots', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await page.emulateMedia({ colorScheme: 'light' })
  await expect(page.getByLabel('Username')).toBeVisible()
  await page.screenshot({ path: `${OUT}/login.png` })
  await page.getByRole('button', { name: /^manager$/i }).click()
  await page.getByRole('button', { name: 'Sign in' }).click()
  await page.getByLabel('Message').fill('Which customers have the highest outstanding balances?')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText(/figures verified against cited data/)).toBeVisible()
  await page.getByRole('button', { name: 'T1' }).first().click()
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/chat-timeline.png` })

  await page.getByLabel('Message').fill('Increase the price of furniture by 5%.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText(/Approval required/)).toBeVisible()
  await page.screenshot({ path: `${OUT}/chat-approval.png` })

  await page.getByRole('button', { name: 'Sign out' }).click()
  await page.getByLabel('Username').fill('ops')
  await page.getByLabel('Password').fill('Ops#2026!')
  await page.getByRole('button', { name: 'Sign in' }).click()
  await page.getByRole('link', { name: 'Approvals' }).click()
  await page.getByRole('button', { name: /Change price of \d+ products/ }).first().click()
  await expect(page.getByText(/Signature verified/)).toBeVisible()
  await page.screenshot({ path: `${OUT}/approval-center.png` })

  await page.getByRole('link', { name: 'Dashboard' }).click()
  await expect(page.getByText('Revenue (period)')).toBeVisible()
  await page.waitForTimeout(800)
  await page.screenshot({ path: `${OUT}/dashboard.png` })

  await page.getByRole('link', { name: 'Insights' }).click()
  await expect(page.getByText(/Marketing expense of/)).toBeVisible()
  await page.getByText('Method & evidence').first().click()
  await page.screenshot({ path: `${OUT}/insights-anomalies.png` })

  await page.getByRole('link', { name: 'Records' }).click()
  await expect(page.getByRole('heading', { name: 'Record explorer' })).toBeVisible()
  await page.locator('tbody tr').first().click()
  await expect(page.getByRole('heading', { name: 'History' })).toBeVisible()
  await page.screenshot({ path: `${OUT}/explorer-drawer.png` })

  await page.getByRole('button', { name: 'Close details' }).click()
  await page.getByRole('link', { name: /Audit/ }).click()
  await expect(page.getByText(/Hash chain verified/)).toBeVisible()
  await page.screenshot({ path: `${OUT}/audit.png` })
})
