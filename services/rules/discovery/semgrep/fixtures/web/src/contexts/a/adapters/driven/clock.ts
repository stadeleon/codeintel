// ok: domain-time-random-ts
export const now = () => Date.now();
// ok: domain-world-calls-ts
export const get = () => fetch("/x");
