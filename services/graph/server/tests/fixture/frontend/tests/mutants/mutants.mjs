// targets live here as data; the anchors test reads each src at run time
export const TARGETS = {
  a: {
    src: 'src/lib/a.ts',
    test: 'tests/a.test.ts',
    mutations: { M1: { why: 'x', patch: [['export const a = 1', 'export const a = 2']] } },
  },
}
/* `src/app` is mentioned here only in prose */
// and `src/lib/a.ts` again
