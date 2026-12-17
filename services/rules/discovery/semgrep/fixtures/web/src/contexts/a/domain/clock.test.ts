// ok: domain-time-random-ts
const t = Date.now();
// ok: domain-world-io-ts
import fs from "fs";
// ok: domain-world-calls-ts
const x = fetch("/x");
export { t, fs, x };
