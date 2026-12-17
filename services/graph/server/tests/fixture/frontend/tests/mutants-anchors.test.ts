import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from 'bun:test'

import { TARGETS } from './mutants/mutants.mjs'

const ROOT = fileURLToPath(new URL('..', import.meta.url))

test('anchors exist', () => {
  for (const t of Object.values(TARGETS)) {
    expect(readFileSync(join(ROOT, t.src), 'utf8').length).toBeGreaterThan(0)
  }
})
