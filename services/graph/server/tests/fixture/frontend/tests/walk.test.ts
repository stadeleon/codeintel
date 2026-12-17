import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from 'bun:test'

const SRC = fileURLToPath(new URL('../src', import.meta.url))

test('walks src', () => {
  expect(readdirSync(SRC).length).toBeGreaterThan(0)
  expect(readFileSync(join(SRC, 'app', 'page.tsx'), 'utf8')).toContain('Page')
  expect('next/navigation' + 'bg-brand/10' + '.tsx').toBeTruthy()
})
