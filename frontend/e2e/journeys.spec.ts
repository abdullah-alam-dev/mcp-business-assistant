import { expect, test, type Page } from '@playwright/test'
import AxeBuilder from '@axe-core/playwright'

async function login(page: Page, role: 'manager' | 'admin' | 'viewer' | 'ops') {
  await page.goto('/')
  if (role === 'ops') {
    await page.getByLabel('Username').fill('ops')
    await page.getByLabel('Password').fill('Ops#2026!')
  } else {
    await page.getByRole('button', { name: new RegExp(`^${role}$`, 'i') }).click()  // demo account (server-provided)
  }
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByText('Ask about your business')).toBeVisible()
}

async function axe(page: Page) {
  const r = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa']).analyze()
  return r.violations.map((v) => `${v.id} (${v.nodes.length}): ${v.nodes[0]?.target}`)
}

test('chat → proposal → separation of duties → second approver executes', async ({ page }) => {
  await login(page, 'manager')
  await page.getByLabel('Message').fill('Identify products that require restocking.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText(/products need restocking/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'T1' }).first()).toBeVisible()
  await expect(page.getByText(/figures verified against cited data/)).toBeVisible()

  await page.getByLabel('Message').fill('Increase the price of these products by 5%.')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText(/Approval required: Change price of/)).toBeVisible()
  await expect(page.getByText(/A different person must approve/)).toBeVisible()

  await page.getByRole('link', { name: 'Approvals' }).click()
  await page.getByRole('button', { name: /Change price of \d+ products/ }).first().click()
  await expect(page.getByRole('button', { name: /Withdraw request/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /Approve & execute/ })).toHaveCount(0)

  await page.getByRole('button', { name: 'Sign out' }).click()
  await login(page, 'ops')
  await page.getByRole('link', { name: 'Approvals' }).click()
  await page.getByRole('button', { name: /Change price of \d+ products/ }).first().click()
  await expect(page.getByText(/Signature verified/)).toBeVisible()
  await page.getByRole('button', { name: /Approve & execute/ }).click()
  await expect(page.getByText(/Executed: \d+ record/)).toBeVisible()
})

test('dashboard filters, insights, explorer drawer and audit verification', async ({ page }) => {
  await login(page, 'admin')
  await page.getByRole('link', { name: 'Dashboard' }).click()
  await expect(page.getByText('Revenue (period)')).toBeVisible()
  await page.getByLabel('Period').selectOption('last_quarter')
  await expect(page.getByText('Accounts receivable')).toBeVisible()
  await page.getByRole('link', { name: 'Insights' }).click()
  await expect(page.getByText(/Marketing expense of/)).toBeVisible()
  await page.getByRole('tab', { name: /What-if/ }).click()
  await page.getByRole('button', { name: 'Run simulation' }).click()
  await expect(page.getByText('Annualized revenue change')).toBeVisible()
  await page.getByRole('link', { name: 'Records' }).click()
  await expect(page.getByRole('heading', { name: 'Record explorer' })).toBeVisible()
  await page.locator('tbody tr').first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'History' })).toBeVisible()
  await page.getByRole('button', { name: 'Close details' }).click()
  await page.getByRole('link', { name: /Audit/ }).click()
  await expect(page.getByText(/Hash chain verified/)).toBeVisible()
})

test('mobile layout exposes history and timeline drawers', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await login(page, 'manager')
  await page.getByLabel('Message').fill('Which customers have the highest outstanding balances?')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText(/highest outstanding balances/i).last()).toBeVisible()
  await page.getByRole('button', { name: /Tool timeline/ }).click()
  await expect(page.getByRole('complementary', { name: 'MCP execution timeline' })).toBeVisible()
  await page.getByRole('button', { name: 'Close timeline' }).click()
  await page.getByRole('button', { name: /^History$/ }).click()
  await expect(page.getByRole('complementary', { name: 'Conversation history' })).toBeVisible()
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(1)
  await page.screenshot({ path: 'e2e/screens/mobile-chat.png', fullPage: false })
})

test('accessibility (axe, WCAG 2 A/AA incl. colour contrast) in light and dark mode', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByLabel('Username')).toBeVisible()
  expect(await axe(page)).toEqual([])
  await login(page, 'admin')
  for (const [link, marker] of [['Dashboard', 'Revenue (period)'], ['Approvals', 'Approval Center'], ['Insights', 'Unusual transactions'], ['Records', 'Record explorer']] as const) {
    await page.getByRole('link', { name: link }).click()
    await expect(page.getByText(marker).first()).toBeVisible()
    await page.waitForTimeout(300)
    expect(await axe(page), `${link} (light)`).toEqual([])
  }
  await page.getByRole('button', { name: 'Toggle theme' }).click()
  await page.getByRole('link', { name: 'Dashboard' }).click()
  await expect(page.getByText('Revenue (period)')).toBeVisible()
  await page.waitForTimeout(300)
  expect(await axe(page), 'Dashboard (dark)').toEqual([])
  await page.screenshot({ path: 'e2e/screens/dashboard-dark.png', fullPage: true })
  await page.getByRole('button', { name: 'Toggle theme' }).click()
  await page.screenshot({ path: 'e2e/screens/dashboard-light.png', fullPage: true })
})
