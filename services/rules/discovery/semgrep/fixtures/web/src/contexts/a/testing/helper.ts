// ok: domain-time-random-ts
export const stamp = () => Date.now();
// ok: domain-world-calls-ts
export const read = () => localStorage.getItem("k");
